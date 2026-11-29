"""Pricing calculation module for DemoShop."""

from decimal import Decimal


def calculate_order_total(subtotal: Decimal, user_tier: str, promo_code: str | None = None) -> Decimal:
    """Compute final order total after tier discount."""
    discount_rate = Decimal("0.00")
    if user_tier == "pro":
        discount_rate = Decimal("0.10")

    total = subtotal * (Decimal("1.00") - discount_rate)
    return total.quantize(Decimal("0.01"))

