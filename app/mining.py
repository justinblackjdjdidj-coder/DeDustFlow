from datetime import datetime, timedelta, timezone

from config.settings import (
    BASE_MINING_RATE,
    MINING_CYCLE_HOURS,
    MINING_MULTIPLIERS,
)


def get_mining_rate(level: int) -> float:
    """Return the DUST mining rate for a user's level."""

    multiplier = MINING_MULTIPLIERS.get(level)

    if multiplier is None:
        available_levels = [
            lvl for lvl in MINING_MULTIPLIERS if lvl <= level
        ]

        if not available_levels:
            multiplier = 1.0
        else:
            highest_level = max(available_levels)
            multiplier = MINING_MULTIPLIERS[highest_level]

    return BASE_MINING_RATE * multiplier


def calculate_mined_dust(
    level: int,
    started_at: datetime,
    current_time: datetime | None = None,
) -> float:
    """Calculate DUST accumulated during the current mining cycle."""

    if current_time is None:
        current_time = datetime.now(timezone.utc)

    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)

    elapsed_seconds = (
        current_time - started_at
    ).total_seconds()

    elapsed_seconds = max(0, elapsed_seconds)

    cycle_seconds = MINING_CYCLE_HOURS * 3600
    elapsed_seconds = min(elapsed_seconds, cycle_seconds)

    mining_rate = get_mining_rate(level)

    mined_dust = mining_rate * (elapsed_seconds / 3600)

    return round(mined_dust, 4)


def is_mining_cycle_complete(
    started_at: datetime,
    current_time: datetime | None = None,
) -> bool:
    """Check whether the mining cycle has ended."""

    if current_time is None:
        current_time = datetime.now(timezone.utc)

    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)

    cycle_duration = timedelta(hours=MINING_CYCLE_HOURS)

    return current_time >= started_at + cycle_duration