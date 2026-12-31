import uuid
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import Reservation
from tests.conftest import COURT_ID, TZ, VENUE_ID, auth_headers, hold_payload

NY_VENUE_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
NY_COURT_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
SERIES = {
    "court_id": str(COURT_ID),
    "weekday": 2,
    "local_start_time": "18:00:00",
    "duration_minutes": 60,
    "timezone": "Asia/Kolkata",
    "first_date": "2027-01-05",
    "occurrence_count": 3,
}


def test_weekly_series_creates_all_occurrences(
    client: TestClient, session: Session
) -> None:
    response = client.post("/recurring-bookings", json=SERIES)
    assert response.status_code == 201
    body = response.json()
    assert body["created_occurrences"] == 3
    assert len(body["occurrences"]) == 3
    assert all(item["status"] == "confirmed" for item in body["occurrences"])
    assert all(item["start_at"].endswith("12:30:00Z") for item in body["occurrences"])

    count = session.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(Reservation.series_id == uuid.UUID(body["series_id"]))
    )
    assert count == 3
    stored = session.scalar(
        select(Reservation.quote_amount_minor)
        .where(Reservation.series_id == uuid.UUID(body["series_id"]))
        .order_by(Reservation.start_at)
        .limit(1)
    )
    assert stored == 80000


def test_series_is_rejected_when_it_exceeds_booking_cap(client: TestClient) -> None:
    assert client.post("/recurring-bookings", json=SERIES).status_code == 201
    second = client.post(
        "/recurring-bookings",
        json={
            **SERIES,
            "local_start_time": "19:00:00",
            "first_date": "2027-01-12",
            "occurrence_count": 1,
        },
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "ACTIVE_BOOKING_LIMIT_REACHED"


def test_series_cancel_releases_future_occurrences(client: TestClient) -> None:
    created = client.post("/recurring-bookings", json=SERIES)
    series_id = created.json()["series_id"]
    cancelled = client.post(f"/recurring-bookings/{series_id}/cancel")
    assert cancelled.status_code == 200
    assert len(cancelled.json()) == 3
    assert all(item["refund"]["outcome"] == "full" for item in cancelled.json())
    again = client.post(f"/recurring-bookings/{series_id}/cancel")
    assert again.json() == []


def test_nonexistent_local_time_is_rejected(
    client: TestClient, session: Session
) -> None:
    session.execute(
        text(
            "INSERT INTO venues (id, name, timezone, currency) "
            "VALUES (:id, 'New York Venue', 'America/New_York', 'USD') "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {"id": NY_VENUE_ID},
    )
    session.execute(
        text(
            "INSERT INTO courts (id, venue_id, name) "
            "VALUES (:id, :venue, 'NY Court') ON CONFLICT (id) DO NOTHING"
        ),
        {"id": NY_COURT_ID, "venue": NY_VENUE_ID},
    )
    session.execute(
        text("DELETE FROM court_opening_hours WHERE court_id = :id"),
        {"id": NY_COURT_ID},
    )
    session.execute(
        text("DELETE FROM pricing_windows WHERE venue_id = :id"),
        {"id": NY_VENUE_ID},
    )
    for weekday in range(1, 8):
        session.execute(
            text(
                "INSERT INTO court_opening_hours "
                "(id, court_id, weekday, opens_local, closes_local) "
                "VALUES (gen_random_uuid(), :court, :weekday, '00:00', '23:59')"
            ),
            {"court": NY_COURT_ID, "weekday": weekday},
        )
        session.execute(
            text(
                "INSERT INTO pricing_windows "
                "(id, venue_id, weekday, start_local, end_local, band, "
                "amount_minor_per_hour) "
                "VALUES (gen_random_uuid(), :venue, :weekday, "
                "'00:00', '23:59', 'off_peak', 1000)"
            ),
            {"venue": NY_VENUE_ID, "weekday": weekday},
        )
    session.commit()

    response = client.post(
        "/recurring-bookings",
        json={
            "court_id": str(NY_COURT_ID),
            "weekday": 7,
            "local_start_time": "02:30:00",
            "duration_minutes": 60,
            "timezone": "America/New_York",
            "first_date": "2027-03-14",
            "occurrence_count": 1,
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "NONEXISTENT_LOCAL_TIME"


def test_utilization_requires_staff_and_excludes_cancelled(
    client: TestClient,
) -> None:
    hold = client.post(
        "/holds", json=hold_payload(hour=10), headers={"Idempotency-Key": "u1"}
    )
    client.post(f"/holds/{hold.json()['id']}/confirm")
    live_hold = client.post(
        "/holds", json=hold_payload(hour=11), headers={"Idempotency-Key": "u2"}
    )
    assert live_hold.status_code == 201
    cancelled = client.post(
        "/holds", json=hold_payload(hour=12), headers={"Idempotency-Key": "u3"}
    )
    cancelled_id = client.post(f"/holds/{cancelled.json()['id']}/confirm").json()[
        "booking"
    ]["id"]
    client.post(f"/bookings/{cancelled_id}/cancel")

    local_day = datetime.now(TZ).date() + timedelta(days=1)
    week_start = local_day - timedelta(days=local_day.weekday())
    path = f"/staff/venues/{VENUE_ID}/utilization"

    assert (
        client.get(path, params={"week_start": week_start.isoformat()}).status_code
        == 403
    )
    response = client.get(
        path,
        params={"week_start": week_start.isoformat()},
        headers=auth_headers("staff-1", "staff"),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total_open_minutes"] == 6720
    assert body["booked_minutes"] == 60
    assert body["active_hold_minutes"] == 60
    assert body["utilization_basis"] == "configured_open_minutes"
