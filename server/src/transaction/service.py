from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal

import structlog
from sqlalchemy import case, func, select
from sqlalchemy.orm import selectinload

from src.balance_migration.service import (
    balance_migration as balance_migration_service,
)
from src.enums import Currency, TransactionReason
from src.exceptions import InsufficientFunds
from src.fee import PurchaseDebit, fee_calculator
from src.kit.jetton import USDT_DECIMALS
from src.kit.pagination import PaginationParams
from src.kit.sorting import Sorting
from src.kit.ton_connect import TonConnectTransaction
from src.kit.utils import utc_now
from src.logging import Logger
from src.models import Transaction, User
from src.postgres import AsyncSession
from src.ton_transaction.service import ton_transaction as ton_transaction_service
from src.transaction.models import FTMetadata
from src.transaction.repository import TransactionRepository
from src.transaction.schemas import ChartPoint, TransactionStats
from src.transaction.sorting import TransactionSortProperty
from src.transaction.tasks import fragment_transaction_process
from src.transaction.utils import get_jetton_transfer, validate_tc_transaction
from src.worker import enqueue_task

log: Logger = structlog.get_logger()


class TransactionService:
    async def get_stats(self, session: AsyncSession, user: User) -> TransactionStats:
        amount = await self._usdt_amount_expression(session)
        stmt = select(
            func.sum(amount).label("total_amount"),
            func.sum(
                case(
                    (Transaction.reason == TransactionReason.stars, amount),
                    else_=0,
                )
            ).label("stars_total_amount"),
            func.sum(
                case(
                    (Transaction.reason == TransactionReason.premium, amount),
                    else_=0,
                )
            ).label("premium_total_amount"),
        ).where(Transaction.user == user)
        result = await session.execute(stmt)
        row = result.one()

        return TransactionStats(
            total_spend=row.total_amount or 0,
            stars_total_spend=row.stars_total_amount or 0,
            premium_total_spend=row.premium_total_amount or 0,
        )

    async def fetch_list(
        self,
        session: AsyncSession,
        user: User,
        pagination: PaginationParams,
        sorting: list[Sorting[TransactionSortProperty]] | None = None,
    ) -> tuple[Sequence[Transaction], int]:
        if sorting is None:
            sorting = [(TransactionSortProperty.created_at, True)]
        repository = TransactionRepository.from_session(session)

        stmt = repository.apply_sorting(
            stmt=repository.get_base_stmt()
            .where(Transaction.user == user)
            .options(selectinload(Transaction.ton_transaction)),
            sorting=sorting,
        )

        return await repository.paginate(
            stmt=stmt, limit=pagination.limit, page=pagination.page
        )

    async def send_from_tc(
        self,
        session: AsyncSession,
        tc_transaction: TonConnectTransaction,
        user: User,
        reason: TransactionReason,
        metadata: FTMetadata,
    ) -> Transaction:
        [transaction] = await self._charge_purchases(
            session, user, reason, [(tc_transaction, metadata)]
        )
        if isinstance(transaction, InsufficientFunds):
            raise transaction

        log.info(
            "fragment_transaction.send_from_tc",
            fragment_transaction_id=transaction.id,
        )

        enqueue_task(
            fragment_transaction_process,
            transaction_id=transaction.id,
            tc_transaction=tc_transaction,
        )

        return transaction

    async def charge_bulk_from_tc(
        self,
        session: AsyncSession,
        user: User,
        reason: TransactionReason,
        purchases: Sequence[tuple[TonConnectTransaction, FTMetadata]],
    ) -> list[Transaction | InsufficientFunds]:
        """
        Debit and create, in order, every purchase the balance covers. Results are
        aligned with `purchases`. Sending is up to the caller, all in one message.
        """
        results = await self._charge_purchases(session, user, reason, purchases)
        log.info(
            "fragment_transaction.charge_bulk_from_tc",
            fragment_transaction_ids=[
                r.id for r in results if isinstance(r, Transaction)
            ],
        )
        return results

    async def _charge_purchases(
        self,
        session: AsyncSession,
        user: User,
        reason: TransactionReason,
        purchases: Sequence[tuple[TonConnectTransaction, FTMetadata]],
    ) -> list[Transaction | InsufficientFunds]:
        await balance_migration_service.ensure_migrated(session)

        amounts = [self._transfer_amount(tc) for tc, _ in purchases]

        await session.refresh(user, with_for_update=True)

        results: list[Transaction | InsufficientFunds] = []
        for (tc_transaction, metadata), amount in zip(purchases, amounts, strict=True):
            debit = fee_calculator.split_debit(amount, user.owed_balance)
            if user.balance < debit.balance:
                results.append(InsufficientFunds(required_amount=float(debit.balance)))
                continue

            transaction = await self._create_from_tc(
                session=session,
                tc_transaction=tc_transaction,
                user=user,
                reason=reason,
                metadata=metadata,
                debit=debit,
            )
            user.balance -= debit.balance
            user.owed_balance -= debit.owed
            results.append(transaction)

        # Both callers need assigned transaction IDs before enqueueing or storing them.
        await session.flush()
        return results

    async def _create_from_tc(
        self,
        session: AsyncSession,
        tc_transaction: TonConnectTransaction,
        user: User,
        reason: TransactionReason,
        metadata: FTMetadata,
        *,
        debit: PurchaseDebit | None = None,
    ) -> Transaction:
        if debit is None:
            debit = fee_calculator.split_debit(
                self._transfer_amount(tc_transaction), Decimal(0)
            )
        ton_transaction = await ton_transaction_service.create_as_tc(
            session=session, tc_transaction=tc_transaction
        )

        repository = TransactionRepository.from_session(session)

        return await repository.create(
            Transaction(
                user=user,
                currency=Currency.usdt,
                amount=float(debit.balance),
                commission_from_owed=debit.owed,
                recipient=metadata.recipient,
                recipient_username=metadata.recipient_username,
                ton_transaction=ton_transaction,
                reason=reason,
                stars_amount=metadata.stars_amount,
                premium_months=metadata.premium_months,
            )
        )

    def _transfer_amount(self, tc_transaction: TonConnectTransaction) -> Decimal:
        validate_tc_transaction(tc_transaction)
        transfer = get_jetton_transfer(tc_transaction.messages[0])
        return Decimal(transfer.amount).scaleb(-USDT_DECIMALS)

    async def get_chart_data(
        self, session: AsyncSession, user: User
    ) -> list[ChartPoint]:
        days_count = 90

        today = utc_now().date()
        start_date = today - timedelta(days=days_count - 1)

        amount = await self._usdt_amount_expression(session)
        stmt = (
            select(
                func.date(Transaction.created_at).label("date"),
                func.sum(
                    case(
                        (Transaction.reason == TransactionReason.stars, amount),
                        else_=0,
                    )
                ).label("stars_spend"),
                func.sum(
                    case(
                        (Transaction.reason == TransactionReason.premium, amount),
                        else_=0,
                    )
                ).label("premium_spend"),
            )
            .where(
                Transaction.user == user,
                func.date(Transaction.created_at) >= start_date,
            )
            .group_by(func.date(Transaction.created_at))
        )

        result = await session.execute(stmt)
        rows = result.all()

        existing = {row.date: row for row in rows}
        result = []

        for i in range(days_count):
            day = start_date + timedelta(days=i)
            row = existing.get(day, None)

            if row is None:
                result.append(ChartPoint(date=day, stars_spend=0, premium_spend=0))
                continue

            result.append(
                ChartPoint(
                    date=day,
                    stars_spend=row.stars_spend,
                    premium_spend=row.premium_spend,
                )
            )

        return result

    async def _usdt_amount_expression(self, session: AsyncSession):
        """Transaction amount in USDT, GRAM ones at the balance migration rate."""
        migration = await balance_migration_service.get(session)
        if migration is None:
            return Transaction.amount

        return case(
            (
                Transaction.currency == Currency.ton,
                Transaction.amount * float(migration.rate),
            ),
            else_=Transaction.amount,
        )


transaction = TransactionService()
