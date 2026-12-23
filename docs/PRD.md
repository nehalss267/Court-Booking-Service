# Product Requirements Document (PRD)

## Court Booking Backend

**Target stack:** Python 3.11, FastAPI, SQLAlchemy 2, Alembic,
PostgreSQL 15, pytest, Ruff, mypy, Docker Compose

## 1. Product summary

The community club operates sports courts across multiple venues and
rents them by the hour. Members currently experience double-bookings and
need a dependable way to discover, reserve, confirm, cancel, and repeat
bookings. Staff need a weekly view of court utilization.

This project delivers a backend API that treats court capacity as a
scarce resource. It uses short-lived holds followed by confirmation,
database-enforced overlap protection, idempotent confirmation,
transactional multi-step operations, explicit expiry handling,
cancellation/refund rules, recurring booking generation, venue-specific
peak/off-peak pricing, and staff utilization reporting.

## 2. Problem statement

The current booking process permits two or more members to believe they
have secured the same court and time. Unconfirmed reservations may also
remain blocking indefinitely. The club lacks consistent
cancellation/refund handling, recurring booking support, and reliable
utilization reporting.

## 3. Goals and measurable outcomes

1.  **No overlapping confirmed bookings or live holds for the same
    court.** Enforced by PostgreSQL, not only application-level checks.
2.  **Safe confirmation retries.** Repeating a confirm request for the
    same hold returns the same booking result and never creates a second
    booking.
3.  **Bounded reservation lifetime.** Every hold expires automatically
    at a stored deadline; an expired hold cannot be confirmed.
4.  **Atomic workflows.** A failed operation leaves no partial database
    state.
5.  **Member booking cap.** A member may have no more than three active
    future bookings, including qualifying future recurring occurrences
    according to the counting rule below.
6.  **Correct cancellation outcome.** Cancellation at least 24 hours
    before the booking start yields a full refund; cancellation inside
    24 hours yields no refund.
7.  **Recurring booking support.** Members can request a weekly series
    with explicit end conditions; each occurrence is independently
    conflict-checked and represented.
8.  **Transparent pricing.** Price is calculated using the venue's
    configured peak/off-peak schedule and snapshotted on the booking.
9.  **Staff visibility.** Staff can inspect weekly booked/available
    court time and utilization by venue and court.
10. **Reproducible delivery.** A clean checkout can be started with
    `docker compose up`; CI runs tests, Ruff, and mypy.

## 4. Non-goals for the first release

-   Online payment collection, card tokenization, chargebacks, or
    payment-provider integration. Refunds are recorded as booking ledger
    outcomes, not actual payment-provider transactions.
-   Court maintenance workflows, closures, weather cancellation, or
    staff overrides.
-   Waitlists, auctions, promo codes, memberships with tiered discounts,
    and dynamic pricing.
-   Multi-time-zone user experiences beyond storing venue time zones and
    exposing ISO-8601 timestamps.
-   A consumer web/mobile UI.
-   Arbitrary recurrence rules (monthly, weekdays-only, RRULE). V1
    supports weekly recurrence only.
-   Guaranteed all-or-nothing creation of an entire recurring series
    when the club chooses partial acceptance. The selected policy is
    documented below.

## 5. Users and roles

### Member

-   Browse availability for a court and time range.
-   Create a short-lived hold.
-   Confirm a hold.
-   Retry confirmation safely after network timeouts.
-   Cancel a booking and see the refund outcome.
-   Create a weekly recurring booking.
-   View their own bookings and recurring series.

### Staff

-   View utilization for a venue/court and calendar week.
-   See bookings and holds relevant to operational reporting.
-   Staff authentication/authorization is required for staff-only
    reporting endpoints.

### System

-   Expires stale holds.
-   Generates recurring occurrences within the configured booking
    horizon.
-   Maintains immutable booking price/refund snapshots and audit events.

## 6. Domain definitions

