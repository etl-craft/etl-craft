"""UTC instants read from database timestamps."""

from datetime import UTC, datetime


def as_utc(value: object) -> datetime:
    """Read a datetime or ISO timestamp as an aware UTC instant."""
    result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return result.replace(tzinfo=UTC) if result.tzinfo is None else result.astimezone(UTC)


def elapsed_seconds(start: datetime | None, end: datetime | None) -> float | None:
    """Seconds from ``start`` to ``end`` as UTC instants; ``None`` when either is missing.

    An ``end`` before ``start``, from clock skew between hosts, reads as zero.
    """
    if start is None or end is None:
        return None
    return max((as_utc(end) - as_utc(start)).total_seconds(), 0.0)


def duration_text(seconds: float | None) -> str:
    """Render a measured duration without spurious precision; ``not recorded`` when absent."""
    if seconds is None:
        return "not recorded"
    value = max(0, seconds)
    if value < 60:
        return f"{value:.1f}s" if value != round(value) else f"{value:.0f}s"
    minutes, rest = divmod(round(value), 60)
    if minutes < 60:
        return f"{minutes}m {rest:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"
