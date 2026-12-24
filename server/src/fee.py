from decimal import ROUND_DOWN, Decimal
from typing import NamedTuple

from src.config import settings
from src.kit.jetton import USDT_DECIMALS

# Gas of a USDT jetton transfer (~0.02 GRAM, the rest of attached GRAM returns)
USDT_NETWORK_FEE = 0.03  # in USDT


class PurchaseDebit(NamedTuple):
    balance: Decimal
    owed: Decimal


class FeeCalculator:
    """
    Single source of truth for purchase pricing.

    total cost = (amount + network fee) * (1 + API markup)

    Purchases are paid in USDT, so every amount here is in USDT.
    """

    @property
    def network_fee(self) -> float:
        return USDT_NETWORK_FEE

    @property
    def markup(self) -> float:
        # Read on every call so settings changes (and test patches) apply.
        return settings.API_PRICE_MARKUP

    def with_network_fee(self, amount: float) -> float:
        """Amount plus the blockchain fee."""
        return amount + self.network_fee

    def with_markup(self, amount: float) -> float:
        """Amount plus the API markup."""
        return amount * (1 + self.markup)

    def split_debit(self, amount: Decimal, owed_balance: Decimal) -> PurchaseDebit:
        """Only the percentage markup can be paid from outstanding USDT."""
        base = amount + Decimal(str(self.network_fee))
        commission = base * Decimal(str(self.markup))
        if owed_balance < commission:
            return PurchaseDebit(base + (commission - owed_balance), owed_balance)

        # Outstanding balances are whole micro-USDT. Waive any smaller fraction
        # rather than overdraw the ledger or charge it to the available balance.
        covered = commission.quantize(Decimal(1).scaleb(-USDT_DECIMALS), ROUND_DOWN)
        return PurchaseDebit(base, covered)

    def debit(self, amount: Decimal) -> Decimal:
        return self.split_debit(amount, Decimal(0)).balance

    def total_cost(self, amount: float) -> float:
        """What the user is charged for sending `amount` USDT."""
        return float(self.debit(Decimal(str(amount))))

    def approx_before_fees(self, total: float) -> float:
        """Approximate inverse of `total_cost` (0 for totals within the network fee)."""
        if total <= self.network_fee:
            return 0
        return total / (1 + self.markup) - self.network_fee


fee_calculator = FeeCalculator()
