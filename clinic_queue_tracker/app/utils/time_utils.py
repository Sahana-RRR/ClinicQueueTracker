"""Centralized clinic local clock and date/time validation helpers."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.config import settings
from app.utils.constants import MIN_BOOKING_LEAD_TIME_MINS
from app.utils.exceptions import BadRequestError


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


def _is_ascii_digits(text: str) -> bool:
    if len(text) == 0:
        return False
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if ch < "0" or ch > "9":
            return False
        idx = idx + 1
    return True


def parse_iso_date(date_str: str) -> date:
    """Strictly parse YYYY-MM-DD calendar dates, raising ValueError on malformed values."""
    if len(date_str) != 10 or date_str[4] != "-" or date_str[7] != "-":
        raise ValueError("Date must be in YYYY-MM-DD format")
    year_s, month_s, day_s = date_str[0:4], date_str[5:7], date_str[8:10]
    if not (_is_ascii_digits(year_s) and _is_ascii_digits(month_s) and _is_ascii_digits(day_s)):
        raise ValueError("Date must contain digits in YYYY-MM-DD format")
    return date(int(year_s), int(month_s), int(day_s))


def parse_hhmm_time(time_str: str) -> tuple[int, int]:
    """Strictly parse 24-hour HH:MM strings, raising ValueError on malformed values."""
    if len(time_str) != 5 or time_str[2] != ":":
        raise ValueError("Time must be in HH:MM 24-hour format")
    hour_s, min_s = time_str[0:2], time_str[3:5]
    if not (_is_ascii_digits(hour_s) and _is_ascii_digits(min_s)):
        raise ValueError("Time must contain digits in HH:MM format")
    hour = int(hour_s)
    minute = int(min_s)
    if hour > 23 or minute > 59:
        raise ValueError("Time must be between 00:00 and 23:59")
    return hour, minute


def ensure_booking_window(
    appt_date: str,
    appt_time: str,
    now: datetime,
    min_lead_mins: int = MIN_BOOKING_LEAD_TIME_MINS,
) -> None:
    """Reject dates before today and same-day slots less than min_lead_mins from now."""
    try:
        target_date = parse_iso_date(appt_date)
    except ValueError as exc:
        raise BadRequestError(str(exc), "INVALID_DATE_FORMAT") from exc
    if target_date < now.date():
        raise BadRequestError(
            f"Appointment date ({appt_date}) cannot be before today ({now.date().isoformat()})",
            "PAST_APPOINTMENT_SLOT",
        )
    try:
        hour, minute = parse_hhmm_time(appt_time)
    except ValueError as exc:
        raise BadRequestError(str(exc), "INVALID_TIME_FORMAT") from exc
    slot_dt = datetime(target_date.year, target_date.month, target_date.day, hour, minute)
    if slot_dt < now:
        raise BadRequestError(
            f"Appointment slot {appt_date} {appt_time} is in the past; please choose an upcoming time",
            "PAST_APPOINTMENT_SLOT",
        )
    if target_date == now.date() and slot_dt < now + timedelta(minutes=min_lead_mins):
        earliest = (now + timedelta(minutes=min_lead_mins)).strftime("%H:%M")
        raise BadRequestError(
            f"Same-day appointments must be booked at least {min_lead_mins} minutes in advance "
            f"(earliest allowed today: {earliest})",
            "BOOKING_LEAD_TIME_NOT_MET",
        )