-   **Venue:** A physical club location, with an IANA time-zone
    identifier and pricing configuration.
-   **Court:** A bookable resource belonging to exactly one venue.
-   **Slot:** A requested interval on a court. V1 uses half-open
    intervals `[start, end)` so adjacent bookings are allowed.
-   **Hold:** A temporary reservation with an expiry timestamp. A hold
    is not a confirmed booking.
-   **Booking:** A confirmed reservation for one court and interval.
-   **Recurring series:** A member's weekly booking instruction, which
    produces individual occurrence bookings.
-   **Active future booking:** A confirmed booking whose status is
    `confirmed` and whose start time is in the future. A live hold is
    not counted as an active booking; holds are separately rate-limited.
-   **Refund outcome:** `full` or `none` based on the cancellation
    cutoff. This is a policy record, not a payment-provider refund.

## 7. Functional requirements

### FR-01 Availability

-   Members can query a court over a bounded date/time range.
-   The response identifies bookable intervals, occupied intervals,
    venue time zone, and pricing where practical.
-   Availability is advisory. A slot may be taken between the read and a
    subsequent hold request.
-   The hold-creation transaction is the authoritative arbiter.

### FR-02 Create hold

-   `POST /holds` accepts court, start, end, and an idempotency key.
-   Validate court existence, interval validity, venue operating rules,
    member eligibility, booking horizon, and member limits.
-   A hold has a configurable short TTL; default assumption: 5 minutes.
-   A hold consumes the court interval while live.
-   A hold expires at `expires_at`; an expired hold never blocks a new
    hold or booking.
-   Concurrent requests for overlapping intervals on the same court
    cannot both succeed.
-   The response returns hold ID, expiry, quoted price, and state.

### FR-03 Confirm hold

-   `POST /holds/{id}/confirm` converts a live hold into exactly one
    confirmed booking.
-   Confirmation is idempotent for a given hold. Repeated requests
    return the same booking ID and stable result.
-   A hold cannot be confirmed after expiry or after
    cancellation/release.
-   Confirm operation is atomic: booking creation, hold transition,
    price snapshot, and idempotency result commit together.
-   If the hold is already confirmed, return the existing booking
    result.

### FR-04 Cancel booking

-   `POST /bookings/{id}/cancel` is idempotent.
-   Cancellation is permitted only to the booking owner or authorized
    staff.
-   Refund outcome is `full` when cancellation time is less than or
    equal to `start_at - 24 hours`; otherwise `none`.
-   Cancelled bookings no longer consume court capacity.
-   Cancellation status and refund outcome are committed atomically.
-   Repeated cancellation returns the original cancellation outcome; it
    does not recalculate it later.

### FR-05 Weekly recurring booking

-   Member submits court, local start time, duration, venue time zone,
    weekday, first date, and either occurrence count or end date.
-   V1 policy: create the series and its occurrences in one database
    transaction; if any requested occurrence conflicts or violates a
    limit, reject the entire request. This avoids surprising partial
    series.
-   Each occurrence is a normal booking with its own booking ID,
    start/end, price snapshot, and cancellation state, linked to the
    series.
-   Weekly generation is bounded by a configurable maximum (default
    assumption: 12 occurrences per request) and booking horizon.
-   DST handling: recurrence is defined in the venue's local wall-clock
    time. Each occurrence is resolved to an instant using the venue's
    IANA time zone. Nonexistent local times are rejected; ambiguous
    local times use the earlier offset and are disclosed in API
    documentation.
-   The active future booking cap applies to each occurrence. The series
    request is rejected if it would cause the member to exceed three
    active future bookings.

### FR-06 Pricing

-   Each venue configures peak windows and off-peak base prices, in
    integer minor currency units (e.g. paise).
-   V1 assumes a booking interval must fall wholly within one pricing
    band. Cross-band bookings are rejected with a validation error
    rather than split-priced.
-   Peak windows are venue-local and may cross midnight only if
    explicitly represented as two windows.
