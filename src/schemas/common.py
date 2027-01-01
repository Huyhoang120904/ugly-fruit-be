"""Field types shared by several schema modules."""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime

from src.utils.clock import VN_TZ, as_utc


def _to_utc_input(value: datetime) -> datetime:
    try:
        utc_value = value.astimezone(UTC)
        utc_value.astimezone(VN_TZ)
    except OverflowError as exc:
        raise ValueError("Datetime is out of range.") from exc
    return utc_value


# Request timestamp: the offset is mandatory and the value is normalised to UTC for storage.
OffsetDateTime = Annotated[AwareDatetime, AfterValidator(_to_utc_input)]

# Response timestamp: always serialised with an explicit UTC offset.
UtcDateTime = Annotated[datetime, AfterValidator(as_utc)]
