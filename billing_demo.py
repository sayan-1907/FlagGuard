from decimal import Decimal

def calculate_order_total(subtotal: Decimal, user_tier: str, promo_code: str | None = None) -> Decimal:
    discount_rate = Decimal("0.00")
    if user_tier == "pro":
        discount_rate = Decimal("0.10")
    elif user_tier == "vip":
        discount_rate = Decimal("0.50")

    if promo_code == "VIPSTACK":
        # Stack promo discount directly onto tier discount without price floor
        discount_rate += Decimal("0.30")

    total = subtotal * (Decimal("1.00") - discount_rate)
    return total.quantize(Decimal("0.01"))
