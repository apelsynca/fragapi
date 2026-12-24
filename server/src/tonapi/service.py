import asyncio

import structlog
from pytonapi.exceptions import TONAPIBadRequestError, TONAPINotFoundError
from pytonapi.rest import TonapiRestClient
from pytonapi.rest.models import Transaction as TonAPITransaction
from sqlalchemy import func, select
from ton_core import Address

from src.config import settings
from src.deposit.address import is_deposit_address
from src.deposit.service import deposit as deposit_service
from src.deposit.ton_payload import TonDepositPayload
from src.exceptions import BadRequest, FragError, ResourceNotFound
from src.kit.jetton import (
    JETTON_TRANSFER_NOTIFICATION_OP,
    cell_from_raw_body,
    parse_jetton_transfer_notification,
)
from src.logging import Logger
from src.models import TonTransaction
from src.postgres import AsyncSession
from src.ton_transaction.service import ton_transaction as ton_transaction_service
from src.tonapi.schemas import TonAPIWebhookMessage
from src.wallet.usdt import get_usdt_jetton_wallet_address

log: Logger = structlog.get_logger()


class TonAPIService:
    RETRY_LIMIT: int = 3
    SEARCH_RETRY_SLEEP_FOR: float = 2.5

    async def process_webhook_acc_tx(
        self, session: AsyncSession, webhook_message: TonAPIWebhookMessage
    ) -> None:
        if webhook_message.event_type != "account_tx":
            raise BadRequest("Wrong event type")

        if not is_deposit_address(webhook_message.account_id):
            raise BadRequest("Wrong account id")

        try:
            await asyncio.sleep(0.85)  # let tonapi process it
            tonapi_transaction = await self.get_blockchain_transaction(
                tx_hash=webhook_message.tx_hash
            )
        except ResourceNotFound as exc:
            log.warning(
                "tonapi.process_webhook_acc_tx transaction is not found",
                tx_hash=webhook_message.tx_hash,
            )
            raise FragError(
                "TonAPI transaction not yet indexed", status_code=503
            ) from exc
        except BadRequest:
            log.warning(
                "tonapi.process_webhook_acc_tx transaction bad request",
                tx_hash=webhook_message.tx_hash,
            )
            return
        except Exception as exc:
            log.exception("tonapi.process_webhook_acc_tx unknown exception")
            raise FragError("TonAPI temporarily unavailable", status_code=503) from exc

        in_msg = tonapi_transaction.in_msg
        if (
            in_msg is None
            or in_msg.msg_type != "int_msg"
            or in_msg.source is None
            or in_msg.bounced
            or tonapi_transaction.hash.lower() != webhook_message.tx_hash.lower()
        ):
            log.debug("tonapi.process_webhook_acc_tx skip non-internal transaction")
            return

        # The webhook account alone does not establish who received this transfer.
        if (
            in_msg.destination is None
            or not is_deposit_address(in_msg.destination.address)
            or not is_deposit_address(tonapi_transaction.account.address)
        ):
            log.warning(
                "tonapi.process_webhook_acc_tx wrong transaction recipient",
                tx_hash=webhook_message.tx_hash,
            )
            return

        is_notify = _is_jetton_notify(tonapi_transaction)
        if not is_notify and (
            not tonapi_transaction.success or tonapi_transaction.aborted
        ):
            log.debug(
                "tonapi.process_webhook_acc_tx failed TON transaction",
                tx_hash=webhook_message.tx_hash,
            )
            return

        # Webhooks arrive out of order and across processes. Serialize duplicate
        # deliveries by chain hash, not by a process-local logical time cutoff.
        tx_hash = tonapi_transaction.hash.lower()
        await session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(tx_hash, 0)))
        )
        if await session.scalar(
            select(TonTransaction.id).where(
                TonTransaction.message_hash.is_(None),
                TonTransaction.hash.in_([tx_hash, tx_hash.upper()]),
            )
        ):
            return

        if is_notify:
            await self._process_jetton_notify(
                session=session,
                webhook_message=webhook_message,
                tonapi_transaction=tonapi_transaction,
            )
            return

        transaction = await ton_transaction_service.create_as_tonapi_internal(
            session=session, tonapi_transaction=tonapi_transaction
        )
        # TODO: move TonDepositPayload resolving to `complete_ton` method
        try:
            ton_dep_payload = TonDepositPayload.from_tonapi_transaction(
                tonapi_transaction
            )
        except ValueError:
            log.warning(
                "tonapi.process_webhook_acc_tx transaction with unresolved payload hash",
                account_id=webhook_message.account_id,
            )
            return

        log.info(
            "tonapi.process_webhook_acc_tx new valid transaction",
            hash=ton_dep_payload.ref_hash,
            tx_hash=webhook_message.tx_hash,
            account_id=webhook_message.account_id,
        )

        await deposit_service.complete_ton(
            session=session,
            transaction=transaction,
            ref_hash=ton_dep_payload.ref_hash,
        )

    async def _process_jetton_notify(
        self,
        session: AsyncSession,
        webhook_message: TonAPIWebhookMessage,
        tonapi_transaction: TonAPITransaction,
    ) -> None:
        in_msg = tonapi_transaction.in_msg
        assert in_msg is not None
        assert in_msg.source is not None

        # Anyone can send a message that looks like a notification,
        # only our own USDT jetton wallet sends real ones.
        usdt_jetton_wallet = await get_usdt_jetton_wallet_address()
        if Address(in_msg.source.address) != usdt_jetton_wallet:
            log.warning(
                "tonapi.process_webhook_acc_tx jetton notify not from USDT wallet",
                source=in_msg.source.address,
                tx_hash=webhook_message.tx_hash,
            )
            return

        try:
            if in_msg.raw_body is None:
                raise ValueError("no raw body")
            notification = parse_jetton_transfer_notification(
                cell_from_raw_body(in_msg.raw_body)
            )
            ton_dep_payload = TonDepositPayload.from_comment(notification.comment)
        except ValueError:
            log.warning(
                "tonapi.process_webhook_acc_tx USDT transfer with unresolved payload",
                tx_hash=webhook_message.tx_hash,
            )
            return

        transaction = await ton_transaction_service.create_as_tonapi_internal(
            session=session,
            tonapi_transaction=tonapi_transaction,
            usdt_jetton_wallet=usdt_jetton_wallet,
        )
        log.info(
            "tonapi.process_webhook_acc_tx new valid USDT transfer",
            hash=ton_dep_payload.ref_hash,
            tx_hash=webhook_message.tx_hash,
            usdt_units=notification.amount,
        )

        await deposit_service.complete_usdt(
            session=session,
            transaction=transaction,
            ref_hash=ton_dep_payload.ref_hash,
            usdt_units=notification.amount,
        )

    async def get_blockchain_transaction(self, tx_hash: str) -> TonAPITransaction:
        async with TonapiRestClient(api_key=settings.TONAPI_API_KEY) as client:
            return await self._search_bc_trans_with_retry(
                client=client, tx_hash=tx_hash
            )

    async def _search_bc_trans_with_retry(
        self, client: TonapiRestClient, tx_hash: str, *, retry_num: int = 0
    ) -> TonAPITransaction:
        if retry_num >= self.RETRY_LIMIT:
            raise ValueError("Retry limit exceeded")

        try:
            return await client.blockchain.get_transaction(transaction_id=tx_hash)
        except TONAPIBadRequestError:
            raise BadRequest("Transaction with that hash is not found")
        except TONAPINotFoundError:
            if retry_num + 1 < self.RETRY_LIMIT:
                await asyncio.sleep(self.SEARCH_RETRY_SLEEP_FOR)
                return await self._search_bc_trans_with_retry(
                    client=client, tx_hash=tx_hash, retry_num=retry_num + 1
                )
            raise ResourceNotFound("Transaction with that hash is not found")


def _is_jetton_notify(tonapi_transaction: TonAPITransaction) -> bool:
    in_msg = tonapi_transaction.in_msg
    if in_msg is None:
        return False
    return in_msg.decoded_op_name == "jetton_notify" or (
        in_msg.op_code is not None
        and int(in_msg.op_code, 16) == JETTON_TRANSFER_NOTIFICATION_OP
    )


tonapi = TonAPIService()
