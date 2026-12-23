import uuid
from datetime import time

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

VENUE_ID = "a9c6d64e-cd11-4c2a-9f6d-0f2d4d9f0c88"
COURT_ID = "9cbb3c2a-95d8-4c7d-8e5d-8e7f5b8f2e01"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    op.create_table(
        "members",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("external_subject", sa.Text(), nullable=False, unique=True),
        sa.Column("role", sa.Text(), nullable=False, server_default="member"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
    )
    op.create_table(
        "venues",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("timezone", sa.Text(), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
    )
    op.create_table(
        "courts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "venue_id", sa.Uuid(), sa.ForeignKey("venues.id"), nullable=False
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
    )
    op.create_index("ix_courts_venue_id", "courts", ["venue_id"])
    op.create_table(
        "court_opening_hours",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "court_id", sa.Uuid(), sa.ForeignKey("courts.id"), nullable=False
        ),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("opens_local", sa.Time(), nullable=False),
        sa.Column("closes_local", sa.Time(), nullable=False),
        sa.UniqueConstraint(
            "court_id", "weekday", "opens_local", "closes_local",
            name="uq_court_opening_hour",
        ),
    )
    op.create_index(
        "ix_court_opening_hours_court_id", "court_opening_hours", ["court_id"]
    )
    op.create_table(
        "pricing_windows",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "venue_id", sa.Uuid(), sa.ForeignKey("venues.id"), nullable=False
        ),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("start_local", sa.Time(), nullable=False),
        sa.Column("end_local", sa.Time(), nullable=False),
        sa.Column("band", sa.String(32), nullable=False),
        sa.Column("amount_minor_per_hour", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "start_local < end_local", name="pricing_window_order"
        ),
    )
    op.create_index("ix_pricing_windows_venue_id", "pricing_windows", ["venue_id"])
    op.create_table(
        "recurring_series",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "member_id", sa.Uuid(), sa.ForeignKey("members.id"), nullable=False
        ),
        sa.Column(
            "court_id", sa.Uuid(), sa.ForeignKey("courts.id"), nullable=False
        ),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("local_start_time", sa.Time(), nullable=False),
        sa.Column("duration_minutes", sa.Integer(), nullable=False),
        sa.Column("timezone", sa.Text(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("occurrence_count", sa.Integer(), nullable=True),
        sa.Column(
            "status", sa.String(16), nullable=False, server_default="active"
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
    )
    op.create_index("ix_recurring_series_member_id", "recurring_series", ["member_id"])
    op.create_index("ix_recurring_series_court_id", "recurring_series", ["court_id"])
    op.create_table(
        "reservations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "member_id", sa.Uuid(), sa.ForeignKey("members.id"), nullable=False
        ),
        sa.Column(
            "court_id", sa.Uuid(), sa.ForeignKey("courts.id"), nullable=False
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("quote_amount_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        sa.Column("pricing_band", sa.String(32), nullable=False),
        sa.Column(
            "source_hold_id",
            sa.Uuid(),
            sa.ForeignKey("reservations.id"),
            nullable=True,
        ),
        sa.Column(
            "series_id",
            sa.Uuid(),
            sa.ForeignKey("recurring_series.id"),
            nullable=True,
        ),
        sa.Column("refund_outcome", sa.String(16), nullable=True),
        sa.Column("refund_amount_minor", sa.Integer(), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_reason", sa.String(500), nullable=True),
        sa.Column("idempotency_key", sa.String(200), nullable=True),
        sa.Column("request_hash", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.CheckConstraint("end_at > start_at", name="reservation_interval_order"),
        sa.CheckConstraint(
            "kind IN ('hold', 'booking')", name="reservation_kind_valid"
        ),
        sa.CheckConstraint(
            "state IN ('active', 'confirmed', 'expired', 'released', 'cancelled')",
            name="reservation_state_valid",
        ),
        sa.UniqueConstraint("source_hold_id", name="uq_reservation_source_hold"),
    )
    op.create_index("ix_reservations_member_id", "reservations", ["member_id"])
    op.create_index("ix_reservations_court_id", "reservations", ["court_id"])
    op.create_index("ix_reservations_start_at", "reservations", ["start_at"])
    op.create_index("ix_reservations_series_id", "reservations", ["series_id"])
    op.create_index(
        "ix_reservations_expires_at", "reservations", ["expires_at"]
    )
    op.create_index(
        "uq_hold_idempotency",
        "reservations",
        ["member_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("kind = 'hold' AND idempotency_key IS NOT NULL"),
    )
    op.execute(
        """
        ALTER TABLE reservations ADD CONSTRAINT reservations_no_overlap
        EXCLUDE USING gist (
          court_id WITH =,
          tstzrange(start_at, end_at, '[)') WITH &&
        )
        WHERE (
          (kind = 'hold' AND state = 'active')
          OR (kind = 'booking' AND state = 'confirmed')
        )
        """
    )
    op.create_table(
        "idempotency_records",
        sa.Column(
            "member_id", sa.Uuid(), sa.ForeignKey("members.id"), primary_key=True
        ),
        sa.Column("endpoint", sa.String(64), primary_key=True),
        sa.Column("key", sa.String(200), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("response_json", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column(
            "occurred_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column("metadata", sa.JSON(), nullable=False, server_default="{}"),
    )

    op.bulk_insert(
        sa.table(
            "venues",
            sa.column("id", sa.Uuid()),
            sa.column("name", sa.Text()),
            sa.column("timezone", sa.Text()),
            sa.column("currency", sa.String(8)),
            sa.column("active", sa.Boolean()),
        ),
        [
            {
                "id": uuid.UUID(VENUE_ID),
                "name": "Main Court",
                "timezone": "Asia/Kolkata",
                "currency": "INR",
                "active": True,
            }
        ],
    )
    op.bulk_insert(
        sa.table(
            "courts",
            sa.column("id", sa.Uuid()),
            sa.column("venue_id", sa.Uuid()),
            sa.column("name", sa.Text()),
            sa.column("active", sa.Boolean()),
        ),
        [
            {
                "id": uuid.UUID(COURT_ID),
                "venue_id": uuid.UUID(VENUE_ID),
                "name": "Court 1",
                "active": True,
            }
        ],
    )
    op.bulk_insert(
        sa.table(
            "court_opening_hours",
            sa.column("id", sa.Uuid()),
            sa.column("court_id", sa.Uuid()),
            sa.column("weekday", sa.SmallInteger()),
            sa.column("opens_local", sa.Time()),
            sa.column("closes_local", sa.Time()),
        ),
        [
            {
                "id": uuid.uuid4(),
                "court_id": uuid.UUID(COURT_ID),
                "weekday": day,
                "opens_local": time(6, 0),
                "closes_local": time(22, 0),
            }
            for day in range(1, 8)
        ],
    )
    op.bulk_insert(
        sa.table(
            "pricing_windows",
            sa.column("id", sa.Uuid()),
            sa.column("venue_id", sa.Uuid()),
            sa.column("weekday", sa.SmallInteger()),
            sa.column("start_local", sa.Time()),
            sa.column("end_local", sa.Time()),
            sa.column("band", sa.String(32)),
            sa.column("amount_minor_per_hour", sa.Integer()),
        ),
        [
            {
                "id": uuid.uuid4(),
                "venue_id": uuid.UUID(VENUE_ID),
                "weekday": day,
                "start_local": start,
                "end_local": end,
                "band": band,
                "amount_minor_per_hour": amount,
            }
            for day in range(1, 8)
            for start, end, band, amount in (
                (time(0, 0), time(18, 0), "off_peak", 50000),
                (time(18, 0), time(23, 59), "peak", 80000),
            )
        ],
    )


def downgrade() -> None:
    op.drop_table("audit_events")
    op.drop_table("idempotency_records")
    op.execute("ALTER TABLE reservations DROP CONSTRAINT reservations_no_overlap")
    op.drop_index("uq_hold_idempotency", table_name="reservations")
    op.drop_table("reservations")
    op.drop_table("recurring_series")
    op.drop_table("pricing_windows")
    op.drop_table("court_opening_hours")
    op.drop_table("courts")
    op.drop_table("venues")
    op.drop_table("members")
