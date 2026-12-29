"""Centralized clinic local clock helpers."""

from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import settings


def get_clinic_tz() -> ZoneInfo:
    return ZoneInfo(settings.clinic_timezone)


def clinic_now_naive() -> datetime:
    """Return current local clinic datetime as naive datetime matching slot strings."""
    return datetime.now(get_clinic_tz()).replace(tzinfo=None)


def to_clinic_naive(dt: datetime) -> datetime:
    """Convert an aware datetime to naive clinic local time, or return naive as-is."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(get_clinic_tz()).replace(tzinfo=None)
