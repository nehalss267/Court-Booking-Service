import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import Court, CourtOpeningHour, PricingWindow, Venue


@dataclass(frozen=True)
class Quote:
    amount_minor: int
    currency: str
    pricing_band: str


@dataclass(frozen=True)
class PricingContext:
    venue: Venue
    openings: list[CourtOpeningHour]
    windows: list[PricingWindow]


def venue_timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ApiError(422, "INVALID_TIMEZONE", "Unknown venue time zone.") from exc


def load_pricing_context(session: Session, court_id: uuid.UUID) -> PricingContext:
    court = session.get(Court, court_id)
    if court is None or not court.active:
        raise ApiError(404, "COURT_NOT_FOUND", "Court does not exist or is inactive.")
    venue = session.get(Venue, court.venue_id)
    if venue is None or not venue.active:
        raise ApiError(404, "VENUE_NOT_FOUND", "Venue does not exist or is inactive.")
    openings = list(
        session.scalars(
            select(CourtOpeningHour).where(CourtOpeningHour.court_id == court.id)
        )
    )
    windows = list(
        session.scalars(select(PricingWindow).where(PricingWindow.venue_id == venue.id))
    )
    return PricingContext(venue=venue, openings=openings, windows=windows)


def quote_for_interval(
    context: PricingContext,
    start_at: datetime,
    end_at: datetime,
    horizon_days: int,
) -> Quote:
    start_utc = start_at.astimezone(UTC)
    end_utc = end_at.astimezone(UTC)
    if start_utc >= end_utc:
        raise ApiError(422, "INVALID_INTERVAL", "start_at must be before end_at.")
    if start_utc > datetime.now(UTC) + timedelta(days=horizon_days):
        raise ApiError(
            422, "OUTSIDE_BOOKING_HORIZON", "Interval is too far in the future."
        )

    tz = venue_timezone(context.venue.timezone)
    local_start = start_utc.astimezone(tz)
    local_end = end_utc.astimezone(tz)
    if local_start.date() != local_end.date():
        raise ApiError(
            422,
            "CROSSES_PRICING_BAND",
            "A booking must stay within one local calendar day and band.",
        )

    weekday = local_start.isoweekday()
    local_start_time = local_start.time()
    local_end_time = local_end.time()
    opening = next(
        (
            item
            for item in context.openings
            if item.weekday == weekday
            and item.opens_local <= local_start_time
            and item.closes_local >= local_end_time
        ),
        None,
    )
    if opening is None:
        raise ApiError(
            422, "OUTSIDE_OPERATING_HOURS", "Interval is outside court opening hours."
        )
    window = next(
        (
            item
            for item in context.windows
            if item.weekday == weekday
            and item.start_local <= local_start_time
            and item.end_local >= local_end_time
        ),
        None,
    )
    if window is None:
        raise ApiError(
            422, "CROSSES_PRICING_BAND", "Interval is not inside one pricing band."
        )

    duration_minutes = int((end_utc - start_utc).total_seconds() // 60)
    if duration_minutes <= 0:
        raise ApiError(422, "INVALID_INTERVAL", "Interval is shorter than one minute.")
    amount = window.amount_minor_per_hour * duration_minutes // 60
    return Quote(
        amount_minor=amount, currency=context.venue.currency, pricing_band=window.band
    )
