import uuid
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import Principal
from app.config import Settings
from app.errors import ApiError
from app.models import RecurringSeries, Reservation
from app.pricing import (
    Quote,
    load_pricing_context,
    quote_for_interval,
    venue_timezone,
)
from app.schemas import (
    CancelResponse,
    RecurringCreate,
    RecurringOccurrence,
    RecurringResponse,
    RefundResponse,
)
from app.services.reservations import (
    add_audit,
    count_active_bookings,
    expire_stale_holds,
    lock_court,
    lock_member,
    refund_outcome,
)


def _dates_for_series(payload: RecurringCreate, max_occurrences: int) -> list[date]:
    if (payload.occurrence_count is None) == (payload.until_date is None):
        raise ApiError(
            422,
            "INVALID_RECURRENCE",
            "Exactly one of occurrence_count or until_date is required.",
        )
    if (
        payload.occurrence_count is not None
        and payload.occurrence_count > max_occurrences
    ):
        raise ApiError(
            422, "TOO_MANY_OCCURRENCES", "Recurring series exceeds the allowed size."
        )
    offset = (payload.weekday - payload.first_date.isoweekday()) % 7
    current = payload.first_date + timedelta(days=offset)
    dates: list[date] = []
    while True:
        if payload.until_date is not None and current > payload.until_date:
            break
        if (
            payload.occurrence_count is not None
            and len(dates) >= payload.occurrence_count
        ):
            break
        if len(dates) >= max_occurrences:
            raise ApiError(
                422,
                "TOO_MANY_OCCURRENCES",
                "Recurring series exceeds the allowed size.",
            )
        dates.append(current)
        current += timedelta(days=7)
    if not dates:
        raise ApiError(
            422, "INVALID_RECURRENCE", "No occurrences in the requested range."
        )
    return dates


def create_recurring_series(
    session: Session,
    principal: Principal,
    payload: RecurringCreate,
    settings: Settings,
) -> RecurringResponse:
    context = load_pricing_context(session, payload.court_id)
    if payload.timezone != context.venue.timezone:
        raise ApiError(
            422, "INVALID_TIMEZONE", "Timezone must match the court's venue."
        )
    tz = venue_timezone(payload.timezone)
    local_time = time.fromisoformat(payload.local_start_time)
    dates = _dates_for_series(payload, settings.max_occurrences)

    occurrences: list[tuple[date, datetime, datetime, Quote]] = []
    for day in dates:
        naive = datetime.combine(day, local_time)
        aware = naive.replace(tzinfo=tz, fold=0)
        roundtrip = aware.astimezone(UTC).astimezone(tz)
        if roundtrip.replace(tzinfo=None) != naive:
            raise ApiError(
                422, "NONEXISTENT_LOCAL_TIME", "Local time does not exist due to DST."
            )
        start_utc = aware.astimezone(UTC)
        end_utc = start_utc + timedelta(minutes=payload.duration_minutes)
        quote = quote_for_interval(
            context, start_utc, end_utc, settings.booking_horizon_days
        )
        occurrences.append((day, start_utc, end_utc, quote))

    lock_member(session, principal.member_id)
    lock_court(session, payload.court_id)
    expire_stale_holds(session, payload.court_id)
    db_now = session.scalar(select(func.now()))
    if db_now is None:
        raise ApiError(500, "DATABASE_ERROR", "Database time is unavailable.")
    if (
        count_active_bookings(session, principal.member_id, db_now) + len(occurrences)
        > settings.max_bookings
    ):
        raise ApiError(
            409,
            "ACTIVE_BOOKING_LIMIT_REACHED",
            "Series would exceed the active booking cap.",
        )

    series = RecurringSeries(
        member_id=principal.member_id,
        court_id=payload.court_id,
        weekday=payload.weekday,
        local_start_time=local_time,
        duration_minutes=payload.duration_minutes,
        timezone=payload.timezone,
        start_date=dates[0],
        end_date=dates[-1],
        occurrence_count=len(dates),
        status="active",
    )
    session.add(series)
    session.flush()

    created: list[RecurringOccurrence] = []
    for day, start_utc, end_utc, quote in occurrences:
        booking = Reservation(
            member_id=principal.member_id,
            court_id=payload.court_id,
            kind="booking",
            state="confirmed",
            start_at=start_utc,
            end_at=end_utc,
            quote_amount_minor=quote.amount_minor,
            currency=quote.currency,
            pricing_band=quote.pricing_band,
            series_id=series.id,
        )
        session.add(booking)
        session.flush()
        add_audit(
            session,
            principal.member_id,
            "booking",
            booking.id,
            "recurring_created",
            {"series_id": str(series.id), "local_date": day.isoformat()},
        )
        created.append(
            RecurringOccurrence(
                booking_id=booking.id,
                start_at=start_utc,
                end_at=end_utc,
                status="confirmed",
            )
        )

    add_audit(session, principal.member_id, "recurring_series", series.id, "created")
    session.commit()
    return RecurringResponse(
        series_id=series.id,
        status="active",
        created_occurrences=len(created),
        occurrences=created,
    )


def cancel_recurring_series(
    session: Session,
    principal: Principal,
    series_id: uuid.UUID,
    settings: Settings,
) -> list[CancelResponse]:
    series = session.scalar(
        select(RecurringSeries).where(RecurringSeries.id == series_id).with_for_update()
    )
    if series is None:
        raise ApiError(404, "SERIES_NOT_FOUND", "Recurring series does not exist.")
    if series.member_id != principal.member_id:
        raise ApiError(403, "NOT_SERIES_OWNER", "Series belongs to another member.")

    db_now = session.scalar(select(func.now()))
    if db_now is None:
        raise ApiError(500, "DATABASE_ERROR", "Database time is unavailable.")
    now_utc = db_now.astimezone(UTC)
    bookings = list(
        session.scalars(
            select(Reservation)
            .where(
                Reservation.series_id == series_id,
                Reservation.kind == "booking",
                Reservation.state == "confirmed",
                Reservation.start_at > now_utc,
            )
            .with_for_update()
        )
    )
    results: list[CancelResponse] = []
    for booking in bookings:
        outcome = refund_outcome(now_utc, booking.start_at, settings.refund_hours)
        full = outcome == "full"
        amount = booking.quote_amount_minor if full else 0
        booking.state = "cancelled"
        booking.cancelled_at = db_now
        booking.refund_outcome = outcome
        booking.refund_amount_minor = amount
        add_audit(
            session,
            principal.member_id,
            "booking",
            booking.id,
            "cancelled",
            {"series_id": str(series_id), "refund_outcome": outcome},
        )
        results.append(
            CancelResponse(
                id=booking.id,
                status="cancelled",
                cancelled_at=now_utc,
                refund=RefundResponse(
                    outcome=outcome,
                    amount_minor=amount,
                    currency=booking.currency,
                    policy=f"at_least_{settings.refund_hours}_hours",
                ),
            )
        )
    series.status = "cancelled"
    session.commit()
    return results
