from src.config import settings

# Gas of a USDT jetton transfer (~0.02 GRAM, the rest of attached TON returns)
USDT_NETWORK_FEE = 0.03  # in USDT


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

    def total_cost(self, amount: float) -> float:
        """What the user is charged for sending `amount` USDT."""
        return self.with_markup(self.with_network_fee(amount))

    def approx_before_fees(self, total: float) -> float:
        """Approximate inverse of `total_cost` (0 for totals within the network fee)."""
        if total <= self.network_fee:
            return 0
        return total / (1 + self.markup) - self.network_fee


fee_calculator = FeeCalculator()
