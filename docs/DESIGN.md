# System Design and Assumptions

## Court Booking Backend

**Review gate:** End of Week 1. The brief is intentionally incomplete,
so where it is silent this document decides, records and applies a value
consistently. The design review is recorded as **accepted** below; any
later client replacement is handled through the mid-month change protocol
in `ROADMAP.md`.

## 1. Context and design principles

The backend coordinates scarce court-time intervals across concurrent
clients. Correctness must survive races, process restarts, delayed
workers, and client retries. PostgreSQL is the authority for reservation
state. Application checks improve error messages but are not the
concurrency guarantee.

Design principles: - Enforce invariants as close to persisted state as
possible. - Use short transactions and explicit state transitions. -
Treat availability as a read model, never as a lock. - Make retry
behavior deterministic. - Store money as integer minor units. - Store
instants in UTC and recurrence intent in venue-local time. - Make
background jobs idempotent; never depend on punctual cleanup for
correctness.

## 2. Proposed architecture

``` text
Member / Staff Client
        |
        v
FastAPI routes + authentication / authorization
        |
        v
Application services (hold, confirm, cancel, recurrence, pricing, utilization)
        |
        v
SQLAlchemy 2 transaction boundary
        |
        v
PostgreSQL 15
  - exclusion constraints for court interval conflicts
  - unique constraints for idempotency and hold->booking
  - row locks / serializable or advisory locking for member caps
        ^
        |
Expiry worker (periodic, idempotent)
```

Single deployable API plus a separate worker process from the same
codebase is preferred for the first release. No message broker is
required initially. The worker can use a database polling loop. If event
volume grows, a durable queue can be introduced later.

## 3. Data model and state machines

### Hold

States: `active`, `confirmed`, `expired`, `released`.

Allowed transitions: - `active -> confirmed` - `active -> expired` -
`active -> released` - Terminal states do not transition back to
active. - Expiry is logically determined by
`expires_at <= database_now`, even before the persisted status changes
to `expired`.

### Booking

States: `confirmed`, `cancelled`. - A booking is created only from a
valid hold or within the recurring-series transaction. -
`confirmed -> cancelled` is the only V1 transition. - Cancellation
outcome and timestamp are immutable after first cancellation.

### Recurring series

States: `active`, `cancelled`, `completed`. - Series creation and
occurrence creation commit together. - Individual occurrence bookings
remain independently cancellable. - Series cancellation affects future
occurrences only.

### Suggested relational tables

-   `venues`
-   `courts`
-   `court_opening_hours`
-   `pricing_windows`
-   `holds`
-   `bookings`
-   `recurring_series`
-   `idempotency_records`
-   `audit_events`

Use UUID primary keys. Add indexes on `(court_id, start_at)`,
`(member_id, status, start_at)`, `expires_at`, and series linkage.

## 4. Proving no double-booking

**Chosen implementation decision:** one capacity-owning `reservations`
table. Rows have a `kind` (`hold` or `booking`) and a `state`
(`active`/`confirmed`/`expired`/`released` for holds,
`confirmed`/`cancelled` for bookings). A single partial exclusion
constraint covers every capacity-consuming state, so there is no
cross-table gap. `source_hold_id` is unique on booking rows and is the
idempotent conversion reference. The `holds` and `bookings` resources in
the API are projections over this table.

### PostgreSQL exclusion constraint

Represent intervals with `tstzrange(start_at, end_at, '[)')`. Enable
`btree_gist` and constrain court equality plus range overlap:

``` sql
CREATE EXTENSION IF NOT EXISTS btree_gist;

ALTER TABLE reservations
ADD CONSTRAINT reservations_no_overlap
EXCLUDE USING gist (
  court_id WITH =,
  tstzrange(start_at, end_at, '[)') WITH &&
)
WHERE (
  (kind = 'hold' AND state = 'active')
  OR (kind = 'booking' AND state = 'confirmed')
);
```

A confirmed booking is created by transitioning its hold out of the
capacity predicate and inserting the booking row in the same transaction;
the two rows therefore never overlap in the index.

### Transactional discipline around the constraint

1. Use a per-court transaction-scoped advisory lock (derived from the
   court UUID) for all hold creation and recurring-series creation.
