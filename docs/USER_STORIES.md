# User Stories and Acceptance Criteria

## Court Booking Backend

Stories use the format: **As a \[role\], I want \[capability\], so that
\[benefit\].** Priority: P0 = MVP critical, P1 = important, P2 = later.

## Epic 1 --- Discovery and availability

### US-01 Browse venues and courts (P0)

As a member, I want to browse active venues and their courts so that I
can choose where to play.

**Acceptance criteria** - Given active venues exist, when I request the
venue/court list, then only active records are returned by default. -
Each court identifies its venue and venue time zone. - Inactive or
unknown courts cannot be held. - Unauthorized users cannot access
member-specific data.

### US-02 Check court availability (P0)

As a member, I want to see available and occupied intervals for a court
so that I can choose a suitable time.

**Acceptance criteria** - `GET /courts/{id}/availability` requires
`from` and `to`. - Invalid or overlong ranges are rejected. - Live holds
and confirmed bookings appear as occupied. - Expired holds and cancelled
bookings do not appear as occupied. - Response clearly states
availability is advisory. - Concurrent changes after the read do not
compromise booking correctness.

## Epic 2 --- Temporary holds and confirmation

### US-03 Place a temporary hold (P0)

As a member, I want to hold a court slot briefly so that I have time to
confirm it.

**Acceptance criteria** - `POST /holds` requires a court and valid
start/end interval. - Server assigns an expiry deadline; client cannot
extend it by changing the request. - A successful hold returns its ID,
expiry, and price quote. - Overlapping live holds or confirmed bookings
cause a conflict response. - A hold expires logically at
`expires_at <= database_now`, regardless of cleanup-worker health. -
Repeating the same request with the same idempotency key returns the
same hold. - Reusing that key with a different payload returns `409`. -
A member cannot exceed the configured live-hold cap.

### US-04 Confirm a hold (P0)

As a member, I want to confirm my hold so that it becomes a booking.

**Acceptance criteria** - Only the hold owner can confirm it. - A live
hold can be confirmed once. - Confirming an expired or released hold
fails with a stable conflict code. - Confirmation creates exactly one
booking and changes hold state in one transaction. - If the response is
lost and the client retries, the same booking ID is returned. - If
confirmation fails before commit, there is no booking row and the hold
remains in its prior valid state. - A member with three active future
bookings cannot confirm another booking.

### US-05 Enforce concurrent capacity (P0)

As the club, I want database-level overlap prevention so that concurrent
clients cannot double-book a court.

**Acceptance criteria** - Two concurrent overlapping hold requests for
the same court cannot both commit. - A hold cannot overlap a confirmed
booking. - A booking cannot overlap another confirmed booking or live
hold. - Adjacent intervals are allowed. - Tests use independent database
connections/transactions and synchronize competing requests. -
PostgreSQL constraint violations are translated into stable
`409 SLOT_UNAVAILABLE` responses.

## Epic 3 --- Cancellation and refunds

### US-06 Cancel a booking (P0)

As a member, I want to cancel my future booking so that the slot becomes
available to others.

**Acceptance criteria** - Only the booking owner or authorized staff can
cancel. - Only a confirmed booking can transition to cancelled. - The
slot becomes available after cancellation commits. - Repeated
cancellation returns the original cancellation timestamp and refund
outcome. - A failed cancellation leaves booking state unchanged.

### US-07 Apply the 24-hour refund rule (P0)

As a member, I want the refund policy applied consistently so that I
know what amount is returned.

**Acceptance criteria** - Cancellation at exactly 24 hours before start
qualifies for full refund. - Cancellation earlier than 24 hours
qualifies for full refund. - Cancellation even slightly inside 24 hours
yields no refund. - The outcome and amount are persisted in the same
transaction as cancellation. - V1 records the refund outcome;
payment-provider execution is out of scope.

## Epic 4 --- Recurring bookings

### US-08 Create a weekly recurring series (P0)

As a member, I want to book the same court at the same local time every
week so that I do not need to repeat the booking process.

