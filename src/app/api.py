import uuid
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import Principal, StaffPrincipal, get_principal, require_staff
from app.config import Settings, get_settings
from app.db import get_session
from app.errors import ApiError
from app.models import Court, RecurringSeries, Reservation, Venue
from app.schemas import (
    AvailabilityResponse,
    BookingResponse,
    CancelRequest,
    CancelResponse,
    ConfirmResponse,
    CourtResponse,
    HoldCreate,
    HoldResponse,
    RecurringCreate,
    RecurringOccurrence,
    RecurringResponse,
    UtilizationResponse,
    VenueResponse,
)
from app.services.availability import get_availability
from app.services.recurrence import (
    cancel_recurring_series,
    create_recurring_series,
)
from app.services.reservations import (
    cancel_booking,
    confirm_hold,
    create_hold,
)
from app.services.utilization import get_utilization

router = APIRouter()

FromParam = Annotated[datetime, Query(alias="from")]


@router.get("/health/live")
def health_live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
def health_ready(session: Session = Depends(get_session)) -> dict[str, str]:
    session.execute(text("SELECT 1"))
    return {"status": "ready"}


@router.get("/venues", response_model=list[VenueResponse])
def list_venues(session: Session = Depends(get_session)) -> list[VenueResponse]:
    venues = list(session.scalars(select(Venue).where(Venue.active.is_(True))))
    return [
        VenueResponse(
            id=item.id, name=item.name, timezone=item.timezone, currency=item.currency
        )
        for item in venues
    ]


@router.get("/venues/{venue_id}", response_model=VenueResponse)
def get_venue(
    venue_id: uuid.UUID, session: Session = Depends(get_session)
) -> VenueResponse:
    venue = session.get(Venue, venue_id)
    if venue is None or not venue.active:
        raise ApiError(404, "VENUE_NOT_FOUND", "Venue does not exist.")
    return VenueResponse(
        id=venue.id, name=venue.name, timezone=venue.timezone, currency=venue.currency
    )


@router.get("/courts", response_model=list[CourtResponse])
def list_courts(
    venue_id: uuid.UUID | None = None, session: Session = Depends(get_session)
) -> list[CourtResponse]:
    statement = select(Court).where(Court.active.is_(True))
    if venue_id is not None:
        statement = statement.where(Court.venue_id == venue_id)
    courts = list(session.scalars(statement))
    return [
        CourtResponse(id=item.id, venue_id=item.venue_id, name=item.name)
        for item in courts
    ]


@router.get("/courts/{court_id}", response_model=CourtResponse)
def get_court(
    court_id: uuid.UUID, session: Session = Depends(get_session)
) -> CourtResponse:
    court = session.get(Court, court_id)
    if court is None or not court.active:
        raise ApiError(404, "COURT_NOT_FOUND", "Court does not exist.")
    return CourtResponse(id=court.id, venue_id=court.venue_id, name=court.name)


@router.get("/courts/{court_id}/availability", response_model=AvailabilityResponse)
def availability(
    court_id: uuid.UUID,
    from_at: FromParam,
    to: datetime,
    slot_minutes: int = 60,
    include_prices: bool = True,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    principal: Principal = Depends(get_principal),
) -> AvailabilityResponse:
    return get_availability(
        session, court_id, from_at, to, slot_minutes, include_prices, settings
    )


@router.post("/holds", status_code=201, response_model=HoldResponse)
def create_hold_route(
    payload: HoldCreate,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    settings: Settings = Depends(get_settings),
) -> HoldResponse:
    key = request.headers.get("Idempotency-Key")
    try:
        return create_hold(session, principal, payload, key, settings)
    except IntegrityError as exc:
        session.rollback()
        raise ApiError(
            409, "SLOT_UNAVAILABLE", "The requested interval is no longer available."
        ) from exc


@router.post("/holds/{hold_id}/confirm", response_model=ConfirmResponse)
def confirm_hold_route(
    hold_id: uuid.UUID,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    settings: Settings = Depends(get_settings),
) -> ConfirmResponse:
    return confirm_hold(session, principal, hold_id, settings)


