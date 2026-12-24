from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.conftest import COURT_ID, VENUE_ID, hold_payload, slot


def test_peak_price_is_selected_from_venue_local_time(client: TestClient) -> None:
    response = client.post(
        "/holds", json=hold_payload(hour=19), headers={"Idempotency-Key": "peak"}
    )
    assert response.status_code == 201
    quote = response.json()["price_quote"]
    assert quote["pricing_band"] == "peak"
    assert quote["amount_minor"] == 80000


def test_cross_band_booking_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/holds",
        json=hold_payload(hour=17, duration_minutes=90),
        headers={"Idempotency-Key": "cross"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CROSSES_PRICING_BAND"


def test_outside_operating_hours_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/holds", json=hold_payload(hour=5), headers={"Idempotency-Key": "early"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "OUTSIDE_OPERATING_HOURS"


def test_non_hour_duration_is_billed_proportionally(client: TestClient) -> None:
    response = client.post(
        "/holds",
        json=hold_payload(duration_minutes=90),
        headers={"Idempotency-Key": "ninety"},
    )
    assert response.status_code == 201
    assert response.json()["price_quote"]["amount_minor"] == 75000


def test_availability_reports_live_holds_and_excludes_cancelled(
    client: TestClient,
) -> None:
    hold = client.post(
        "/holds", json=hold_payload(), headers={"Idempotency-Key": "avail"}
    )
    assert hold.status_code == 201
    booking = client.post(f"/holds/{hold.json()['id']}/confirm")
    assert booking.status_code == 200

    start, end = slot(day_offset=1, hour=0, duration_minutes=1440)
    response = client.get(
        f"/courts/{COURT_ID}/availability",
        params={"from": start, "to": end, "slot_minutes": 60},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["availability_is_advisory"] is True
    assert body["venue_id"] == str(VENUE_ID)
    assert body["timezone"] == "Asia/Kolkata"
    assert any(interval["kind"] == "booking" for interval in body["occupied_intervals"])

    assert (
        client.post(f"/bookings/{booking.json()['booking']['id']}/cancel").status_code
        == 200
    )
    after = client.get(
        f"/courts/{COURT_ID}/availability",
        params={"from": start, "to": end, "slot_minutes": 60},
    )
    assert after.json()["occupied_intervals"] == []


def test_availability_rejects_invalid_window(client: TestClient) -> None:
    response = client.get(
        f"/courts/{COURT_ID}/availability",
        params={"from": "2027-01-02T00:00:00Z", "to": "2027-01-01T00:00:00Z"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_INTERVAL"


def test_expired_hold_excluded_from_availability(
    client: TestClient, session: Session
) -> None:
    hold = client.post(
        "/holds", json=hold_payload(), headers={"Idempotency-Key": "exp"}
    )
    session.execute(
        text(
            "UPDATE reservations SET expires_at = now() - interval '1 minute' "
            "WHERE id = CAST(:id AS uuid)"
        ),
        {"id": hold.json()["id"]},
    )
    session.commit()
    start, end = slot(day_offset=1, hour=0, duration_minutes=1440)
    response = client.get(
        f"/courts/{COURT_ID}/availability",
        params={"from": start, "to": end},
    )
    assert response.json()["occupied_intervals"] == []
