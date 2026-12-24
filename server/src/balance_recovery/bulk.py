"""Proportional distributions. The caller owns the database transaction."""

import hashlib
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select, text

from src.balance_migration.service import balance_migration
from src.balance_recovery.service import _check_amount
from src.exceptions import BadRequest
from src.models import BalanceSnapshot, RestorationBatch, User
from src.postgres import AsyncSession

MICRO = 1_000_000


@dataclass(frozen=True, slots=True)
class Share:
    user_id: int
    owed_before: Decimal
    amount: Decimal

    @property
    def owed_after(self) -> Decimal:
        return self.owed_before - self.amount


@dataclass(frozen=True)
class Distribution:
    outstanding: Decimal
    total: Decimal
    recipients: int
    shares: list[Share]
    digest: str


def _usdt(units: int) -> Decimal:
    # The portfolio total can have more digits than a single account.
    return Decimal(f"{units}e-6")


def distribute(
    accounts: list[tuple[int, Decimal, Decimal]], mode: str, requested: Decimal
) -> Distribution:
    """Input is (id, available, outstanding), in ID order, from the verified ledger."""
    if mode not in ("budget", "percent"):
        raise BadRequest("Choose a fixed budget or a percentage.")
    _check_amount(requested, "Budget" if mode == "budget" else "Percentage", 6)
    if mode == "percent" and requested > 100:
        raise BadRequest("Percentage cannot exceed 100%.")
    if not accounts:
        raise BadRequest("There are no outstanding balances.", status_code=409)
    debts = []
    for user_id, balance, owed in accounts:
        if not balance.is_finite() or balance < 0 or not owed.is_finite() or owed <= 0:
            raise BadRequest(f"Reconcile invalid balances for user {user_id} first.")
        debts.append(int(owed * MICRO))
    total = sum(debts)
    units = int(requested * MICRO)
    budget = units if mode == "budget" else total * units // (100 * MICRO)
    if not budget:
        raise BadRequest("This percentage releases less than 0.000001 USDT.")
    if budget > total:
        raise BadRequest("Budget cannot exceed the outstanding balance.")

    # Largest remainders conserve every micro-USDT. For percentage mode use
    # the exact percentage as the quota, flooring only the portfolio budget.
    denominator = total if mode == "budget" else 100 * MICRO
    quotas = [divmod(units * debt, denominator) for debt in debts]
    leftover = budget - sum(base for base, _ in quotas)
    priority = sorted(
        range(len(accounts)), key=lambda i: (-quotas[i][1], accounts[i][0])
    )
    extra = set(priority[:leftover])
    digest = hashlib.sha256()
    shares = []
    for i, (user_id, balance, owed) in enumerate(accounts):
        credit = quotas[i][0] + int(i in extra)
        digest.update(f"{user_id}:{balance}:{debts[i]}:{credit};".encode())
        shares.append(Share(user_id, owed, _usdt(credit)))
    return Distribution(
        _usdt(total),
        _usdt(budget),
        sum(bool(s.amount) for s in shares),
        shares,
        digest.hexdigest(),
    )


async def plan_distribution(
    session: AsyncSession, mode: str, requested: Decimal, *, lock: bool = False
) -> Distribution:
    migration = await balance_migration.get(session)
    if not migration or not migration.recovery:
        raise BadRequest("Recovery is not active.", status_code=409)
    query = (
        select(User.id, User.balance, User.owed_balance)
        .join(BalanceSnapshot)
        .where(
            BalanceSnapshot.migration_id == migration.id,
            BalanceSnapshot.initial_owed > 0,
            User.owed_balance > 0,
        )
        .order_by(User.id)
    )
    if lock:
        query = query.with_for_update(of=User)
    rows = await session.execute(query)
    return distribute([tuple(row) for row in rows], mode, requested)


def check_preview(plan: Distribution, digest: str) -> None:
    if plan.digest != digest:
        raise BadRequest(
            "Balances changed. Review a new distribution before confirming.",
            status_code=409,
        )


async def confirm_distribution(
    session: AsyncSession,
    *,
    key: UUID,
    mode: str,
    requested: Decimal,
    digest: str,
    restored_by: str,
) -> RestorationBatch:
    actor = restored_by.strip()
    if not actor:
        raise BadRequest("Operator is required.")
    # Retries return the same receipt, even if the last outstanding debt closed.
    await session.execute(
        select(func.pg_advisory_xact_lock(int.from_bytes(key.bytes[:8], signed=True)))
    )
    existing = await session.get(RestorationBatch, key)
    if existing:
        if (
            existing.mode,
            existing.requested,
            existing.preview_digest,
            existing.restored_by,
        ) != (mode, requested, digest, actor):
            raise BadRequest(
                "Batch ID already used for a different distribution.", status_code=409
            )
        return existing
    try:
        plan = await plan_distribution(session, mode, requested, lock=True)
    except BadRequest as error:
        raise BadRequest(error.message, status_code=409) from error
    check_preview(plan, digest)
    batch = RestorationBatch(
        id=key,
        mode=mode,
        requested=requested,
        preview_digest=digest,
        restored_by=actor,
        recipients=plan.recipients,
        total=plan.total,
        outstanding=plan.outstanding,
    )
    session.add(batch)
    await session.flush()
    paid = [share for share in plan.shares if share.amount]
    # A single set-based update, with PostgreSQL NUMERIC preserving any finer
    # purchase fees. Audit the actual changes, never client-supplied values.
    result = await session.execute(
        text("""
        WITH updated AS (
            UPDATE users AS u
               SET balance = u.balance + a.amount,
                   owed_balance = u.owed_balance - a.amount,
                   modified_at = :now
              FROM unnest(CAST(:ids AS bigint[]),CAST(:credits AS numeric[])) AS a(id,amount)
             WHERE u.id = a.id AND u.owed_balance >= a.amount
         RETURNING u.id, u.balance, u.owed_balance, a.amount
        ), receipts AS (
            INSERT INTO balance_restorations
                (id,batch_id,user_id,idempotency_key,amount,balance_before,balance_after,
                 owed_before,owed_after,restored_by,created_at)
            SELECT gen_random_uuid(), :key, id, gen_random_uuid(), amount,
                   balance - amount, balance, owed_balance + amount, owed_balance, :actor, :now
              FROM updated RETURNING amount
        ) SELECT count(*),sum(amount) FROM receipts
    """),
        {
            "ids": [s.user_id for s in paid],
            "credits": [s.amount for s in paid],
            "key": key,
            "now": batch.created_at,
            "actor": actor,
        },
    )
    if result.one() != (plan.recipients, plan.total):
        raise RuntimeError("Restoration receipts do not match preview; rolling back")
    for obj in list(session.identity_map.values()):
        if isinstance(obj, User):
            session.expire(obj, ["balance", "owed_balance", "modified_at"])
    return batch
