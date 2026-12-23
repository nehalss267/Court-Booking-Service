import base64
import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass
from typing import cast

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_session
from app.errors import ApiError
from app.models import Member


@dataclass(frozen=True)
class Principal:
    member_id: uuid.UUID
    role: str
    subject: str


@dataclass(frozen=True)
class StaffPrincipal:
    member_id: uuid.UUID
    role: str
    subject: str


def _encode_part(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_part(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def encode_token(payload: dict[str, object], secret: str) -> str:
    header = _encode_part(
        json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode()
    )
    body = _encode_part(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{header}.{body}".encode("ascii")
    signature = _encode_part(
        hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    )
    return f"{header}.{body}.{signature}"


def decode_token(token: str, secret: str) -> dict[str, object] | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    expected = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, _decode_part(parts[2])):
        return None
    try:
        payload = json.loads(_decode_part(parts[1]))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    claims = cast(dict[str, object], payload)
    expiry = claims.get("exp")
    if isinstance(expiry, (int, float)) and expiry <= time.time():
        return None
    return claims


def _token_from_request(request: Request) -> str | None:
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    return header[7:].strip()


def get_principal(
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Principal:
    token = _token_from_request(request)
    claims = decode_token(token, settings.jwt_secret) if token else None
    if claims is None:
        if settings.auth_required:
            raise ApiError(401, "UNAUTHENTICATED", "A valid bearer token is required.")
        subject = "dev-member"
        role = "member"
    else:
        subject = str(claims.get("sub") or "dev-member")
        role = str(claims.get("role") or "member")

    member = session.scalar(select(Member).where(Member.external_subject == subject))
    if member is None:
        session.execute(
            insert(Member)
            .values(id=uuid.uuid4(), external_subject=subject, role=role)
            .on_conflict_do_nothing(index_elements=["external_subject"])
        )
        session.commit()
        member = session.scalar(
            select(Member).where(Member.external_subject == subject)
        )
        if member is None:
            raise ApiError(500, "INTERNAL_ERROR", "Unable to resolve the current user.")
    return Principal(member_id=member.id, role=role, subject=subject)


def require_staff(principal: Principal = Depends(get_principal)) -> StaffPrincipal:
    if principal.role != "staff":
        raise ApiError(403, "FORBIDDEN", "Staff role required.")
    return StaffPrincipal(
        member_id=principal.member_id, role=principal.role, subject=principal.subject
    )
