import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from datetime import time as time_type
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.auth import encode_token
from app.config import get_settings
from app.db import get_session
from app.main import app

VENUE_ID = uuid.UUID("a9c6d64e-cd11-4c2a-9f6d-0f2d4d9f0c88")
COURT_ID = uuid.UUID("9cbb3c2a-95d8-4c7d-8e5d-8e7f5b8f2e01")
TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> None:
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture()
def session() -> Iterator[Session]:
    engine = create_engine(get_settings().database_url)
    with Session(engine) as db:
        db.execute(
            text(
                "TRUNCATE TABLE audit_events, idempotency_records, reservations, "
                "recurring_series, members RESTART IDENTITY CASCADE"
            )
        )
        db.commit()
        yield db


@pytest.fixture()
def client(session: Session) -> Iterator[TestClient]:
    def override() -> Iterator[Session]:
        yield session

    app.dependency_overrides[get_session] = override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture()
def parallel_client(session: Session) -> TestClient:
    app.dependency_overrides.clear()
    return TestClient(app, raise_server_exceptions=False)


def auth_headers(subject: str = "member-1", role: str = "member") -> dict[str, str]:
    token = encode_token(
        {"sub": subject, "role": role, "exp": time.time() + 3600},
        get_settings().jwt_secret,
    )
    return {"Authorization": f"Bearer {token}"}


def slot(
    day_offset: int = 1,
    hour: int = 10,
    duration_minutes: int = 60,
    tz: ZoneInfo = TZ,
) -> tuple[str, str]:
    day = datetime.now(tz).date() + timedelta(days=day_offset)
    start = datetime.combine(day, time_type(hour), tzinfo=tz)
    end = start + timedelta(minutes=duration_minutes)
    return (
        start.astimezone(UTC).isoformat(),
        end.astimezone(UTC).isoformat(),
    )


def hold_payload(
    day_offset: int = 1,
    hour: int = 10,
    duration_minutes: int = 60,
    court_id: uuid.UUID = COURT_ID,
) -> dict[str, object]:
    start, end = slot(day_offset, hour, duration_minutes)
    return {"court_id": str(court_id), "start_at": start, "end_at": end}
