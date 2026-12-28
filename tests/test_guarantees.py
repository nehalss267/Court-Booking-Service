import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import RecurringSeries, Reservation
from tests.conftest import COURT_ID, TZ, hold_payload


def test_concurrent_overlapping_holds_produce_one_winner(
    parallel_client: TestClient,
) -> None:
    barrier = threading.Barrier(8)

    def attempt(index: int) -> int:
        barrier.wait()
        response = parallel_client.post(
            "/holds",
            json=hold_payload(),
            headers={"Idempotency-Key": f"race-{index}"},
        )
        return response.status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(attempt, range(8)))
    assert codes.count(201) == 1
    assert all(code == 409 for code in codes if code != 201)


def test_concurrent_confirm_retries_create_one_booking(
    parallel_client: TestClient, session: Session
) -> None:
    created = parallel_client.post(
        "/holds", json=hold_payload(), headers={"Idempotency-Key": "retry-race"}
    )
    hold_id = created.json()["id"]
    barrier = threading.Barrier(6)

    def confirm_once(index: int) -> tuple[int, str]:
        barrier.wait()
        response = parallel_client.post(f"/holds/{hold_id}/confirm")
        body = response.json()
        return response.status_code, body.get("booking", {}).get("id", "")

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(confirm_once, range(6)))
    assert all(code == 200 for code, _ in results)
    assert len({booking_id for _, booking_id in results}) == 1
    count = session.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(Reservation.source_hold_id == uuid.UUID(hold_id))
    )
    assert count == 1


def test_live_hold_blocks_directly_created_booking(
    parallel_client: TestClient, session: Session
) -> None:
    local_day = datetime.now(TZ).date() + timedelta(days=1)
    start = datetime.combine(local_day, time(10), tzinfo=TZ)
    end = start + timedelta(hours=1)
    hold = parallel_client.post(
        "/holds",
        json={
            "court_id": str(COURT_ID),
            "start_at": start.astimezone(UTC).isoformat(),
            "end_at": end.astimezone(UTC).isoformat(),
        },
        headers={"Idempotency-Key": "blocking-hold"},
    )
    assert hold.status_code == 201

    response = parallel_client.post(
        "/recurring-bookings",
        json={
            "court_id": str(COURT_ID),
            "weekday": local_day.isoweekday(),
            "local_start_time": "10:30:00",
            "duration_minutes": 60,
            "timezone": "Asia/Kolkata",
            "first_date": local_day.isoformat(),
            "occurrence_count": 1,
        },
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SLOT_UNAVAILABLE"
    bookings = session.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(Reservation.kind == "booking")
    )
    assert bookings == 0


def test_failed_recurring_series_leaves_no_partial_state(
    parallel_client: TestClient, session: Session
) -> None:
    first_date: date = datetime.now(TZ).date() + timedelta(days=1)
    second_date = first_date + timedelta(days=7)
    conflict_start = datetime.combine(second_date, time(11), tzinfo=TZ)
    conflict_end = conflict_start + timedelta(hours=1)
    blocking = parallel_client.post(
        "/holds",
        json={
            "court_id": str(COURT_ID),
            "start_at": conflict_start.astimezone(UTC).isoformat(),
            "end_at": conflict_end.astimezone(UTC).isoformat(),
        },
        headers={"Idempotency-Key": "series-conflict"},
    )
    assert blocking.status_code == 201

    response = parallel_client.post(
        "/recurring-bookings",
        json={
            "court_id": str(COURT_ID),
            "weekday": first_date.isoweekday(),
            "local_start_time": "11:00:00",
            "duration_minutes": 60,
            "timezone": "Asia/Kolkata",
            "first_date": first_date.isoformat(),
            "occurrence_count": 3,
        },
    )
    assert response.status_code == 409
    series_count = session.scalar(select(func.count()).select_from(RecurringSeries))
    booking_count = session.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(Reservation.kind == "booking")
    )
    assert series_count == 0
    assert booking_count == 0
