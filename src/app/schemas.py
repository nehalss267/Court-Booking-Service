import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must include a timezone offset")
    return value


AwareDatetime = Annotated[datetime, AfterValidator(_require_aware)]


class PriceQuote(BaseModel):
    amount_minor: int
    currency: str
    pricing_band: str


class HoldCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    court_id: uuid.UUID
    start_at: AwareDatetime
    end_at: AwareDatetime


class HoldResponse(BaseModel):
    id: uuid.UUID
    status: str
    court_id: uuid.UUID
    start_at: AwareDatetime
    end_at: AwareDatetime
    expires_at: AwareDatetime
    price_quote: PriceQuote


class BookingResponse(BaseModel):
    id: uuid.UUID
    status: str
    court_id: uuid.UUID
    start_at: AwareDatetime
    end_at: AwareDatetime
    amount_minor: int
    currency: str
    pricing_band: str


class HoldBrief(BaseModel):
    id: uuid.UUID
    status: str
    expires_at: AwareDatetime


class ConfirmResponse(BaseModel):
    booking: BookingResponse
    hold: HoldBrief


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class RefundResponse(BaseModel):
    outcome: str
    amount_minor: int
    currency: str
    policy: str


class CancelResponse(BaseModel):
    id: uuid.UUID
    status: str
    cancelled_at: AwareDatetime
    refund: RefundResponse


class SlotResponse(BaseModel):
    start_at: AwareDatetime
    end_at: AwareDatetime
    available: bool
    price_quote: PriceQuote | None = None


class OccupiedInterval(BaseModel):
    start_at: AwareDatetime
    end_at: AwareDatetime
    kind: str


class AvailabilityResponse(BaseModel):
    court_id: uuid.UUID
    venue_id: uuid.UUID
    timezone: str
    from_: AwareDatetime = Field(alias="from")
    to: AwareDatetime
    availability_is_advisory: bool = True
    slots: list[SlotResponse]
    occupied_intervals: list[OccupiedInterval]

    model_config = ConfigDict(populate_by_name=True)


class VenueResponse(BaseModel):
    id: uuid.UUID
    name: str
    timezone: str
    currency: str


class CourtResponse(BaseModel):
    id: uuid.UUID
    venue_id: uuid.UUID
    name: str


class RecurringCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    court_id: uuid.UUID
    weekday: int = Field(ge=1, le=7)
    local_start_time: str
    duration_minutes: int = Field(gt=0)
    timezone: str
    first_date: date
    occurrence_count: int | None = Field(default=None, ge=1)
    until_date: date | None = None


class RecurringOccurrence(BaseModel):
    booking_id: uuid.UUID
    start_at: AwareDatetime
    end_at: AwareDatetime
    status: str


class RecurringResponse(BaseModel):
    series_id: uuid.UUID
    status: str
    created_occurrences: int
    occurrences: list[RecurringOccurrence]


class CourtUtilization(BaseModel):
    court_id: uuid.UUID
    total_open_minutes: int
    booked_minutes: int
    utilization_percent: float


class UtilizationResponse(BaseModel):
    venue_id: uuid.UUID
    week_start: date
    timezone: str
    utilization_basis: str
    total_open_minutes: int
    booked_minutes: int
    utilization_percent: float
    active_hold_minutes: int
    courts: list[CourtUtilization]


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, object] = Field(default_factory=dict)
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorDetail
