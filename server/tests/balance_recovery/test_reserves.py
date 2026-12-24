import argparse
from decimal import Decimal

import pytest

from scripts.check_reserves import amount, get_coverage
from src.config import settings
from src.enums import Currency
from src.models import Deposit
from src.models.deposits import DepositStatus
from tests.fixtures.random_objects import create_ton_transaction, create_transaction


@pytest.mark.asyncio
async def test_reserve_check_requires_cutover(session):
    with pytest.raises(ValueError, match="cutover"):
        await get_coverage(session)


@pytest.mark.asyncio
async def test_coverage_excludes_debt_but_counts_proposed_restorations(
    session, user, balances_migrated, save_fixture, monkeypatch
):
    monkeypatch.setattr(settings, "WALLET_TON_GAS_RESERVE", 3)
    user.balance = Decimal("1.000001")
    user.owed_balance = Decimal(50)
    await session.flush()
    report = await get_coverage(session)
    assert not report.blockers(Decimal("2.000001"), Decimal(3), Decimal(1))
    assert report.blockers(Decimal(2), Decimal(3), Decimal(1))
    assert report.blockers(Decimal(3), Decimal(2), Decimal(1))
    assert report.blockers(Decimal(200), Decimal(3), Decimal(51))
    await save_fixture(
        Deposit(
            currency=Currency.ton,
            user=user,
            amount=1,
            hash="ton",
            status=DepositStatus.converting,
        )
    )
    await save_fixture(
        Deposit(
            currency=Currency.ton,
            user=user,
            amount=1,
            hash="old",
            status=DepositStatus.completed,
            credited_amount=1.5,
        )
    )
    tx = await create_ton_transaction(save_fixture)
    purchase = await create_transaction(save_fixture, user=user, ton_transaction=tx)
    purchase.outgoing_message_hash = tx.hash
    await session.flush()
    pending = await get_coverage(session)
    assert pending.unverified_credits == 1
    assert pending.unresolved_purchases == pending.conversions == 1
    assert pending.blockers(Decimal(20), Decimal(3), Decimal(1))


@pytest.mark.parametrize("bad", ["-0.1", "inf", "NaN", "1.0000000001", "1e60"])
def test_wallet_inputs(bad):
    with pytest.raises(argparse.ArgumentTypeError):
        amount(bad)
