"""Controllable "now" and Vietnam local-date helpers for business date rules."""

from datetime import UTC, date, datetime, timedelta, timezone

from src.core.database import utc_now

# Vietnam has no daylight saving, so a fixed offset matches Asia/Ho_Chi_Minh without tzdata.
VN_TZ = timezone(timedelta(hours=7), "Asia/Ho_Chi_Minh")


def now() -> datetime:
    """Return the current UTC instant. Tests replace this to freeze time."""
    return utc_now()


def vn_date(moment: datetime) -> date:
    """Return the Vietnam calendar date of an aware instant."""
    return moment.astimezone(VN_TZ).date()


def vn_today() -> date:
    """Return today's date in Vietnam."""
    return vn_date(now())


def as_utc(value: datetime) -> datetime:
    """Return an aware UTC datetime. SQLite returns the stored UTC value without tzinfo."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
