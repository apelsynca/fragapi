import math
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Annotated

import structlog
from sqlalchemy import or_, select, update
from sqlalchemy.orm import selectinload
from taskiq import TaskiqDepends
from ton_core import Address, to_nano

from src.balance_migration.service import (
    balance_migration as balance_migration_service,
)
from src.config import settings
from src.enums import Currency
from src.exceptions import ResourceNotFound
from src.kit.jetton import from_usdt_units
from src.kit.utils import utc_now
from src.logging import Logger
from src.models import Deposit
from src.models.deposits import DepositStatus
from src.postgres import AsyncSession
from src.stonfi.client import stonfi_client
from src.stonfi.swap import build_ton_to_jetton_swap
from src.telegram_log.deposit import enqueue_new_deposit_admin_log_task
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
    """
    A received TON deposit: credit the USDT that STON.fi guarantees for it,
    then swap that TON to USDT on the wallet. Both steps are idempotent.
    """
    deposit = await _credit_converted_ton(session, deposit_id)
    if deposit is None:
        return

    # Release the transaction/connection before waiting for the Redis gate.
    await session.commit()
    await _swap_converted_ton(session, deposit, wallet_manager, send_gate)


async def _credit_converted_ton(
    session: AsyncSession, deposit_id: uuid.UUID
) -> Deposit | None:
    deposit = await session.scalar(
        select(Deposit)
        .where(Deposit.id == deposit_id)
        .options(selectinload(Deposit.ton_transaction))
        .with_for_update(of=Deposit)
    )
    if deposit is None:
        raise ResourceNotFound("Deposit not found")

    if deposit.currency != Currency.ton:
        log.warning("deposit.convert_ton.not_ton", deposit_id=deposit_id)
        return None

    if deposit.status == DepositStatus.completed:
        return deposit if deposit.swap_message_hash is None else None

    if deposit.status != DepositStatus.converting:
        log.warning(
            "deposit.convert_ton.wrong_status",
            deposit_id=deposit_id,
            status=deposit.status,
        )
        return None

    offer_nano = to_nano(deposit.amount)
    simulation = await stonfi_client.simulate_ton_to_usdt(offer_nano)

    # The swap gas is paid from the deposit as well, at the same rate.
    gas_units = math.ceil(
        simulation.gas_params.estimated_gas_consumption
        * simulation.min_ask_units
        / simulation.offer_units
    )
    credited_amount = from_usdt_units(max(0, simulation.min_ask_units - gas_units))

    await session.refresh(deposit.user, with_for_update=True)
    deposit.user.balance += Decimal(str(credited_amount))
    deposit.credited_amount = credited_amount
    deposit.status = DepositStatus.completed

    log.info(
        "deposit.convert_ton.credited",
        deposit_id=deposit_id,
        user_id=deposit.user_id,
        ton_amount=deposit.amount,
        credited_amount=credited_amount,
    )
    enqueue_new_deposit_admin_log_task(deposit=deposit)

    return deposit


async def _swap_converted_ton(
    session: AsyncSession,
    deposit: Deposit,
    wallet_manager: WalletManager,
    send_gate: WalletSendGate,
) -> None:
    async def save_hash(message_hash: str) -> None:
        deposit.swap_message_hash = message_hash
        await session.commit()

    # Another delivery of this same job may have swapped it while we waited.
    await session.refresh(deposit, attribute_names=["swap_message_hash"])
    await session.commit()
    if deposit.swap_message_hash is not None:
        return

    simulation = await stonfi_client.simulate_ton_to_usdt(to_nano(deposit.amount))
    swap_message = build_ton_to_jetton_swap(
        simulation,
        wallet_address=Address(settings.TON_ADDRESS),
        deadline=int(utc_now().timestamp()) + SWAP_DEADLINE,
    )

    try:
        await send_wallet_message(
            wallet_manager,
            send_gate,
            swap_message.to_builder(),
            ton_amount=swap_message.amount,
            on_signed=save_hash,
        )
    except BaseException:
        await session.rollback()
        log.exception("deposit.convert_ton.swap_failed", deposit_id=deposit.id)
        raise

    log.info(
        "deposit.convert_ton.swapped",
        deposit_id=deposit.id,
        offer_units=simulation.offer_units,
        min_ask_units=simulation.min_ask_units,
        swap_message_hash=deposit.swap_message_hash,
    )


@worker_task_with_queue_manager(
    task_name="deposit.resume_ton_conversions", schedule=[{"cron": "45 * * * *"}]
)
async def deposit_resume_ton_conversions(
    session: Annotated[AsyncSession, TaskiqDepends(get_async_session)],
) -> None:
    """Re-enqueue TON deposits whose conversion ran out of retries."""
    migration = await balance_migration_service.get(session)
    if migration is None:
        return

    deposit_ids = await session.scalars(
        select(Deposit.id).where(
            Deposit.currency == Currency.ton,
            Deposit.created_at > migration.created_at,
            Deposit.modified_at < utc_now() - timedelta(minutes=10),
            or_(
                Deposit.status == DepositStatus.converting,
                (Deposit.status == DepositStatus.completed)
                & Deposit.swap_message_hash.is_(None),
            ),
        )
    )
    for deposit_id in deposit_ids:
        log.warning("deposit.resume_ton_conversions", deposit_id=deposit_id)
        enqueue_task(deposit_convert_ton, deposit_id=deposit_id)
