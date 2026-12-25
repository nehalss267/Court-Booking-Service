import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.auth import Principal
from app.config import get_settings
from app.models import Member, Reservation
from app.services import reservations
from app.services.reservations import confirm_hold, refund_outcome
from tests.conftest import auth_headers, hold_payload

HOOK = {"Idempotency-Key": "confirm-hold"}


def _confirmed_booking(client: TestClient, hour: int = 10, day_offset: int = 2) -> str:
    hold = client.post(
        "/holds",
        json=hold_payload(hour=hour, day_offset=day_offset),
        headers={"Idempotency-Key": f"h-{day_offset}-{hour}"},
    )
    assert hold.status_code == 201
    response = client.post(f"/holds/{hold.json()['id']}/confirm")
    assert response.status_code == 200
    return response.json()["booking"]["id"]


def test_confirm_retry_returns_same_booking(
    client: TestClient, session: Session
) -> None:
    hold = client.post("/holds", json=hold_payload(), headers=HOOK)
    hold_id = hold.json()["id"]
    first = client.post(f"/holds/{hold_id}/confirm")
    second = client.post(f"/holds/{hold_id}/confirm")
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()

    count = session.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(Reservation.source_hold_id == uuid.UUID(hold_id))
    )
    assert count == 1


def test_expired_hold_cannot_be_confirmed(client: TestClient, session: Session) -> None:
    hold = client.post("/holds", json=hold_payload(), headers=HOOK)
    hold_id = hold.json()["id"]
    session.execute(
        text(
            "UPDATE reservations SET expires_at = now() - interval '1 minute' "
            "WHERE id = CAST(:id AS uuid)"
        ),
        {"id": hold_id},
    )
    session.commit()
    response = client.post(f"/holds/{hold_id}/confirm")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "HOLD_EXPIRED"


def test_member_cannot_confirm_another_members_hold(client: TestClient) -> None:
    hold = client.post("/holds", json=hold_payload(), headers=HOOK)
    response = client.post(
        f"/holds/{hold.json()['id']}/confirm", headers=auth_headers("member-2")
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "NOT_HOLD_OWNER"


def test_three_active_booking_cap(client: TestClient) -> None:
    for hour in (10, 11, 12):
        hold = client.post(
            "/holds",
            json=hold_payload(hour=hour),
            headers={"Idempotency-Key": f"h{hour}"},
        )
        assert hold.status_code == 201
        assert client.post(f"/holds/{hold.json()['id']}/confirm").status_code == 200
    hold = client.post("/holds", json=hold_payload(hour=13), headers=HOOK)
    response = client.post(f"/holds/{hold.json()['id']}/confirm")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ACTIVE_BOOKING_LIMIT_REACHED"


def test_failed_confirm_commits_no_partial_state(
    client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold = client.post("/holds", json=hold_payload(), headers=HOOK)
    hold_id = uuid.UUID(hold.json()["id"])
    member = session.scalar(
        select(Member).where(Member.external_subject == "dev-member")
    )
    assert member is not None

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("injected failure")

    monkeypatch.setattr(reservations, "add_audit", boom)
    with pytest.raises(RuntimeError, match="injected failure"):
        confirm_hold(
            session,
            Principal(member.id, "member", "dev-member"),
            hold_id,
            get_settings(),
        )
    session.rollback()

    bookings = session.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(Reservation.source_hold_id == hold_id)
    )
    assert bookings == 0
    state = session.scalar(select(Reservation.state).where(Reservation.id == hold_id))
    assert state == "active"


def test_full_refund_at_and_inside_boundary() -> None:
    now = datetime.now(UTC)
    assert refund_outcome(now, now + timedelta(hours=24), 24) == "full"
    assert (
        refund_outcome(now, now + timedelta(hours=24) - timedelta(seconds=1), 24)
        == "none"
    )
    assert refund_outcome(now, now + timedelta(hours=25), 24) == "full"


def test_cancel_records_refund_and_is_idempotent(client: TestClient) -> None:
    booking_id = _confirmed_booking(client)
    response = client.post(
        f"/bookings/{booking_id}/cancel", json={"reason": "Schedule changed"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "cancelled"
    assert body["refund"]["outcome"] == "full"
    assert body["refund"]["amount_minor"] == 50000
    again = client.post(f"/bookings/{booking_id}/cancel", json={})
    assert again.json() == body


def test_cancelled_booking_frees_slot(client: TestClient) -> None:
    booking_id = _confirmed_booking(client)
    assert client.post(f"/bookings/{booking_id}/cancel").status_code == 200
    new_hold = client.post("/holds", json=hold_payload(), headers=HOOK)
    assert new_hold.status_code == 201
