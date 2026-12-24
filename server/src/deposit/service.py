import base64
import math
from collections.abc import Sequence
from decimal import Decimal
from secrets import token_urlsafe

import structlog
from sqlalchemy import text
from sqlalchemy.orm import selectinload
from ton_core import Address, AddressError, JettonTransferBody, to_amount, to_nano
from tonutils.exceptions import TonutilsError

from src.balance_migration.service import (
    balance_migration as balance_migration_service,
)
from src.config import settings
from src.deposit.address import is_deposit_address
from src.deposit.repository import DepositRepository
from src.deposit.schemas import (
    DepositTonMemoResponse,
    DepositTonQuote,
    DepositTonRequestMessage,
    DepositUsdtMemoResponse,
    DepositUsdtRequestMessage,
)
from src.deposit.sorting import DepositSortProperty
from src.deposit.tasks import deposit_convert_ton
from src.deposit.ton_payload import TonDepositPayload
from src.enums import Currency
from src.exceptions import BadRequest, FragError, ResourceNotFound
from src.kit.jetton import from_usdt_units, to_usdt_units
from src.kit.pagination import PaginationParams
from src.kit.sorting import Sorting
from src.logging import Logger
from src.models import Deposit, TonTransaction, User
from src.models.deposits import DepositStatus
from src.postgres import AsyncSession
from src.redis import Redis
from src.stonfi.client import StonfiError, stonfi_client
from src.stonfi.settlement import validate_quote
from src.telegram_log.deposit import enqueue_new_deposit_admin_log_task
from src.wallet.usdt import resolve_usdt_wallet
from src.worker import enqueue_task

log: Logger = structlog.get_logger()

USDT_DEPOSIT_FORWARD_AMOUNT = 1  # nanoGRAM
USDT_DEPOSIT_TON_AMOUNT = to_nano("0.05")