-   Price is computed at hold creation and snapshotted at confirmation.
    If pricing changes while a hold is live, the hold's quote remains
    valid until expiry.
-   Currency is configured per venue; no foreign exchange conversion.

### FR-07 Member active-booking limit

-   A member may have at most three active future confirmed bookings
    across all venues/courts.
-   The limit is checked transactionally during confirmation and
    recurring-series creation.
-   Holds do not count toward the three-booking limit, but a separate
    configurable limit of three concurrent live holds per member is
    assumed to mitigate hoarding.
-   If the product owner wants holds to count toward the cap, this must
    be changed explicitly.

### FR-08 Staff weekly utilization

-   Staff can request utilization for a venue and ISO week (or explicit
    week start/end).
-   Report total scheduled court minutes, booked minutes, utilization
    percentage, and per-court breakdown.
-   Cancelled bookings are excluded. Live holds are reported separately
    and excluded from confirmed utilization.
-   Denominator is configured court-open minutes for the requested week.
    **Decision:** if operating hours are not configured, report zero
    utilization rather than substituting calendar time; this keeps the
    metric honest and is recorded in `DESIGN.md` section 14.

### FR-09 Expiry

-   Expired holds are logically inactive based on `expires_at <= now()`
    and are physically transitioned to `expired` by a cleanup worker.
-   Correctness must not depend on the worker running on time.
-   Hold queries and exclusion logic must treat expired holds as free
    immediately.
-   A periodic worker runs every minute in the initial deployment; a
    scheduled task/worker is part of Docker Compose.

### FR-10 Auditability

-   Record created/updated timestamps and state transitions for holds
    and bookings.
-   Store actor/member ID, action, timestamp, and relevant entity IDs
    for confirm/cancel/recurrence events.
-   Do not log authentication secrets or payment details.

## 8. Business rules and assumptions

These values resolve gaps in the brief and are applied consistently; the
full decision register (including auth, idempotency, capacity table and
duration billing) is in `DESIGN.md` section 14.

  -----------------------------------------------------------------------
  Topic                               V1 decision
  ----------------------------------- -----------------------------------
  Interval semantics                  Half-open `[start_at, end_at)`;
                                      back-to-back bookings are allowed.

  Time zone                           Persist UTC instants; venue stores
                                      IANA zone; recurrence is
                                      venue-local.

  Hold TTL                            5 minutes, configurable.

  Hold reuse                          A hold ID is confirmed once;
                                      confirm retries return same
                                      booking.

  Active booking cap                  Maximum 3 future confirmed
                                      occurrences per member across the
                                      club.

  Live hold cap                       Maximum 3 live holds per member.

  Cancellation boundary               Exactly 24 hours before start
                                      qualifies for full refund.

  Refund                              Record full/none outcome; actual
                                      payment execution is out of scope.

  Recurrence                          Weekly only; 1--12 occurrences;
                                      all-or-nothing creation.

   Pricing                             One pricing band per booking; price
                                       snapshot fixed at hold
                                       creation/confirmation; any whole
                                       minute duration is billed as
                                       `hourly_minor * minutes // 60`.

  Availability                        Advisory; successful hold creation
                                      is the reservation guarantee.

  Authentication                      JWT or equivalent bearer auth;
                                      member identity comes from token,
                                      never request body.

  Staff                               Separate role/permission required
                                      for utilization endpoints.
  -----------------------------------------------------------------------

## 9. Non-functional requirements

### Correctness and consistency

-   PostgreSQL is the source of truth.
-   Prevent overlaps at the database layer using range/exclusion
    constraints, not a check-then-insert application pattern alone.
-   Use transactions and appropriate row locks for member caps and state
    transitions.
-   Use database time for expiry comparisons where possible to avoid
    application clock skew.
-   Use idempotency keys for client-initiated create operations and
    stable resource IDs for confirm/cancel retries.

### Performance

