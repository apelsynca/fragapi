import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Annotated

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.orm import selectinload
from taskiq import TaskiqDepends
from ton_core import Address, to_nano

from src.balance_migration.service import (
    balance_migration as balance_migration_service,
)
from src.config import settings
from src.enums import Currency
from src.exceptions import ResourceNotFound
from src.kit.utils import utc_now
from src.logging import Logger
from src.models import Deposit
from src.models.deposits import DepositStatus, GramDepositAlert
from src.postgres import AsyncSession
from src.stonfi.client import stonfi_client
from src.stonfi.settlement import get_swap_receipt, validate_quote
from src.stonfi.swap import build_ton_to_jetton_swap
from src.telegram_log.deposit import deposit_notification_text
from src.telegram_log.gram_alerts import deliver_gram_alert
from src.wallet.manager import WalletManager
from src.wallet.send_gate import WalletSendGate
from src.wallet.sender import send_wallet_message
from src.worker import broker, enqueue_task, worker_task_with_queue_manager
from src.worker.sqlalchemy import get_async_session
from src.worker.wallet_manager import get_wallet_manager
from src.worker.wallet_send_gate import get_wallet_send_gate

log: Logger = structlog.get_logger()

SWAP_DEADLINE = 15 * 60  # seconds, same as the STON.fi SDK


@broker.task(
    task_name="deposit.set_failed_to_expired_ones", schedule=[{"cron": "30 * * * *"}]
)
async def deposit_set_failed_to_expired_ones(
    session: Annotated[AsyncSession, TaskiqDepends(get_async_session)],
) -> None:
    await session.execute(
        update(Deposit)
        .values(status=DepositStatus.failed)
        .where(
            Deposit.created_at < utc_now() - timedelta(hours=1),
            Deposit.status == DepositStatus.pending,
        )
    )


@worker_task_with_queue_manager(
    task_name="deposit.convert_ton", retry_on_error=True, max_retries=3
)
async def deposit_convert_ton(
    deposit_id: uuid.UUID,
    session: Annotated[AsyncSession, TaskiqDepends(get_async_session)],
    wallet_manager: Annotated[WalletManager, TaskiqDepends(get_wallet_manager)],
    send_gate: Annotated[WalletSendGate, TaskiqDepends(get_wallet_send_gate)],
) -> None:
    """Sign once; every delivery after signing can only look up the receipt."""
    deposit = await session.get(Deposit, deposit_id, populate_existing=True)
    if deposit is None:
        raise ResourceNotFound("Deposit not found")
    if deposit.currency != Currency.ton or deposit.status != DepositStatus.converting:
        return
    await balance_migration_service.ensure_migrated(session)
    await session.commit()  # No connection held while waiting for the gate or chain.

    if deposit.swap_message_hash is None:
        await _send_swap(session, deposit, wallet_manager, send_gate)

    # Reload in case a concurrent worker won the signing race.
    await session.refresh(deposit)
    await session.commit()
    if deposit.status != DepositStatus.converting:
        return
    signed = deposit.swap_message_hash
    if not signed or not deposit.swap_router or not deposit.swap_usdt_wallet:
        raise RuntimeError("Missing signed swap terms; reconcile manually")
    receipt = await get_swap_receipt(
        signed,
        (deposit.modified_at or deposit.created_at).timestamp() - 60,
        deposit.swap_router,
        deposit.swap_usdt_wallet,
    )
    deposit = await session.scalar(
        select(Deposit)
        .where(
            Deposit.id == deposit_id,
            Deposit.status == DepositStatus.converting,
            Deposit.swap_message_hash == signed,
        )
        .options(selectinload(Deposit.ton_transaction))
        .with_for_update(of=Deposit)
        .execution_options(populate_existing=True)
    )
    if deposit is None:
        return
    if (
        deposit.swap_min_units is None
        or deposit.swap_fee_units is None
        or not 0 <= deposit.swap_fee_units < deposit.swap_min_units <= receipt.units
    ):
        raise RuntimeError("Swap receipt does not cover the signed minimum")

    await session.refresh(deposit.user, with_for_update=True)
    credit = Decimal(receipt.units - deposit.swap_fee_units).scaleb(-6)
    deposit.swap_receipt_hash = receipt.tx_hash
    deposit.swap_received_units = receipt.units
    deposit.user.balance += credit
    deposit.credited_amount = float(credit)
    deposit.status = DepositStatus.completed
    # Snapshot the balance change in the same commit as the credit. If the
    # worker dies before publishing, the scheduler still finds this alert.
    session.add(
        GramDepositAlert(deposit_id=deposit_id, text=deposit_notification_text(deposit))
    )
    await session.commit()
    enqueue_task(deliver_gram_alert, deposit_id=deposit_id)
    log.info(
        "deposit.convert_ton.settled",
        deposit_id=deposit_id,
        receipt=receipt.tx_hash,
        credited=credit,
    )