2. Lock the member row first, then courts in sorted UUID order; every
   path follows this order so deadlocks cannot form.
3. Under the court lock, physically expire stale holds, then insert or
   update. Exclusion violations are translated to `409 SLOT_UNAVAILABLE`.
4. Confirmation holds the hold row under `SELECT ... FOR UPDATE` and
   relies on the unique `source_hold_id` for retry safety; no new court
   capacity is acquired, so it does not need the court lock.
5. Cancellation only removes capacity and is safe without the court lock.
6. Competing operations are tested with independent connections and
   synchronized threads against PostgreSQL 15.

### Constraint behavior

-   Half-open intervals permit `[10:00, 11:00)` followed by
    `[11:00, 12:00)`.
-   A live hold blocks until its expiry instant.
-   Expired holds must be excluded from the active predicate. Because a
    partial index predicate cannot safely depend on current time, do not
    attempt `WHERE expires_at > now()` in an index predicate. Use a
    persisted state plus cleanup and a transactional expiry sweep before
    conflict checks; also ensure hold creation/confirmation evaluates
    expiry under the court lock.
-   For robust database-only enforcement, a unified reservation table
    plus explicit state transitions and court lock is the pragmatic V1
    solution. The expiry worker is not the correctness mechanism.

## 5. Idempotent confirmation

-   Hold ID is the idempotency identity for confirm.
-   `reservations.source_hold_id` is unique, nullable and references the
    hold reservation row.
-   Confirm transaction locks the hold row (`SELECT ... FOR UPDATE`).
-   If hold status is confirmed, load and return the booking linked by
    unique `source_hold_id`.
-   If active but expired, transition to expired and return conflict.
-   Otherwise validate member cap, insert booking, transition hold to
    confirmed, persist audit event, and commit.
-   A database unique constraint on `source_hold_id` prevents two
    booking rows even if application logic regresses.
-   If response delivery fails after commit, retry finds the existing
    booking and returns the same ID.

## 6. Atomicity and transaction boundaries

Each public mutation is one transaction: - Hold creation: idempotency
record + hold/reservation + audit event. - Confirm: booking + hold
transition + price snapshot + idempotency result + audit event. -
Cancel: booking status + refund outcome + timestamp + audit event. -
Recurrence: series + all occurrences + audit events. - No external
payment or notification call occurs inside these transactions. If
integrations are added later, use an outbox table and asynchronous
delivery.

## 7. Member booking cap under concurrency

A plain `COUNT(*)` followed by insert is race-prone. Two confirmations
can both observe two active bookings and both create a third/fourth.

V1 strategy: - Lock the member row with `SELECT ... FOR UPDATE` for
every confirmation and recurring-series creation that can increase the
count. - Count active future confirmed occurrences after obtaining the
lock. - Reject if existing count + requested additions exceeds three. -
Keep the member row as the serialization point across courts. - Ensure
all booking-creation paths use this lock; database role permissions and
service boundaries should prevent bypass paths. - If member identity is
not represented by a local row, create a stable member-account row keyed
to the auth subject.

## 8. Expiry behavior

-   Store `expires_at` in UTC.
-   Compare against database `CURRENT_TIMESTAMP` inside transactions.
-   Expiry worker periodically updates active holds whose expiry has
    passed.
-   Hold creation checks and marks expired reservations under the court
    lock before deciding availability.
-   Confirm checks expiry while holding the hold row lock.
-   If the worker is down, expired holds are still treated as expired by
    request paths.
-   Worker retries are safe and idempotent.

## 9. Pricing design

-   Store venue IANA time zone.
-   Store peak windows as local weekday/time ranges.
-   Price is integer minor units per hour. **Decision:** durations need
    not be whole hours; `amount_minor = rate_minor_per_hour *
    duration_minutes // 60` (integer floor division). This is
    deterministic and avoids rejecting a 90-minute booking the club may
    want to allow.
-   A requested interval must be fully covered by exactly one pricing
    band.
-   Snapshot quote at hold creation; copy quote to booking on
    confirmation.
-   Do not recalculate existing bookings after configuration changes.

## 10. Recurrence and DST

-   Weekly recurrence is defined by weekday and local wall-clock start
    time in venue time zone.
-   Expand dates before starting the write transaction; validate maximum
    count and booking horizon.
