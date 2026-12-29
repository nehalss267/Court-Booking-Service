from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import Reservation
from app.worker import sweep_once
from tests.conftest import hold_payload


def test_expiry_worker_is_idempotent(client: TestClient, session: Session) -> None:
    created = client.post(
        "/holds", json=hold_payload(), headers={"Idempotency-Key": "w"}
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

    assert sweep_once() >= 1
    assert sweep_once() == 0
    state = session.scalar(select(Reservation.state).where(Reservation.id == hold_id))
    assert state == "expired"

    recreated = client.post(
        "/holds", json=hold_payload(), headers={"Idempotency-Key": "w2"}
    )
    assert recreated.status_code == 201
    total = session.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(Reservation.court_id == created.json()["court_id"])
    )
    assert total == 2
