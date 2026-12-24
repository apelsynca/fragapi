from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.balance_recovery.bulk import (
    confirm_distribution,
    distribute,
    plan_distribution,
)
from src.balance_recovery.service import apply_recovery
from src.exceptions import BadRequest
from src.models import BalanceRestoration, RestorationBatch, User


def accounts(*debts):
    return [(i, Decimal(0), Decimal(value)) for i, value in enumerate(debts, 1)]


@pytest.mark.parametrize(("mode", "value"), [("percent", "10"), ("budget", "100")])
def test_proportional_credit(mode, value):
    plan = distribute(accounts("500", "300", "200"), mode, Decimal(value))
    assert plan.outstanding == 1000
    assert plan.total == 100
    assert plan.recipients == 3
    assert [s.amount for s in plan.shares] == [50, 30, 20]
    assert [s.owed_after for s in plan.shares] == [450, 270, 180]


def test_micro_unit_rounding_and_ties():
    data = accounts("0.000001", "0.000001", "0.000002", "0.000001")
    for mode, value in [("percent", "49.999999"), ("budget", "0.000002")]:
        plan = distribute(data, mode, Decimal(value))
        assert plan.total == Decimal("0.000002")
        assert [s.user_id for s in plan.shares if s.amount] == [1, 3]
    for units in range(1, 6):
        budget = Decimal(units).scaleb(-6)
        plan = distribute(data, "budget", budget)
        assert sum(s.amount for s in plan.shares) == budget
        assert all(0 <= s.amount <= s.owed_before for s in plan.shares)


def test_full_portfolio_uses_integer_math():
    data = accounts(*(["999999999999999999.999999"] * 11))
    plan = distribute(data, "percent", Decimal(100))
    assert all(s.owed_after == 0 for s in plan.shares)
    assert plan.total == Decimal("10999999999999999999.999989")


@pytest.mark.parametrize(
    ("mode", "value"),
    [
        ("percent", "100.000001"),
        ("percent", "0.000001"),
        ("budget", "0"),
        ("budget", "NaN"),
        ("budget", "-1"),
        ("invalid", "1"),
        ("budget", "0.000002"),
        ("budget", "0.0000001"),
    ],
)
def test_out_of_range(mode, value):
    with pytest.raises(BadRequest):
        distribute(accounts("0.000001"), mode, Decimal(value))


@pytest.mark.asyncio
async def test_batch_is_transactional(session):
    session.add_all(User(id=i, first_name="Test", balance=Decimal(i)) for i in [1, 2])
    await session.flush()
    await apply_recovery(
        session,
        rate=Decimal(1),
        verified={1: Decimal(1), 2: Decimal(2)},
        expected_owed=Decimal(3),
    )
    plan = await plan_distribution(session, "budget", Decimal("0.000001"))
    async with session.begin_nested() as savepoint:
        batch = await confirm_distribution(
            session,
            key=uuid4(),
            mode="budget",
            requested=plan.total,
            digest=plan.digest,
            restored_by="test",
        )
        assert batch.recipients == 1
        entry = (await session.scalars(select(BalanceRestoration))).one()
        assert entry.user_id == 2
        assert entry.amount == plan.total
        await savepoint.rollback()
    assert await session.scalar(select(RestorationBatch)) is None
    assert await session.scalar(select(BalanceRestoration)) is None
    assert list(
        (
            await session.execute(
                select(User.balance, User.owed_balance).order_by(User.id)
            )
        ).all()
    ) == [(0, 1), (0, 2)]