**Acceptance criteria** - Request identifies weekday, local start time,
duration, time zone, first date, and bounded end condition. - Only
weekly recurrence is supported in V1. - Maximum occurrence count is
enforced. - Each occurrence has an independent booking ID and price
snapshot. - All occurrences are created in one transaction. - If any
occurrence conflicts or exceeds the member limit, no series or
occurrence is committed. - Recurrence is interpreted in venue-local
wall-clock time. - DST nonexistent/ambiguous local times follow the
documented policy.

### US-09 Cancel a recurring series (P1)

As a member, I want to cancel the remaining future occurrences of a
series so that future weekly reservations are released.

**Acceptance criteria** - Past occurrences remain unchanged. - Future
confirmed occurrences are cancelled according to the cancellation/refund
rule individually. - Repeated series cancellation is idempotent. - The
API returns per-occurrence outcomes. - A product decision is required on
whether members can cancel one occurrence independently; V1 should
support individual occurrence cancellation through the standard booking
cancel endpoint.

## Epic 5 --- Pricing

### US-10 Apply venue peak and off-peak prices (P0)

As a member, I want the quote to reflect the venue's time band so that
the price is predictable before confirming.

**Acceptance criteria** - Pricing windows are defined in venue-local
time. - Peak and off-peak prices use integer minor currency units. - A
booking entirely within a single pricing band gets that band's price,
billed as `hourly_minor_units * duration_minutes // 60` so non-hourly
durations are supported. - A booking crossing a band boundary is rejected
in V1. - The quoted price
is snapshotted for the hold and confirmed booking. - Later price
configuration changes do not mutate existing booking amounts.

## Epic 6 --- Member booking limits

### US-11 Enforce maximum three active future bookings (P0)

As the club, I want to limit each member to three active future bookings
so that access is distributed fairly.

**Acceptance criteria** - Count spans all venues and courts. - Only
future confirmed bookings count; cancelled and past bookings do not. -
Each occurrence in a recurring series counts separately. - Concurrent
confirmation requests cannot bypass the cap. - A rejected confirmation
does not create a booking. - The count and write are protected by a
transaction/locking strategy.

## Epic 7 --- Staff operations

### US-12 View weekly court utilization (P0)

As staff, I want to view weekly utilization per venue and court so that
I can understand capacity usage.

**Acceptance criteria** - Staff role is required. - Week is defined by
venue-local Monday through Sunday. - Response includes total open
minutes, booked minutes, utilization percentage, and per-court
breakdown. - Cancelled bookings are excluded. - Live holds are reported
separately. - Percentages are computed from configured open minutes;
zero denominator is handled without division errors.

### US-13 Audit booking events (P1)

As staff, I want booking and hold state changes to be auditable so that
disputes can be investigated.

**Acceptance criteria** - Hold creation, expiry, confirmation,
cancellation, and recurring-series creation produce audit events. -
Events include actor, entity, action, and timestamp. - Sensitive
credentials are never included in event metadata.

## Epic 8 --- Platform quality

### US-14 Run the service locally (P0)

As a developer, I want the whole system to run with Docker Compose so
that setup is repeatable.

**Acceptance criteria** - `docker compose up --build` starts PostgreSQL,
API, and expiry worker. - Health checks report readiness only when
dependencies are ready. - README documents migration, seed, test, lint,
and type-check commands. - A fresh database can be migrated from zero.

### US-15 Maintain quality gates (P0)

As a maintainer, I want CI to run tests, Ruff, and mypy so that defects
are caught before merge.

**Acceptance criteria** - CI runs on pull requests and pushes to the
main branch. - Tests use PostgreSQL 15, not SQLite, for
concurrency/constraint coverage. - Ruff formatting/lint and mypy run
with strict project configuration. - No inline `type: ignore`, `noqa`,
or equivalent suppressions are used to hide defects. - Alembic migration
consistency is checked.

## Cross-cutting definition of done

A story is done only when: 1. API behavior and OpenAPI schema are
documented. 2. Authorization and validation are covered. 3. Success,
conflict, boundary, and failure tests exist. 4. Transaction boundaries
and database constraints are reviewed. 5. Logs/audit events are
appropriate and contain no secrets. 6. Ruff and mypy pass without inline
suppressions. 7. README/limitations/design docs are updated where
behavior or assumptions change.