@router.post("/bookings/{booking_id}/cancel", response_model=CancelResponse)
def cancel_booking_route(
    booking_id: uuid.UUID,
    payload: CancelRequest = CancelRequest(),
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    settings: Settings = Depends(get_settings),
) -> CancelResponse:
    return cancel_booking(session, principal, booking_id, payload.reason, settings)


@router.get("/bookings", response_model=list[BookingResponse])
def list_bookings(
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> list[BookingResponse]:
    rows = list(
        session.scalars(
            select(Reservation).where(
                Reservation.member_id == principal.member_id,
                Reservation.kind == "booking",
            )
        )
    )
    return [
        BookingResponse(
            id=row.id,
            status=row.state,
            court_id=row.court_id,
            start_at=row.start_at,
            end_at=row.end_at,
            amount_minor=row.quote_amount_minor,
            currency=row.currency,
            pricing_band=row.pricing_band,
        )
        for row in rows
    ]


@router.get("/bookings/{booking_id}", response_model=BookingResponse)
def get_booking(
    booking_id: uuid.UUID,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> BookingResponse:
    row = session.scalar(
        select(Reservation).where(
            Reservation.id == booking_id, Reservation.kind == "booking"
        )
    )
    if row is None:
        raise ApiError(404, "BOOKING_NOT_FOUND", "Booking does not exist.")
    if row.member_id != principal.member_id and principal.role != "staff":
        raise ApiError(403, "NOT_BOOKING_OWNER", "Booking belongs to another member.")
    return BookingResponse(
        id=row.id,
        status=row.state,
        court_id=row.court_id,
        start_at=row.start_at,
        end_at=row.end_at,
        amount_minor=row.quote_amount_minor,
        currency=row.currency,
        pricing_band=row.pricing_band,
    )


@router.post("/recurring-bookings", status_code=201, response_model=RecurringResponse)
def create_series_route(
    payload: RecurringCreate,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    settings: Settings = Depends(get_settings),
) -> RecurringResponse:
    try:
        return create_recurring_series(session, principal, payload, settings)
    except IntegrityError as exc:
        session.rollback()
        raise ApiError(
            409, "SLOT_UNAVAILABLE", "A requested occurrence is no longer available."
        ) from exc


@router.get("/recurring-bookings/{series_id}", response_model=RecurringResponse)
def get_series(
    series_id: uuid.UUID,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> RecurringResponse:
    series = session.get(RecurringSeries, series_id)
    if series is None:
        raise ApiError(404, "SERIES_NOT_FOUND", "Series does not exist.")
    if series.member_id != principal.member_id:
        raise ApiError(403, "NOT_SERIES_OWNER", "Series belongs to another member.")
    rows = list(
        session.scalars(
            select(Reservation)
            .where(Reservation.series_id == series_id)
            .order_by(Reservation.start_at)
        )
    )
    return RecurringResponse(
        series_id=series.id,
        status=series.status,
        created_occurrences=len(rows),
        occurrences=[
            RecurringOccurrence(
                booking_id=row.id,
                start_at=row.start_at,
                end_at=row.end_at,
                status=row.state,
            )
            for row in rows
        ],
    )


@router.post(
    "/recurring-bookings/{series_id}/cancel", response_model=list[CancelResponse]
)
def cancel_series_route(
    series_id: uuid.UUID,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    settings: Settings = Depends(get_settings),
) -> list[CancelResponse]:
    return cancel_recurring_series(session, principal, series_id, settings)


@router.get("/staff/venues/{venue_id}/utilization", response_model=UtilizationResponse)
def utilization(
    venue_id: uuid.UUID,
    week_start: date,
    session: Session = Depends(get_session),
    staff: StaffPrincipal = Depends(require_staff),
) -> UtilizationResponse:
    return get_utilization(session, venue_id, week_start)
