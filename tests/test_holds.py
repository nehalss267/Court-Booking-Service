from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.conftest import COURT_ID, auth_headers, hold_payload


def test_hold_returns_snapshot_and_expiry(client: TestClient) -> None:
    response = client.post(
        "/holds", json=hold_payload(), headers={"Idempotency-Key": "hold-1"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "active"
    assert body["price_quote"] == {
        "amount_minor": 50000,
        "currency": "INR",
        "pricing_band": "off_peak",
    }
    expires = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
    now = datetime.now(UTC)
    assert timedelta(seconds=290) <= expires - now <= timedelta(seconds=310)


def test_adjacent_holds_are_allowed(client: TestClient) -> None:
    first = client.post(
        "/holds", json=hold_payload(hour=10), headers={"Idempotency-Key": "a"}
    )
    second = client.post(
        "/holds", json=hold_payload(hour=11), headers={"Idempotency-Key": "b"}
    )
    assert first.status_code == 201
    assert second.status_code == 201


def test_overlapping_hold_is_rejected(client: TestClient) -> None:
    assert (
        client.post(
            "/holds", json=hold_payload(hour=10), headers={"Idempotency-Key": "a"}
        ).status_code
        == 201
    )
    conflict = client.post(
        "/holds",
        json=hold_payload(hour=10, duration_minutes=30),
        headers={"Idempotency-Key": "b"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "SLOT_UNAVAILABLE"


def test_idempotent_hold_creation(client: TestClient) -> None:
    first = client.post(
        "/holds", json=hold_payload(), headers={"Idempotency-Key": "same"}
    )
    second = client.post(
        "/holds", json=hold_payload(), headers={"Idempotency-Key": "same"}
    )
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]

    reused = client.post(
        "/holds", json=hold_payload(hour=12), headers={"Idempotency-Key": "same"}
    )
    assert reused.status_code == 409
    assert reused.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_expired_hold_does_not_block(client: TestClient, session: Session) -> None:
    created = client.post(
        "/holds", json=hold_payload(), headers={"Idempotency-Key": "a"}
    )
    hold_id = created.json()["id"]
    session.execute(
        text(
            "UPDATE reservations SET expires_at = now() - interval '1 minute' "
            "WHERE id = CAST(:id AS uuid)"
        ),
        {"id": hold_id},
    )
    session.commit()
    second = client.post(
        "/holds", json=hold_payload(), headers={"Idempotency-Key": "b"}
    )
    assert second.status_code == 201


def test_live_hold_cap(client: TestClient) -> None:
    for hour, key in ((10, "a"), (11, "b"), (12, "c")):
        response = client.post(
            "/holds", json=hold_payload(hour=hour), headers={"Idempotency-Key": key}
        )
        assert response.status_code == 201
    fourth = client.post(
        "/holds", json=hold_payload(hour=13), headers={"Idempotency-Key": "d"}
    )
    assert fourth.status_code == 429
    assert fourth.json()["error"]["code"] == "ACTIVE_HOLD_LIMIT_REACHED"


def test_member_is_taken_from_token_not_body(client: TestClient) -> None:
    payload = hold_payload()
    payload["member_id"] = str(COURT_ID)
    response = client.post(
        "/holds",
        json=payload,
        headers={"Idempotency-Key": "x", **auth_headers("member-2")},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
