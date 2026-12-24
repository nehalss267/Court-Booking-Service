import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import ApiError
from app.models import Reservation
from app.pricing import PricingContext, load_pricing_context, quote_for_interval
from app.schemas import (
    AvailabilityResponse,
    OccupiedInterval,
    PriceQuote,
    SlotResponse,
)


def _covered_by_open_hours(
    context: PricingContext, start: datetime, end: datetime
) -> bool:
    tz = ZoneInfo(context.venue.timezone)
    local_start = start.astimezone(tz)
    local_end = end.astimezone(tz)
    if local_start.date() != local_end.date():
        return False
    weekday = local_start.isoweekday()
    return any(
        item.weekday == weekday
        and item.opens_local <= local_start.time()
        and item.closes_local >= local_end.time()
        for item in context.openings
    )


def get_availability(
    session: Session,
    court_id: uuid.UUID,
    from_at: datetime,
    to_at: datetime,
    slot_minutes: int,
    include_prices: bool,
    settings: Settings,
) -> AvailabilityResponse:
    context = load_pricing_context(session, court_id)
    start_utc = from_at.astimezone(UTC)
    end_utc = to_at.astimezone(UTC)
    if start_utc >= end_utc:
        raise ApiError(422, "INVALID_INTERVAL", "from must be before to.")
    if end_utc - start_utc > timedelta(days=settings.booking_horizon_days):
        raise ApiError(422, "OUTSIDE_BOOKING_HORIZON", "Requested window is too large.")
    if slot_minutes <= 0 or slot_minutes % 60 != 0:
        raise ApiError(
            422, "INVALID_SLOT_SIZE", "slot_minutes must be a positive multiple of 60."
        )

    occupied_rows = list(
        session.scalars(
            select(Reservation).where(
                Reservation.court_id == court_id,
                Reservation.start_at < end_utc,
                Reservation.end_at > start_utc,
                or_(
                    and_(
                        Reservation.kind == "booking",
                        Reservation.state == "confirmed",
                    ),
                    and_(
                        Reservation.kind == "hold",
                        Reservation.state == "active",
                        Reservation.expires_at > func.now(),
                    ),
                ),
            )
        )
    )
    occupied = [
        OccupiedInterval(
            start_at=row.start_at.astimezone(UTC),
            end_at=row.end_at.astimezone(UTC),
            kind="hold" if row.kind == "hold" else "booking",
        )
        for row in occupied_rows
    ]

    slots: list[SlotResponse] = []
    step = timedelta(minutes=slot_minutes)
    current = start_utc
    while current < end_utc:
        slot_end = min(current + step, end_utc)
        overlaps = any(
            item.start_at < slot_end and item.end_at > current for item in occupied
        )
        in_hours = _covered_by_open_hours(context, current, slot_end)
        quote: PriceQuote | None = None
        if include_prices and in_hours:
            try:
                priced = quote_for_interval(
                    context, current, slot_end, settings.booking_horizon_days
                )
            except ApiError:
                priced = None
            if priced is not None:
                quote = PriceQuote(
                    amount_minor=priced.amount_minor,
                    currency=priced.currency,
                    pricing_band=priced.pricing_band,
                )
        slots.append(
            SlotResponse(
                start_at=current,
                end_at=slot_end,
                available=not overlaps and in_hours,
                price_quote=quote,
            )
        )
        current = slot_end

    return AvailabilityResponse.model_validate(
        {
            "court_id": court_id,
            "venue_id": context.venue.id,
            "timezone": context.venue.timezone,
            "from": start_utc,
            "to": end_utc,
            "slots": slots,
            "occupied_intervals": occupied,
        }
    )
