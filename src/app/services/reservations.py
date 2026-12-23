import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import func, select, text, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.auth import Principal
from app.config import Settings
from app.errors import ApiError
from app.models import (
    AuditEvent,
    IdempotencyRecord,
    Member,
    Reservation,
)
from app.pricing import PricingContext, load_pricing_context, quote_for_interval
from app.schemas import (
    BookingResponse,
    CancelResponse,
    ConfirmResponse,
    HoldBrief,
    HoldCreate,
    HoldResponse,
    PriceQuote,
    RefundResponse,
)


def lock_member(session: Session, member_id: uuid.UUID) -> Member:
    member = session.scalar(
        select(Member).where(Member.id == member_id).with_for_update()
    )
    if member is None:
        raise ApiError(404, "MEMBER_NOT_FOUND", "Member account does not exist.")
    return member


def lock_court(session: Session, court_id: uuid.UUID) -> None:
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"court:{court_id}"},
    )


def expire_stale_holds(session: Session, court_id: uuid.UUID | None = None) -> int:
    statement = (
        update(Reservation)
        .where(
            Reservation.kind == "hold",
            Reservation.state == "active",
            Reservation.expires_at <= func.now(),
        )
        .values(state="expired", updated_at=func.now())
    )
    if court_id is not None:
        statement = statement.where(Reservation.court_id == court_id)
    result = cast(CursorResult[Any], session.execute(statement))
    return int(result.rowcount or 0)


def count_active_bookings(session: Session, member_id: uuid.UUID, at: datetime) -> int:
    count = session.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(
            Reservation.member_id == member_id,
            Reservation.kind == "booking",
            Reservation.state == "confirmed",
            Reservation.start_at > at,
        )
    )
    return int(count or 0)


def count_live_holds(session: Session, member_id: uuid.UUID, at: datetime) -> int:
    count = session.scalar(
        select(func.count())
        .select_from(Reservation)
        .where(
            Reservation.member_id == member_id,
            Reservation.kind == "hold",
            Reservation.state == "active",
            Reservation.expires_at > at,
        )
    )
    return int(count or 0)


def refund_outcome(
    cancelled_at: datetime, start_at: datetime, refund_hours: int
) -> str:
    cutoff = start_at.astimezone(UTC) - timedelta(hours=refund_hours)
    return "full" if cancelled_at.astimezone(UTC) <= cutoff else "none"


def add_audit(
    session: Session,
    actor_id: uuid.UUID,
    entity_type: str,
    entity_id: uuid.UUID,
    action: str,
    metadata: dict[str, object] | None = None,
) -> None:
    session.add(
        AuditEvent(
            actor_id=actor_id,
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            event_metadata=metadata or {},
        )
    )


def _hold_response(hold: Reservation) -> HoldResponse:
    assert hold.expires_at is not None
    return HoldResponse(
        id=hold.id,
        status=hold.state,
        court_id=hold.court_id,
        start_at=hold.start_at.astimezone(UTC),
        end_at=hold.end_at.astimezone(UTC),
        expires_at=hold.expires_at.astimezone(UTC),
        price_quote=PriceQuote(
            amount_minor=hold.quote_amount_minor,
            currency=hold.currency,
            pricing_band=hold.pricing_band,
        ),
    )


def _hold_expires_at(hold: Reservation) -> datetime:
    if hold.expires_at is None:
        raise ApiError(500, "DATABASE_ERROR", "Hold has no expiry instant.")
    return hold.expires_at.astimezone(UTC)


def _booking_response(booking: Reservation) -> BookingResponse:
    return BookingResponse(
        id=booking.id,
        status=booking.state,
        court_id=booking.court_id,
        start_at=booking.start_at.astimezone(UTC),
        end_at=booking.end_at.astimezone(UTC),
        amount_minor=booking.quote_amount_minor,
        currency=booking.currency,
        pricing_band=booking.pricing_band,
    )


def _request_hash(payload: HoldCreate) -> str:
    raw = json.dumps(payload.model_dump(mode="json"), sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


def create_hold(
    session: Session,
    principal: Principal,
    payload: HoldCreate,
    idempotency_key: str | None,
    settings: Settings,
) -> HoldResponse:
    context: PricingContext = load_pricing_context(session, payload.court_id)
    quote = quote_for_interval(
        context, payload.start_at, payload.end_at, settings.booking_horizon_days
    )
    request_hash = _request_hash(payload)
    lock_member(session, principal.member_id)

    if idempotency_key:
        existing = session.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.member_id == principal.member_id,
                IdempotencyRecord.endpoint == "POST /holds",
                IdempotencyRecord.key == idempotency_key,
            )
        )
        if existing is not None:
            if existing.request_hash != request_hash:
                raise ApiError(
                    409,
                    "IDEMPOTENCY_KEY_REUSED",
                    "Idempotency key was used with a different payload.",
                )
            return HoldResponse.model_validate(existing.response_json)

    lock_court(session, payload.court_id)
    expire_stale_holds(session, payload.court_id)
    db_now = session.scalar(select(func.now()))
    if db_now is None:
        raise ApiError(500, "DATABASE_ERROR", "Database time is unavailable.")
    if count_live_holds(session, principal.member_id, db_now) >= settings.max_holds:
        raise ApiError(
            429, "ACTIVE_HOLD_LIMIT_REACHED", "Too many live holds for this member."
        )

    hold = Reservation(
        member_id=principal.member_id,
        court_id=payload.court_id,
        kind="hold",
        state="active",
        start_at=payload.start_at.astimezone(UTC),
        end_at=payload.end_at.astimezone(UTC),
        expires_at=db_now.astimezone(UTC)
        + timedelta(seconds=settings.hold_ttl_seconds),
        quote_amount_minor=quote.amount_minor,
        currency=quote.currency,
        pricing_band=quote.pricing_band,
        idempotency_key=idempotency_key,
        request_hash=request_hash if idempotency_key else None,
    )
    session.add(hold)
    session.flush()
    session.refresh(hold)
    response = _hold_response(hold)

    if idempotency_key:
        session.add(
            IdempotencyRecord(
                member_id=principal.member_id,
                endpoint="POST /holds",
                key=idempotency_key,
                request_hash=request_hash,
                resource_id=hold.id,
                response_json=response.model_dump(mode="json"),
            )
        )
    add_audit(session, principal.member_id, "hold", hold.id, "created")
    session.commit()
    return response


