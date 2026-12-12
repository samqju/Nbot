"""UTC clock helpers shared by V6 domain records."""

from datetime import datetime, timezone


def as_utc(value: datetime) -> datetime:
    """Return an aware datetime normalized to UTC; reject ambiguous naive values."""
    if not isinstance(value, datetime):
        raise TypeError("value must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must include an explicit timezone")
    return value.astimezone(timezone.utc)


def utc_now() -> datetime:
    """Return the current timezone-aware UTC time."""
    return datetime.now(timezone.utc)
