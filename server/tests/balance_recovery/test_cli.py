from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from scripts import migrate_balances_to_usdt as command
from src.balance_recovery.service import RecoveryPlan


@pytest.mark.parametrize(
    "contents",
    [
        "user_id,balance\n1,2",
        "user_id,balance_ton\n1,2\n1,3",
        "user_id,balance_ton\n1,NaN",
        "user_id,balance_ton\n1,-1",
        "user_id,balance_ton\n1,2,3",
    ],
)
def test_invalid_csv(tmp_path, contents):
    csv = tmp_path / "ledger.csv"
    csv.write_text(contents)
    with pytest.raises(
        ValueError, match="Expected CSV header|Invalid or duplicate verified row"
    ):
        command._read_verified(csv)


def test_preview_default_and_required_apply_inputs(tmp_path, monkeypatch):
    csv = tmp_path / "ledger.csv"
    csv.write_text("user_id,balance_ton\n11,1.0000000000000001\n")
    plan = RecoveryPlan(
        Decimal(1), 1, 1, Decimal("1.0000000000000001"), Decimal("1.000001")
    )
    run = AsyncMock(return_value=plan)
    monkeypatch.setattr(command, "_recovery", run)
    runner = CliRunner()
    args = ["recovery", "--rate", "1"]
    for extra in [["--expected-owed", "1.000001"], ["--verified-balances", str(csv)]]:
        assert runner.invoke(command.cli, [*args, "--apply", *extra]).exit_code != 0
    run.assert_not_called()
    preview = runner.invoke(command.cli, [*args, "--verified-balances", str(csv)])
    assert preview.exit_code == 0
    assert "DRY RUN" in preview.output
    assert "1.000001 USDT" in preview.output
    run.assert_awaited_once_with(Decimal(1), {11: plan.total_ton}, None)