class AlreadySigned(Exception):
    pass


async def _send_swap(
    session: AsyncSession,
    deposit: Deposit,
    wallet_manager: WalletManager,
    send_gate: WalletSendGate,
) -> None:
    offer = to_nano(deposit.amount)
    quote = await stonfi_client.simulate_ton_to_usdt(offer)
    fee = validate_quote(quote, offer)
    deadline = int(utc_now().timestamp()) + SWAP_DEADLINE
    message = build_ton_to_jetton_swap(
        quote, wallet_address=Address(settings.TON_ADDRESS), deadline=deadline
    )
    deposit_id = deposit.id

    async def claim(message_hash: str) -> None:
        # Inside the wallet gate, before broadcast. A loser must abort the
        # send, not simply return from this callback. Never clear a saved hash.
        if int(utc_now().timestamp()) >= deadline - 60:
            raise RuntimeError("Swap quote expired while waiting for wallet")
        claimed = await session.scalar(
            update(Deposit)
            .where(
                Deposit.id == deposit_id,
                Deposit.currency == Currency.ton,
                Deposit.status == DepositStatus.converting,
                Deposit.swap_message_hash.is_(None),
            )
            .values(
                swap_message_hash=message_hash,
                swap_router=quote.router_address,
                swap_usdt_wallet=quote.ask_jetton_wallet,
                swap_min_units=quote.min_ask_units,
                swap_fee_units=fee,
            )
            .returning(Deposit.id)
        )
        await session.commit()
        if claimed is None:
            raise AlreadySigned

    try:
        await send_wallet_message(
            wallet_manager,
            send_gate,
            message.to_builder(),
            ton_amount=message.amount,
            on_signed=claim,
        )
    except AlreadySigned:
        log.info("deposit.convert_ton.already_signed", deposit_id=deposit_id)


@worker_task_with_queue_manager(
    task_name="deposit.retry_recent_swaps", schedule=[{"cron": "* * * * *"}]
)
async def retry_recent_swaps(
    session: Annotated[AsyncSession, TaskiqDepends(get_async_session)],
) -> None:
    # Indexing can outlast the initial worker retries. Keep long-lived failures
    # on the hourly reconciliation schedule instead of polling them forever.
    now = utc_now()
    signed_at = func.coalesce(Deposit.modified_at, Deposit.created_at)
    deposit_ids = await session.scalars(
        select(Deposit.id).where(
            Deposit.currency == Currency.ton,
            Deposit.status == DepositStatus.converting,
            Deposit.swap_message_hash.is_not(None),
            signed_at >= now - timedelta(minutes=10),
            signed_at < now - timedelta(seconds=30),
        )
    )
    for deposit_id in deposit_ids:
        enqueue_task(deposit_convert_ton, deposit_id=deposit_id)


@worker_task_with_queue_manager(
    task_name="deposit.resume_ton_conversions", schedule=[{"cron": "45 * * * *"}]
)
async def deposit_resume_ton_conversions(
    session: Annotated[AsyncSession, TaskiqDepends(get_async_session)],
) -> None:
    """Re-enqueue GRAM deposits whose conversion ran out of retries."""
    migration = await balance_migration_service.get(session)
    if migration is None:
        return

    deposit_ids = await session.scalars(
        select(Deposit.id).where(
            Deposit.currency == Currency.ton,
            func.coalesce(Deposit.modified_at, Deposit.created_at)
            < utc_now() - timedelta(minutes=10),
            Deposit.status == DepositStatus.converting,
        )
    )
    for deposit_id in deposit_ids:
        log.warning("deposit.resume_ton_conversions", deposit_id=deposit_id)
        enqueue_task(deposit_convert_ton, deposit_id=deposit_id)
