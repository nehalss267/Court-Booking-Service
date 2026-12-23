# Three-Week Delivery Roadmap

## Court Booking Backend

**Delivery approach:** Week 1 is discovery, architecture, and review.
Weeks 2--3 implement and harden the MVP. A requirement change is
expected mid-month, so reserve explicit change capacity and protect core
invariants.

## Milestones

  -----------------------------------------------------------------------------------
  Week                    Focus                   Exit criteria
  ----------------------- ----------------------- -----------------------------------
  Week 1                  Requirements, domain    PRD, API, user stories, DESIGN.md,
                          model, API contract,    risks/open questions reviewed and
                          design review           decisions recorded

  Week 2                  Core booking lifecycle  Holds, confirm, cancellation,
                          and concurrency         pricing, migrations,
                                                  concurrency/idempotency/atomicity
                                                  tests

  Week 3                  Recurrence,             Recurrence, staff utilization,
                          utilization,            expiry worker, Docker Compose, CI,
                          operational readiness   README, LIMITATIONS.md, walkthrough
  -----------------------------------------------------------------------------------

## Week 1 --- Discover and design (Days 1--5)

### Day 1: Requirement decomposition

-   Extract actors, workflows, fixed endpoints, invariants, and delivery
    constraints.
-   Identify ambiguity: time zones, interval boundaries, hold TTL,
    pricing windows, recurring conflict policy, refunds, booking cap.
-   Write initial PRD and open-question list.
-   Define vocabulary and state transitions.

**Deliverable:** PRD v0.1 and assumptions register.

### Day 2: API and user experience contract

-   Define request/response/error schemas for the four fixed endpoints.
-   Define idempotency semantics and authorization.
-   Draft recurrence, utilization, venue/court discovery endpoints.
-   Define time and money formats.

**Deliverable:** API.md v0.1 and user stories.

### Day 3: Data model and concurrency proof

-   Compare separate holds/bookings with a unified reservations table.
-   Decide PostgreSQL range/exclusion constraint strategy.
-   Define member-level locking for the three-booking cap.
-   Define idempotent confirm transaction and expiry semantics.
-   Design failure-injection and multi-connection test cases.

**Deliverable:** DESIGN.md with diagrams, constraints, and test plan.

### Day 4: Threats, operations, and acceptance

-   Define auth boundaries, audit events, logging, worker behavior,
    health checks.
-   Define test matrix and non-functional targets.
-   Draft LIMITATIONS.md and README structure.
-   Validate Docker Compose and CI requirements.

### Day 5: Formal review gate

-   Walk reviewer through assumptions, rejected alternatives, and
    concurrency guarantee.
-   Record client answers and requirement decisions.
-   Update docs and mark decisions as accepted or pending.
-   Do not begin core implementation until the design review is
    accepted.

**Week 1 exit:** approved PRD/API/design decisions; prioritized backlog;
test plan.

## Week 2 --- Build booking core (Days 6--10)

### Day 6: Repository and foundation

-   Create FastAPI app structure, settings, SQLAlchemy 2 session
    lifecycle, Alembic.
-   Add PostgreSQL 15 Docker Compose service and health checks.
-   Add Ruff/mypy/pytest configuration and CI skeleton.
-   Create venue, court, member, reservation/hold, booking models.

### Day 7: Database invariants and holds

-   Add `btree_gist` migration and exclusion constraint(s).
-   Implement court-level serialization strategy where needed.
-   Implement `POST /holds`, idempotency key/request hash, pricing
    quote.
-   Implement availability query with expired-hold filtering.
-   Add tests for overlap, adjacency, expiry, and idempotent hold
    creation.

### Day 8: Confirm and cancellation

-   Implement row-locked confirm flow and unique source-hold reference.
-   Implement member-row lock and active-booking count.
-   Implement cancellation and immutable refund outcome.
-   Add transaction rollback/failure-injection tests.
-   Add retry-after-commit confirm test.

### Day 9: Pricing and expiry worker

-   Implement venue-local peak/off-peak windows and price snapshots.
-   Implement expiry worker with safe repeated execution.
-   Add tests for boundary times, timezone conversion, quote stability,
    worker outage semantics.

