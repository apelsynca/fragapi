"""Delivery of committed GRAM credits, independent of wallet and swap retries."""

import asyncio
from datetime import timedelta
from uuid import UUID

import structlog
from aiogram.exceptions import TelegramRetryAfter
from sqlalchemy import select

from src.kit.utils import utc_now
from src.logging import Logger
from src.models.deposits import GramDepositAlert
from src.telegram_log.admin_sender import admin_telegram_notification_sender
from src.worker import broker, enqueue_task, worker_task_with_queue_manager
from src.worker.sqlalchemy import WorkerAsyncSessionDependency

log: Logger = structlog.get_logger()


@broker.task(task_name="deposit.deliver_gram_alert")
async def deliver_gram_alert(
    deposit_id: UUID, session: WorkerAsyncSessionDependency
) -> None:
    # Only lock the outbox row, never the deposit or user during Telegram I/O.
    alert = await session.scalar(
        select(GramDepositAlert)
        .where(
            GramDepositAlert.deposit_id == deposit_id,
            GramDepositAlert.next_attempt_at <= utc_now(),
        )
        .with_for_update(skip_locked=True)
    )
    if alert is None:
        return

    try:
        async with asyncio.timeout(15):
            await admin_telegram_notification_sender.send(
                text=alert.text, with_notification=True
            )
    except Exception as exc:
        alert.attempts += 1
        delay = min(3600, 60 * 2 ** min(alert.attempts - 1, 6))
        if isinstance(exc, TelegramRetryAfter):
            delay = max(delay, exc.retry_after + 1)
        alert.next_attempt_at = utc_now() + timedelta(seconds=delay)
        await session.commit()
        log.exception(
            "deposit.gram_alert.retry",
            deposit_id=deposit_id,
            attempt=alert.attempts,
            delay=delay,
        )
        return

    await session.delete(alert)
    await session.commit()
    log.info("deposit.gram_alert.delivered", deposit_id=deposit_id)


@worker_task_with_queue_manager(
    task_name="deposit.retry_gram_alerts", schedule=[{"cron": "* * * * *"}]
)
async def retry_gram_alerts(session: WorkerAsyncSessionDependency) -> None:
    due = await session.scalars(
        select(GramDepositAlert.deposit_id)
        .where(GramDepositAlert.next_attempt_at <= utc_now())
        .order_by(GramDepositAlert.next_attempt_at)
        .limit(100)
    )
    for deposit_id in due:
        enqueue_task(deliver_gram_alert, deposit_id=deposit_id)
