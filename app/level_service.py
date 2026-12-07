from decimal import Decimal, ROUND_CEILING
from typing import Any

from config.settings import (
    MAX_LEVEL,
    MINING_MULTIPLIERS,
)


DUST_DECIMALS = 9


def get_upgrade_levels() -> list[int]:
    """Return all available upgrade milestone levels."""

    levels = list(range(1, 11))
    levels.extend([15, 20, 25, 30])
    levels.extend(range(40, MAX_LEVEL + 1, 10))

    return levels


def get_next_level(current_level: int) -> int | None:
    """Return the next available milestone level."""

    for level in get_upgrade_levels():
        if level > current_level:
            return level

    return None


def get_upgrade_price(
    current_level: int,
    target_level: int,
) -> int:
    """
    Return the upgrade price in TON.

    Level 1 is free to hold. The first paid milestone (Level 2)
    costs 2 TON. Later upgrades use the difference between levels.
    """

    if current_level < 1 or current_level > MAX_LEVEL:
        raise ValueError("Current level is outside the valid range.")

    if target_level <= current_level:
        raise ValueError("Target level must be higher than current level.")

    if target_level not in get_upgrade_levels():
        raise ValueError("Target level is not an available milestone.")

    if current_level == 1:
        return target_level

    return target_level - current_level


def get_upgrade_quote(
    current_level: int,
    price_ton_per_dust: float | Decimal | None = None,
) -> dict[str, Any]:
    """
    Return the next upgrade and available payment estimates.

    price_ton_per_dust must be the current market price of 1 DUST
    expressed in TON. The DUST amount is only an estimate until a
    transaction quote/payment verification is implemented.
    """

    next_level = get_next_level(current_level)

    if next_level is None:
        return {
            "success": False,
            "message": "You have reached the maximum level.",
        }

    price_ton = get_upgrade_price(current_level, next_level)

    multiplier = MINING_MULTIPLIERS.get(next_level)

    if multiplier is None:
        previous_levels = [
            level
            for level in MINING_MULTIPLIERS
            if level <= next_level
        ]

        if not previous_levels:
            raise ValueError(
                f"No mining multiplier is configured for level {next_level}."
            )

        multiplier = MINING_MULTIPLIERS[max(previous_levels)]

    price_dust = None

    if price_ton_per_dust is not None:
        dust_market_price = Decimal(str(price_ton_per_dust))

        if dust_market_price <= 0:
            raise ValueError("DUST market price must be greater than zero.")

        # Round upward to the token's configured display precision so
        # the estimate does not fall below the TON-equivalent amount.
        raw_dust_amount = Decimal(price_ton) / dust_market_price
        precision = Decimal("1").scaleb(-DUST_DECIMALS)
        price_dust = float(
            raw_dust_amount.quantize(
                precision,
                rounding=ROUND_CEILING,
            )
        )

    return {
        "success": True,
        "current_level": current_level,
        "next_level": next_level,
        "price_ton": price_ton,
        "price_dust": price_dust,
        "dust_price_ton": (
            float(Decimal(str(price_ton_per_dust)))
            if price_ton_per_dust is not None
            else None
        ),
        "payment_options": ["TON", "DUST"],
        "mining_multiplier": multiplier,
        "max_level": MAX_LEVEL,
        "dust_quote_is_estimate": True,
    }