### Day 10: Core hardening and review

-   Run parallel booking race tests against PostgreSQL.
-   Verify same-table and cross-state overlap protection.
-   Review transaction boundaries and authorization.
-   Update API docs and design decisions.
-   Demo hold → confirm → retry → cancel.

**Week 2 exit:** fixed endpoints work; core invariants have automated
PostgreSQL-backed tests.

## Mid-month requirement-change protocol

A requirement change is expected. Do not silently patch behavior. For
each change: 1. Capture the new requirement and reason. 2. Identify
affected PRD, API, schema, stories, tests, and operational docs. 3.
State whether it changes an invariant or only a presentation/detail. 4.
Write an ADR (short decision record) with alternatives and migration
impact. 5. Estimate impact and agree what moves out of scope. 6.
Add/update tests before changing implementation. 7. Preserve backward
compatibility or document a versioned contract change. 8. Re-run
concurrency, retry, and rollback tests even if the change appears
unrelated.

Reserve approximately 20% of Week 3 capacity for this change. If it
arrives earlier, use Week 2 hardening buffer and renegotiate scope.

## Week 3 --- Complete and demonstrate (Days 11--15)

### Day 11: Weekly recurrence

-   Implement recurrence request validation and local-date expansion.
-   Implement DST resolution policy.
-   Lock member and court resources deterministically to avoid
    deadlocks.
-   Create series and all occurrences in one transaction.
-   Add all-or-nothing rollback and cap/conflict tests.

### Day 12: Staff utilization

-   Implement staff-only weekly utilization endpoint.
-   Calculate local week boundaries and convert to UTC.
-   Aggregate booked/open minutes per court and venue.
-   Exclude cancelled bookings; report live holds separately.
-   Test zero-open-time and week-boundary cases.

### Day 13: API completeness and security

-   Complete read/list endpoints required for demo.
-   Add object-level authorization tests.
-   Add rate limits and request-size/date-range bounds where
    appropriate.
-   Ensure stable error envelopes and OpenAPI examples.
-   Review audit events and structured logging.

### Day 14: Delivery engineering

-   Finish Docker Compose API/database/worker setup.
-   Verify one-command startup, migrations, seed data, and health
    checks.
-   Finish CI: PostgreSQL service, pytest, Ruff, mypy, migration check.
-   Finish README and LIMITATIONS.md.
-   Run clean-clone verification.

### Day 15: Walkthrough and change-on-the-spot rehearsal

-   Prepare deterministic seed data and demo script.
-   Demonstrate competing holds, successful confirm, timed-out confirm
    retry, expiry, cancellation cutoff, recurring rollback, pricing, and
    utilization.
-   Practice a small live change (e.g. hold TTL configuration or a
    pricing window) with test update and migration/config explanation.
-   Review every modified line and be ready to explain
    transaction/constraint behavior.

**Week 3 exit:** reproducible local run, CI green, docs complete, demo
rehearsed, known limitations disclosed.

## Test strategy by milestone

-   Unit: pricing selection, refund boundary, recurrence date expansion,
    timezone resolution, validation.
-   Integration: API + PostgreSQL constraints, transactions, migrations,
    auth.
-   Concurrency: independent connections racing on same court and member
    cap.
-   Fault injection: raise between writes and assert rollback.
-   Retry: simulate lost response after commit and retry same confirm.
-   Worker: run expiry repeatedly and while worker is stopped.
-   End-to-end: Docker Compose startup and representative member/staff
    workflows.

## Definition of release candidate

-   All P0 stories accepted.
-   Four fixed endpoints match contract.
-   PostgreSQL tests prove overlap, idempotency, and rollback
    guarantees.
-   No unreviewed requirement assumptions.
-   `ruff check`, `ruff format --check`, `mypy`, and `pytest` pass.
-   `docker compose up --build` works from clean checkout.
-   README, DESIGN.md, API.md, PRD.md, USER_STORIES.md, ROADMAP.md, and
    LIMITATIONS.md are current.
-   Live walkthrough completed without relying on undocumented manual
    database edits.
