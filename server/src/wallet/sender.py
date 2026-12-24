from collections.abc import Awaitable, Callable

import structlog
from ton_core import WalletV5Params
from tonutils.contracts.wallet.messages import BaseMessageBuilder

from src.kit.utils import utc_now
from src.logging import Logger
from src.wallet.manager import WalletManager
from src.wallet.send_gate import WalletSendGate

log: Logger = structlog.get_logger()

MESSAGE_TTL = 60  # seconds


async def send_wallet_message(
    wallet_manager: WalletManager,
    send_gate: WalletSendGate,
    builder: BaseMessageBuilder,
    *,
    ton_amount: int,
    on_signed: Callable[[str], Awaitable[None]],
) -> str:
    """
    Sign and broadcast one message from the wallet, serialized by `send_gate`
    the same way purchases are. Returns the outgoing normalized message hash.

    `on_signed` gets the hash BEFORE the broadcast and must persist it, so a
    retry can tell a possibly sent message apart and never send it twice.
    """
    reserved_seqno: int | None = None
    broadcast = False

    async with send_gate.attempt():
        try:
            # Must run inside the gate (see `_prepare_wallet_and_seqno`)
            wallet = await wallet_manager.get_wallet_for_amount(amount=ton_amount)
            seqno = await wallet.seqno()
            await send_gate.assert_owned()

            ext_msg = await wallet.build_external_message(
                [builder],
                params=WalletV5Params(
                    valid_until=int(utc_now().timestamp()) + MESSAGE_TTL,
                    seqno=seqno,
                ),
            )

            await send_gate.reserve_seqno(seqno)
            reserved_seqno = seqno
            await on_signed(ext_msg.normalized_hash)

            await send_gate.assert_owned()
            broadcast = True
            await wallet.client.send_message(ext_msg.as_hex)
        except BaseException:
            if reserved_seqno is not None and not broadcast:
                try:
                    await send_gate.release_seqno_if_owned(reserved_seqno)
                except Exception:
                    log.exception("wallet.send_wallet_message.cleanup_failed")
            raise

    log.info(
        "wallet.send_wallet_message.sent",
        normalized_hash=ext_msg.normalized_hash,
        amount=ton_amount,
    )
    return ext_msg.normalized_hash
