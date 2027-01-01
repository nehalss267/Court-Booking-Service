import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import ApiError
from app.models import Court, CourtOpeningHour, Reservation, Venue
from app.schemas import CourtUtilization, UtilizationResponse


def _overlap_minutes(
    intervals: list[tuple[datetime, datetime]], start: datetime, end: datetime
) -> int:
    total = timedelta(0)
    for open_start, open_end in intervals:
        left = max(open_start, start)
        right = min(open_end, end)
        if right > left:
            total += right - left
    return int(total.total_seconds() // 60)


def get_utilization(
    session: Session, venue_id: uuid.UUID, week_start: date
) -> UtilizationResponse:
    if week_start.isoweekday() != 1:
        raise ApiError(422, "INVALID_WEEK_START", "week_start must be a Monday.")
    venue = session.get(Venue, venue_id)
    if venue is None or not venue.active:
        raise ApiError(404, "VENUE_NOT_FOUND", "Venue does not exist or is inactive.")
    tz = ZoneInfo(venue.timezone)
    week_begin_local = datetime.combine(week_start, time.min, tzinfo=tz)
    week_end_local = datetime.combine(
        week_start + timedelta(days=7), time.min, tzinfo=tz
    )
    week_begin = week_begin_local.astimezone(UTC)
    week_end = week_end_local.astimezone(UTC)

    courts = list(
        session.scalars(
            select(Court).where(Court.venue_id == venue_id, Court.active.is_(True))
        )
    )
    openings = list(
        session.scalars(
            select(CourtOpeningHour).where(
                CourtOpeningHour.court_id.in_([court.id for court in courts])
            )
        )
    )
    openings_by_court: dict[uuid.UUID, list[CourtOpeningHour]] = {
        court.id: [] for court in courts
    }
    for item in openings:
        openings_by_court.setdefault(item.court_id, []).append(item)

    bookings = list(
        session.scalars(
            select(Reservation).where(
                Reservation.court_id.in_([court.id for court in courts]),
                Reservation.kind == "booking",
                Reservation.state == "confirmed",
                Reservation.start_at < week_end,
                Reservation.end_at > week_begin,
            )
        )
    )
    holds = list(
        session.scalars(
            select(Reservation).where(
                Reservation.court_id.in_([court.id for court in courts]),
                Reservation.kind == "hold",
                Reservation.state == "active",
                Reservation.expires_at > func.now(),
                Reservation.start_at < week_end,
                Reservation.end_at > week_begin,
            )
        )
    )

    per_court: list[CourtUtilization] = []
    total_open = 0
    total_booked = 0
    total_hold = 0
    for court in courts:
        open_intervals: list[tuple[datetime, datetime]] = []
        open_minutes = 0
        for day_offset in range(7):
            day = week_start + timedelta(days=day_offset)
            for item in openings_by_court.get(court.id, []):
                if item.weekday != day.isoweekday():
                    continue
                local_start = datetime.combine(day, item.opens_local, tzinfo=tz)
                local_end = datetime.combine(day, item.closes_local, tzinfo=tz)
                open_start = local_start.astimezone(UTC)
                open_end = local_end.astimezone(UTC)
                open_intervals.append((open_start, open_end))
                open_minutes += int((open_end - open_start).total_seconds() // 60)

        booked = sum(
            _overlap_minutes(
                open_intervals,
                row.start_at.astimezone(UTC),
                row.end_at.astimezone(UTC),
            )
            for row in bookings
            if row.court_id == court.id
        )
        hold_minutes = sum(
            _overlap_minutes(
                open_intervals,
                row.start_at.astimezone(UTC),
                row.end_at.astimezone(UTC),
            )
            for row in holds
            if row.court_id == court.id
        )
        percent = round(booked * 100 / open_minutes, 2) if open_minutes else 0.0
        per_court.append(
            CourtUtilization(
                court_id=court.id,
                total_open_minutes=open_minutes,
                booked_minutes=booked,
                utilization_percent=percent,
            )
        )
        total_open += open_minutes
        total_booked += booked
        total_hold += hold_minutes

    overall = round(total_booked * 100 / total_open, 2) if total_open else 0.0
    return UtilizationResponse(
        venue_id=venue_id,
        week_start=week_start,
        timezone=venue.timezone,
        utilization_basis="configured_open_minutes",
        total_open_minutes=total_open,
        booked_minutes=total_booked,
        utilization_percent=overall,
        active_hold_minutes=total_hold,
        courts=per_court,
    )
