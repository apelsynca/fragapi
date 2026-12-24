"""One-off recovery cutover and internal repayments. The caller owns the transaction."""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, insert, literal, select, update

from src.balance_migration.service import balance_migration
from src.exceptions import BadRequest, ResourceNotFound
from src.models import BalanceMigration, BalanceRestoration, BalanceSnapshot, User
from src.postgres import AsyncSession


@dataclass(frozen=True)
class RecoveryPlan:
    rate: Decimal
    users: int
    affected: int
    total_ton: Decimal
    total_owed: Decimal


@dataclass(frozen=True)
class LedgerApproval:
    """Digest from the independently reconciled CSV, not from deployment logs."""

    sha256: str


def _decimal_string(value: Decimal) -> str:
    if not value:
        return "0"
    raw = format(value, "f")
    return raw.rstrip("0").rstrip(".") if "." in raw else raw


def _check_amount(value: Decimal, name: str, places: int) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise BadRequest(f"{name} must be a positive finite decimal")
    if value >= 10**18 or value != value.quantize(Decimal(1).scaleb(-places)):
        raise BadRequest(f"{name} out of range or more than {places} decimal places")


def _opening_debt(rate: Decimal):
    # Round up once per user: never discard a positive balance, even below one micro-USDT.
    return func.ceil(User.balance * rate * 1_000_000) * Decimal("0.000001")


async def preview_recovery(
    session: AsyncSession,
    rate: Decimal,
    verified: Mapping[int, Decimal] | LedgerApproval | None = None,
) -> RecoveryPlan:
    _check_amount(rate, "Rate", 10)
    if await balance_migration.is_migrated(session):
        raise BadRequest("Balances are already migrated to USDT")

    # Match the offline verifier's canonical numeric ID order and decimal text.
    digest = None
    if isinstance(verified, LedgerApproval):
        digest = hashlib.sha256(
            f"fragapi-recovery-v1:{_decimal_string(rate)}\n".encode()
        )
    rows = await session.stream(
        select(User.id, User.balance, User.owed_balance)
        .order_by(User.id)
        .execution_options(yield_per=1000)
    )
    count = 0
    async for user_id, balance, owed in rows:
        count += 1
        if not balance.is_finite() or balance < 0 or owed != 0:
            raise BadRequest(f"Invalid balance or existing debt for user {user_id}")
        if digest is not None:
            digest.update(f"{user_id},{_decimal_string(balance)}\n".encode())
        elif isinstance(verified, Mapping) and verified.get(user_id) != balance:
            raise BadRequest(
                f"Missing or mismatched verified balance for user {user_id}"
            )
    if not count:
        raise BadRequest("No users to recover")
    if isinstance(verified, LedgerApproval):
        if digest is None or digest.hexdigest() != verified.sha256:
            raise BadRequest(
                "Verified ledger or rate differs from this database preview"
            )
    elif verified is not None and len(verified) != count:
        raise BadRequest("Verified balances contain unknown users")

    opening = _opening_debt(rate)
    users, affected, total_ton, total_owed, maximum = (
        await session.execute(
            select(
                func.count(User.id),
                func.count().filter(User.balance > 0),
                func.sum(User.balance),
                func.sum(opening),
                func.max(opening),
            )
        )
    ).one()
    if maximum >= 10**18:
        raise BadRequest("Converted balance exceeds supported USDT range")
    return RecoveryPlan(rate, users, affected, total_ton, total_owed)