def confirm_hold(
    session: Session, principal: Principal, hold_id: uuid.UUID, settings: Settings
) -> ConfirmResponse:
    lock_member(session, principal.member_id)
    hold = session.scalar(
        select(Reservation)
        .where(Reservation.id == hold_id, Reservation.kind == "hold")
        .with_for_update()
    )
    if hold is None:
        raise ApiError(404, "HOLD_NOT_FOUND", "Hold does not exist.")
    if hold.member_id != principal.member_id:
        raise ApiError(403, "NOT_HOLD_OWNER", "This hold belongs to another member.")

    if hold.state == "confirmed":
        booking = session.scalar(
            select(Reservation).where(Reservation.source_hold_id == hold.id)
        )
        if booking is None:
            raise ApiError(409, "HOLD_NOT_ACTIVE", "Hold has no linked booking.")
        return ConfirmResponse(
            booking=_booking_response(booking),
            hold=HoldBrief(
                id=hold.id,
                status="confirmed",
                expires_at=_hold_expires_at(hold),
            ),
        )

    db_now = session.scalar(select(func.now()))
    if db_now is None:
        raise ApiError(500, "DATABASE_ERROR", "Database time is unavailable.")
    if hold.state != "active" or (
        hold.expires_at is not None and hold.expires_at <= db_now
    ):
        if hold.state == "active":
            hold.state = "expired"
            session.commit()
        raise ApiError(409, "HOLD_EXPIRED", "Hold is expired or no longer active.")

    if (
        count_active_bookings(session, principal.member_id, db_now)
        >= settings.max_bookings
    ):
        raise ApiError(
            409,
            "ACTIVE_BOOKING_LIMIT_REACHED",
            "Member already has three active future bookings.",
        )

    hold.state = "confirmed"
    booking = Reservation(
        member_id=hold.member_id,
        court_id=hold.court_id,
        kind="booking",
        state="confirmed",
        start_at=hold.start_at,
        end_at=hold.end_at,
        quote_amount_minor=hold.quote_amount_minor,
        currency=hold.currency,
        pricing_band=hold.pricing_band,
        source_hold_id=hold.id,
    )
    session.add(booking)
    session.flush()
    add_audit(session, principal.member_id, "booking", booking.id, "confirmed")
    session.commit()
    return ConfirmResponse(
        booking=_booking_response(booking),
        hold=HoldBrief(
            id=hold.id,
            status="confirmed",
            expires_at=_hold_expires_at(hold),
        ),
    )


def cancel_booking(
    session: Session,
    principal: Principal,
    booking_id: uuid.UUID,
    reason: str | None,
    settings: Settings,
) -> CancelResponse:
    booking = session.scalar(
        select(Reservation)
        .where(Reservation.id == booking_id, Reservation.kind == "booking")
        .with_for_update()
    )
    if booking is None:
        raise ApiError(404, "BOOKING_NOT_FOUND", "Booking does not exist.")
    if booking.member_id != principal.member_id and principal.role != "staff":
        raise ApiError(
            403, "NOT_BOOKING_OWNER", "This booking belongs to another member."
        )

    if booking.state == "cancelled":
        cancelled_at = booking.cancelled_at or datetime.now(UTC)
        outcome = booking.refund_outcome or "none"
        amount = booking.refund_amount_minor or 0
    else:
        if booking.state != "confirmed":
            raise ApiError(
                409, "BOOKING_NOT_CANCELLABLE", "Booking is not in a cancellable state."
            )
        db_now = session.scalar(select(func.now()))
        if db_now is None:
            raise ApiError(500, "DATABASE_ERROR", "Database time is unavailable.")
        outcome = refund_outcome(db_now, booking.start_at, settings.refund_hours)
        full = outcome == "full"
        amount = booking.quote_amount_minor if full else 0
        booking.state = "cancelled"
        booking.cancelled_at = db_now
        booking.refund_outcome = outcome
        booking.refund_amount_minor = amount
        booking.cancel_reason = reason
        cancelled_at = db_now
        session.flush()
        add_audit(
            session,
            principal.member_id,
            "booking",
            booking.id,
            "cancelled",
            {"refund_outcome": outcome},
        )
        session.commit()

    return CancelResponse(
        id=booking.id,
        status="cancelled",
        cancelled_at=cancelled_at.astimezone(UTC),
        refund=RefundResponse(
            outcome=outcome,
            amount_minor=amount,
            currency=booking.currency,
            policy=f"at_least_{settings.refund_hours}_hours",
        ),
    )
