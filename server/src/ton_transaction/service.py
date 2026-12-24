from pytonapi.rest.models import ComputeSkipReason
from pytonapi.rest.models import Transaction as TonAPITransaction
from ton_core import Address, ExternalMessage

from src.exceptions import FragRequestValidationError
from src.kit.ton_connect import TonConnectTransaction
from src.models import TonTransaction
from src.postgres import AsyncSession
from src.ton_transaction.repository import TonTransactionRepository


def _is_no_gas_usdt_notification(
    tx: TonAPITransaction, usdt_jetton_wallet: Address | None
) -> bool:
    # The USDT wallet has already received the tokens when it emits the
    # notification. Its 1 nanoton cannot run the owner's wallet code.
    msg = tx.in_msg
    compute = tx.compute_phase
    return (
        usdt_jetton_wallet is not None
        and tx.aborted
        and not tx.success
        and compute is not None
        and compute.skipped
        and compute.skip_reason == ComputeSkipReason.cskip_no_gas
        and msg is not None
        and not msg.bounce
        and not msg.bounced
        and msg.value == 1
        and msg.source is not None
        and Address(msg.source.address) == usdt_jetton_wallet
    )


class TonTransactionService:
    """Dont confuze with TransactionService (prev. FragmentTransactionService)"""

    async def create_as_tc(
        self, session: AsyncSession, tc_transaction: TonConnectTransaction
    ) -> TonTransaction:
        tc_msg = tc_transaction.messages[0]
        ext_msg = ExternalMessage(
            dest=Address(tc_msg.address), body=tc_msg.get_payload_cell()
        )

        repository = TonTransactionRepository.from_session(session)
        return await repository.create(
            TonTransaction(
                nano_amount=tc_msg.amount,
                hash=None,
                message_hash=ext_msg.normalized_hash,
                from_address=tc_transaction.from_address,
                to_address=Address(tc_msg.address).to_str(is_user_friendly=False),
            ),
            flush=True,
        )

    async def create_as_tonapi_internal(
        self,
        session: AsyncSession,
        tonapi_transaction: TonAPITransaction,
        *,
        usdt_jetton_wallet: Address | None = None,
    ) -> TonTransaction:
        if (
            not tonapi_transaction.success or tonapi_transaction.aborted
        ) and not _is_no_gas_usdt_notification(tonapi_transaction, usdt_jetton_wallet):
            raise FragRequestValidationError(
                [
                    {
                        "type": "value_error",
                        "loc": ("body", "success"),
                        "msg": "TonAPI internal transaction must be successful",
                        "input": tonapi_transaction.success,
                    }
                ]
            )

        if tonapi_transaction.in_msg is None:
            raise FragRequestValidationError(
                [
                    {
                        "type": "value_error",
                        "loc": ("body", "in_msg"),
                        "msg": "TonAPI internal transaction must have the internal message",
                        "input": tonapi_transaction.in_msg,
                    }
                ]
            )

        in_msg = tonapi_transaction.in_msg
        if in_msg.msg_type != "int_msg":
            raise FragRequestValidationError(
                [
                    {
                        "type": "value_error",
                        "loc": ("body", "in_msg", "msg_type"),
                        "msg": "TonAPI internal transaction in_msg type must be internal",
                        "input": in_msg.msg_type,
                    }
                ]
            )

        if len(tonapi_transaction.out_msgs) != 0:
            raise FragRequestValidationError(
                [
                    {
                        "type": "value_error",
                        "loc": ("body", "out_msgs"),
                        "msg": "TonAPI internal transaction must have zero out msgs",
                        "input": tonapi_transaction.out_msgs,
                    }
                ]
            )

        if in_msg.destination is None:
            raise FragRequestValidationError(
                [
                    {
                        "type": "value_error",
                        "loc": ("body", "in_msg", "destination"),
                        "msg": "TonAPI internal transaction in_msg must have a destination",
                        "input": in_msg.destination,
                    }
                ]
            )
        if in_msg.source is None:
            raise FragRequestValidationError(
                [
                    {
                        "type": "value_error",
                        "loc": ("body", "in_msg", "source"),
                        "msg": "TonAPI internal transaction in_msg must have a source",
                        "input": in_msg.source,
                    }
                ]
            )

        repository = TonTransactionRepository.from_session(session)

        return await repository.create(
            TonTransaction(
                hash=tonapi_transaction.hash.lower(),
                nano_amount=in_msg.value,
                from_address=in_msg.source.address,
                to_address=in_msg.destination.address,
            ),
            flush=True,
        )


ton_transaction = TonTransactionService()