Initial target assumptions (to validate with the client): - Availability
query: p95 under 500 ms for a 30-day window. - Hold/confirm/cancel: p95
under 500 ms excluding external dependencies. - Support 100 concurrent
booking attempts without double-booking or unhandled integrity errors. -
Staff weekly utilization: p95 under 2 seconds for a venue with up to 100
courts.

### Security

-   Authenticated member endpoints.
-   Object-level authorization: members can access only their own
    holds/bookings.
-   Staff authorization for reporting.
-   Validate and bound date ranges, recurrence count, and payload sizes.
-   Secrets via environment variables; production secrets are not
    committed.
-   Structured logs with correlation/request IDs.

### Reliability and operability

-   Health/readiness endpoints.
-   Alembic migrations run as an explicit startup/deploy step.
-   Database backups and restore procedure documented for production.
-   Expiry worker is observable and safe to rerun.
-   CI gates tests, formatting/lint, type checks, and migration
    consistency.

## 10. Acceptance criteria

1.  Two concurrent overlapping hold requests for the same court result
    in at most one successful live hold.
2.  An overlapping hold and confirmed booking cannot coexist for the
    same court.
3.  A hold is considered expired at its deadline even if the cleanup
    worker is stopped.
4.  A confirm request repeated after a simulated client timeout returns
    the same booking ID and creates one booking row.
5.  A failed confirm transaction leaves the hold unconfirmed and creates
    no booking.
6.  A failed recurring request leaves no series or occurrence rows.
7.  A member cannot exceed three active future confirmed bookings
    through concurrent requests.
8.  Cancellation at exactly 24 hours returns `full`; cancellation just
    inside 24 hours returns `none`.
9.  Repeated cancellation returns the original refund outcome.
10. Peak/off-peak price is selected using venue-local time and stored as
    a snapshot.
11. Weekly recurrence produces correct local weekday/time across the
    requested dates and handles DST according to policy.
12. Staff utilization excludes cancelled bookings and reports holds
    separately.
13. `docker compose up --build` starts the API, database, and expiry
    worker; README explains migrations and tests.
14. CI passes pytest, Ruff, and mypy without inline suppressions.

## 11. Open questions for client review

1.  What are the club's actual opening hours, closure days, and court
    maintenance rules?
2.  What is the maximum advance booking horizon?
3.  Is the five-minute hold TTL acceptable, and should members be
    allowed multiple simultaneous holds?
4.  Should the three-booking limit count holds, recurring future
    occurrences, or only confirmed bookings? V1 counts confirmed
    occurrences and separately caps live holds.
5.  Are bookings restricted to fixed hourly blocks, or can members
    choose arbitrary durations?
6.  Can a booking span peak and off-peak windows, and if so should it be
    split-priced?
7.  Are prices inclusive of taxes/fees? What currencies and rounding
    rules apply?
8.  Is a refund a real payment-provider refund, club credit, or only a
    policy outcome?
9.  Can staff cancel/override a booking, and should they be able to
    force an overlap in emergencies?
10. Should a recurring series be all-or-nothing or allow successful
    occurrences while skipping conflicts?
11. What should happen if a venue changes its time zone or pricing after
    future recurring occurrences are created?
12. Should members be notified by email/SMS/push on hold expiry,
    confirmation, cancellation, or recurrence conflict?
13. What identity provider and member provisioning process are used?
14. What is the expected peak concurrency, number of venues/courts, and
    retention period?
15. Do staff need CSV export, revenue reporting, or only utilization?

## 12. Release scope

**MVP:** member auth assumptions, court/venue read model, availability,
holds, confirm, cancellation/refund outcome, weekly recurrence, pricing,
staff utilization, expiry worker, tests, Docker Compose, CI, README,
DESIGN.md, LIMITATIONS.md.

**Post-MVP:** payment gateway, notifications, waitlists, staff
overrides, advanced recurrence, revenue analytics, admin UI, and
multi-region deployment.