class DepositService:
    async def fetch_list(
        self,
        session: AsyncSession,
        user: User,
        pagination: PaginationParams,
        sorting: list[Sorting[DepositSortProperty]] | None = None,
    ) -> tuple[Sequence[Deposit], int]:
        if sorting is None:
            sorting = [(DepositSortProperty.created_at, True)]

        repository = DepositRepository.from_session(session)

        stmt = (
            repository.get_base_stmt()
            .where(Deposit.user == user, Deposit.status != DepositStatus.pending)
            .options(selectinload(Deposit.ton_transaction))
        )
        stmt = repository.apply_sorting(stmt=stmt, sorting=sorting)

        return await repository.paginate(
            stmt=stmt, limit=pagination.limit, page=pagination.page
        )

    async def create_ton(
        self, session: AsyncSession, user: User, amount: float
    ) -> DepositTonRequestMessage:
        deposit = await self.create(
            session=session, user=user, amount=amount, currency=Currency.ton
        )

        return DepositTonRequestMessage(
            address=settings.TON_ADDRESS,
            amount=str(to_nano(deposit.amount)),
            payload=TonDepositPayload(ref_hash=deposit.hash).get_base64(),
        )

    async def create_ton_memo(
        self, session: AsyncSession, user: User, amount: float
    ) -> DepositTonMemoResponse:
        deposit = await self.create(
            session=session, user=user, amount=amount, currency=Currency.ton
        )

        return DepositTonMemoResponse(
            address=settings.TON_ADDRESS,
            amount=deposit.amount,
            memo=TonDepositPayload(ref_hash=deposit.hash).get_memo(),
        )

    async def create_usdt(
        self,
        session: AsyncSession,
        user: User,
        amount: float,
        *,
        owner: Address | None = None,
    ) -> DepositUsdtRequestMessage:
        deposit = await self.create(
            session=session, user=user, amount=amount, currency=Currency.usdt
        )
        units = to_usdt_units(deposit.amount)

        transfer_body = JettonTransferBody(
            destination=Address(settings.TON_ADDRESS),
            jetton_amount=units,
            response_address=owner,
            # notification (and so the deposit) needs a non-zero forward amount
            forward_amount=USDT_DEPOSIT_FORWARD_AMOUNT,
            forward_payload=TonDepositPayload(ref_hash=deposit.hash).get_cell(),
        )

        return DepositUsdtRequestMessage(
            jetton_master_address=settings.USDT_MASTER_ADDRESS,
            destination=settings.TON_ADDRESS,
            amount=str(units),
            ton_amount=str(USDT_DEPOSIT_TON_AMOUNT),
            payload=base64.b64encode(transfer_body.serialize().to_boc()).decode(),
        )

    async def create_usdt_tonconnect(
        self, session: AsyncSession, user: User, amount: float, owner: Address
    ) -> DepositTonRequestMessage:
        transfer = await self.create_usdt(session, user, amount, owner=owner)
        try:
            wallet = await resolve_usdt_wallet(owner)
        except (TonutilsError, TimeoutError) as exc:
            raise FragError("Could not resolve USDT wallet", status_code=503) from exc
        # TON Connect sends gas to the sender's jetton contract. The USDT
        # amount and our receiving wallet belong only in the transfer body.
        return DepositTonRequestMessage(
            address=wallet.to_str(),
            amount=transfer.ton_amount,
            payload=transfer.payload,
        )

    async def create_usdt_memo(
        self, session: AsyncSession, user: User, amount: float
    ) -> DepositUsdtMemoResponse:
        deposit = await self.create(
            session=session, user=user, amount=amount, currency=Currency.usdt
        )

        return DepositUsdtMemoResponse(
            jetton_master_address=settings.USDT_MASTER_ADDRESS,
            address=settings.TON_ADDRESS,
            amount=deposit.amount,
            memo=TonDepositPayload(ref_hash=deposit.hash).get_memo(),
        )

    @staticmethod
    def _validate_amount(amount: float, currency: Currency) -> None:
        if not math.isfinite(amount) or amount <= 0:
            raise BadRequest("Invalid deposit amount")
        if currency == Currency.ton and Decimal(str(amount)) != to_amount(
            to_nano(amount)
        ):
            raise BadRequest("GRAM deposits support at most nine decimals")
        min_amount = (
            settings.MIN_TON_DEPOSIT_AMOUNT
            if currency == Currency.ton
            else settings.MIN_USDT_DEPOSIT_AMOUNT
        )
        if amount < min_amount:
            raise BadRequest(f"Minimal {currency.label} deposit amount is {min_amount}")

    async def quote_ton(self, redis: Redis, amount: float) -> DepositTonQuote:
        self._validate_amount(amount, Currency.ton)
        offer = to_nano(amount)
        # Only previews are cached. The worker always quotes again at settlement.
        key = f"deposit:gram-quote:{offer}"
        cached = await redis.get(key)
        if cached is not None:
            return DepositTonQuote.model_validate_json(cached)

        try:
            quote = await stonfi_client.simulate_ton_to_usdt(offer)
            fee = validate_quote(quote, offer)
        except (StonfiError, ValueError, AddressError, IndexError) as exc:
            raise FragError("GRAM quote unavailable", status_code=503) from exc

        gross = from_usdt_units(quote.ask_units)
        preview = DepositTonQuote(
            amount=amount,
            exchange_rate=gross / amount,
            estimated_amount=gross,
            estimated_fee=from_usdt_units(fee),
            estimated_credit=from_usdt_units(quote.ask_units - fee),
        )
        await redis.set(key, preview.model_dump_json(), ex=10)
        return preview

    async def create(
        self,
        session: AsyncSession,
        user: User,
        amount: float,
        currency: Currency,
    ) -> Deposit:
        await balance_migration_service.ensure_migrated(session)

        self._validate_amount(amount, currency)

        if currency == Currency.usdt:
            # jetton amounts have 6 decimals, the rest could never match
            amount = from_usdt_units(to_usdt_units(amount))

        repository = DepositRepository.from_session(session)
        deposit = await repository.create(
            Deposit(
                user=user, currency=currency, amount=amount, hash=token_urlsafe(14)
            ),
            flush=True,
        )

        log.info(
            "deposit.created",
            amount=deposit.amount,
            currency=deposit.currency,
            hash=deposit.hash,
            user_id=deposit.user_id,
        )

        return deposit

    async def complete_ton(
        self, session: AsyncSession, transaction: TonTransaction, ref_hash: str
    ) -> None:
        deposit = await self._get_completable(
            session=session, ref_hash=ref_hash, currency=Currency.ton
        )

        if not is_deposit_address(transaction.to_address):
            raise BadRequest("Transaction destination is not the deposit wallet")

        transaction_amount = float(to_amount(transaction.nano_amount))
        if deposit.amount != transaction_amount:
            raise BadRequest("Deposit amount and transaction amount is different")

        deposit.ton_transaction = transaction

        # Do not let a pre-cutover GRAM credit land after the USDT cutover.
        await session.execute(text("LOCK TABLE balance_migrations IN SHARE MODE"))
        if not await balance_migration_service.is_migrated(session):
            # A deposit requested before the migration, balance is still in GRAM
            # and this GRAM gets swapped together with the wallet.
            await self._credit(session, deposit=deposit, amount=transaction_amount)
            return

        deposit.status = DepositStatus.converting
        log.info(
            "deposit.converting",
            user_id=deposit.user_id,
            hash=deposit.hash,
            transaction_amount=transaction_amount,
        )
        enqueue_task(deposit_convert_ton, deposit_id=deposit.id)

    async def complete_usdt(
        self,
        session: AsyncSession,
        transaction: TonTransaction,
        ref_hash: str,
        usdt_units: int,
    ) -> None:
        await balance_migration_service.ensure_migrated(session)
        deposit = await self._get_completable(
            session=session, ref_hash=ref_hash, currency=Currency.usdt
        )

        if not is_deposit_address(transaction.to_address):
            raise BadRequest("Transaction destination is not the deposit wallet")

        if to_usdt_units(deposit.amount) != usdt_units:
            raise BadRequest("Deposit amount and jetton transfer amount is different")

        deposit.ton_transaction = transaction
        await self._credit(session, deposit=deposit, amount=from_usdt_units(usdt_units))

    async def _get_completable(
        self, session: AsyncSession, ref_hash: str, currency: Currency
    ) -> Deposit:
        repository = DepositRepository.from_session(session)
        deposit = await repository.get_by_hash(hash=ref_hash)

        if deposit is None:
            raise ResourceNotFound("Deposit not found")

        if deposit.status in (DepositStatus.completed, DepositStatus.converting):
            raise BadRequest("Status is wrong")

        if deposit.ton_transaction is not None:
            raise BadRequest("Deposit already has transaction")

        if deposit.currency != currency:
            raise BadRequest(
                f"Deposit is in {deposit.currency.label}, not {currency.label}"
            )

        return deposit

    async def _credit(
        self, session: AsyncSession, deposit: Deposit, amount: float
    ) -> None:
        await session.refresh(deposit.user, with_for_update=True)
        deposit.status = DepositStatus.completed
        if deposit.currency == Currency.usdt:
            deposit.credited_amount = amount
        deposit.user.balance += Decimal(str(amount))

        log.info(
            "deposit.completed",
            user_id=deposit.user_id,
            hash=deposit.hash,
            currency=deposit.currency,
            credited_amount=amount,
        )

        enqueue_new_deposit_admin_log_task(deposit=deposit)


deposit = DepositService()