async def apply_recovery(
    session: AsyncSession,
    *,
    rate: Decimal,
    verified: Mapping[int, Decimal] | LedgerApproval,
    expected_owed: Decimal,
) -> RecoveryPlan:
    """Recheck the independently verified ledger under lock. Never send a swap."""
    if not verified:
        raise BadRequest("Verified balances are required")
    await balance_migration.lock_cutover(session)
    plan = await preview_recovery(session, rate, verified)
    if not expected_owed.is_finite() or plan.total_owed != expected_owed:
        raise BadRequest("Outstanding total differs from the confirmed preview")

    migration = BalanceMigration(
        recovery=True,
        rate=rate,
        users_count=plan.users,
        ton_nano_swapped=0,
        usdt_units_received=0,
        swap_message_hash=None,
    )
    session.add(migration)
    await session.flush()
    await session.execute(
        insert(BalanceSnapshot).from_select(
            ["user_id", "migration_id", "original_ton", "initial_owed"],
            select(User.id, literal(migration.id), User.balance, _opening_debt(rate)),
        )
    )
    await session.execute(
        update(User)
        .where(User.id == BalanceSnapshot.user_id)
        .values(balance=0, owed_balance=BalanceSnapshot.initial_owed)
        .execution_options(synchronize_session=False)
    )
    count, ton, owed = (
        await session.execute(
            select(
                func.count(),
                func.sum(BalanceSnapshot.original_ton),
                func.sum(User.owed_balance),
            )
            .select_from(User)
            .join(BalanceSnapshot)
            .where(User.balance == 0, User.owed_balance == BalanceSnapshot.initial_owed)
        )
    ).one()
    if (count, ton, owed) != (plan.users, plan.total_ton, plan.total_owed):
        raise RuntimeError("Recovery reconciliation failed; roll back the transaction")
    session.expire_all()
    return plan


async def restore_balance(
    session: AsyncSession,
    *,
    user_id: int,
    amount: Decimal,
    restored_by: str,
    idempotency_key: UUID,
    expected_balances: tuple[Decimal, Decimal] | None = None,
) -> BalanceRestoration:
    """Release verified debt into spendable funds. No deposits or purchases are created."""
    _check_amount(amount, "Amount", 6)
    actor = restored_by.strip()
    if not actor or not isinstance(idempotency_key, UUID):
        raise BadRequest("Operator and idempotency key are required")
    # Serialize retries even if the same key is submitted for different accounts.
    key = int.from_bytes(idempotency_key.bytes[:8], signed=True)
    await session.execute(select(func.pg_advisory_xact_lock(key)))
    existing = await session.scalar(
        select(BalanceRestoration).where(
            BalanceRestoration.idempotency_key == idempotency_key
        )
    )
    if existing is not None:
        if (existing.user_id, existing.amount, existing.restored_by) != (
            user_id,
            amount,
            actor,
        ):
            raise BadRequest(
                "Idempotency key reused for a different restoration", status_code=409
            )
        return existing

    user = await session.get(
        User, user_id, with_for_update=True, populate_existing=True
    )
    if user is None:
        raise ResourceNotFound("User not found")
    # Check the reviewed (available, owed) pair under the same lock as the transfer.
    # A retry of an already committed key returns its receipt above, even if stale.
    if expected_balances is not None and expected_balances != (
        user.balance,
        user.owed_balance,
    ):
        raise BadRequest(
            "Balances changed. Review the current amounts and preview again.",
            status_code=409,
        )
    if amount > user.owed_balance:
        raise BadRequest("Amount exceeds outstanding balance")
    if not user.balance.is_finite() or user.balance < 0:
        raise BadRequest("Invalid spendable balance")
    before, owed = user.balance, user.owed_balance
    # PostgreSQL NUMERIC addition preserves any fractional fees on the live account.
    await session.execute(
        update(User)
        .where(User.id == user_id)
        .values(
            balance=User.balance + amount,
            owed_balance=User.owed_balance - amount,
        )
        .execution_options(synchronize_session=False)
    )
    await session.refresh(user)
    entry = BalanceRestoration(
        user_id=user_id,
        amount=amount,
        restored_by=actor,
        idempotency_key=idempotency_key,
        balance_before=before,
        balance_after=user.balance,
        owed_before=owed,
        owed_after=user.owed_balance,
    )
    session.add(entry)
    await session.flush()
    return entry