-   Resolve each local date/time with `zoneinfo`.
-   Reject nonexistent local times.
-   For ambiguous local times, choose the earlier offset (`fold=0`).
-   In one transaction, lock member and all relevant court capacity,
    verify conflicts for every occurrence, then insert series and
    occurrences.
-   Any failure rolls back the whole series.

## 11. Staff utilization

-   Week starts Monday in venue-local calendar.
-   Convert local week boundaries to UTC instants.
-   Numerator: sum of overlap minutes between confirmed bookings and
    court-open intervals.
-   Denominator: sum of configured court-open minutes for active courts.
-   Cancelled bookings excluded; active holds reported separately.
-   Clamp/validate input week and avoid double-counting overlaps
    (database invariants should already prevent them).

## 12. Alternatives considered and rejected

  -----------------------------------------------------------------------
  Alternative                         Why rejected for V1
  ----------------------------------- -----------------------------------
  Check availability then insert      Race condition; two requests can
  without database protection         both pass the check.

  Redis distributed lock as the only  Adds infrastructure and
  guarantee                           lock-expiry/fencing complexity;
                                      database remains final source of
                                      truth.

  SQLite for tests/runtime            Does not reproduce PostgreSQL
                                      exclusion constraints, range types,
                                      or locking behavior.

  Separate holds/bookings with only   Does not prevent cross-table
  independent exclusion constraints   overlap without shared locking or a
                                      unified capacity table.

  Long-lived holds                    Worsens capacity hoarding and does
                                      not solve abandoned client
                                      sessions.

  Confirm endpoint creates a new      Violates retry safety.
  booking on every retry              

  Cron cleanup as the sole expiry     Worker delays/outages would leave
  mechanism                           stale holds blocking capacity.

  Partial recurring series on         Can surprise users with a different
  conflict                            set of reservations than requested;
                                      all-or-nothing is simpler to
                                      explain.

  Floating-point prices               Rounding errors; integer minor
                                      units are deterministic.

  External payment call inside        Network failures and long-held
  database transaction                locks create partial distributed
                                      outcomes. Use an outbox if payment
                                      is later added.
  -----------------------------------------------------------------------

## 13. Security and operations

-   JWT validation and role-based access.
-   Object-level ownership checks on every resource.
-   Database credentials least privilege.
-   Request IDs and structured logs.
-   No PII or secrets in logs beyond necessary member reference.
-   Health endpoints distinguish process liveness from dependency
    readiness.
-   Migrations run before API deployment; do not race multiple migration
    processes.
-   Worker exposes heartbeat/last-run metrics.
-   Backups and restore tests are production requirements.

## 14. Design review decisions (recorded and applied)

The brief is silent on the following, so these are the values applied
consistently by the implementation. They are treated as accepted; a
client replacement goes through the change protocol in `ROADMAP.md`.

1.  Hold TTL: five minutes, server-controlled.
2.  Cap: three future confirmed occurrences per member; live holds
    separately capped at three.
3.  Weekly series: all-or-nothing, at most 12 occurrences.
4.  Exactly 24 hours before start qualifies for a full refund.
5.  Recurrence is venue-local; nonexistent local times rejected,
    ambiguous times use `fold=0` (earlier offset).
6.  One pricing band per booking; cross-band bookings rejected.
7.  Refund is a recorded policy outcome, not a payment, in the MVP.
8.  Availability window is limited to 31 days.
9.  Utilization denominator is configured court-open minutes; if none
    are configured the utilization is reported as zero rather than
    falling back to calendar time.
10. Capacity is owned by one unified `reservations` table with a single
    exclusion constraint, not separate holds/bookings tables.
11. Durations may be any whole number of minutes; price uses integer
    floor division of hourly minor units (see section 9).
12. JWT bearer auth is required when `AUTH_REQUIRED=true` (production).
    With `AUTH_REQUIRED=false` (local/CI default) a stable development
    member is used so the fixed contract can be exercised without an
    identity provider; a valid JWT, when supplied, still wins.
13. `Idempotency-Key` on `POST /holds` is honored when sent; when absent
    a fresh hold is created. Retries that do send the same key are
    deduplicated as documented in `API.md`.
14. Staff may cancel any confirmed booking; members may cancel only
    their own.
