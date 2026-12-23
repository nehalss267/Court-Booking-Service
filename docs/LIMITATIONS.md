# Limitations and Failure Modes

## Court Booking Backend

This document describes what the system does not guarantee, how it can
still fail, and what mitigations are required. It is intentionally
candid; passing the MVP test suite does not make the service
failure-proof.

## 1. Availability is a snapshot

`GET /courts/{id}/availability` can become stale immediately after it
returns. Another member may hold the interval before the first member
submits `POST /holds`.

**Mitigation:** Treat hold creation as authoritative; return a stable
conflict response and refresh availability in the client.

## 2. Database availability and durability

PostgreSQL is the source of truth. If it is unavailable, booking
mutations and authoritative availability reads cannot be guaranteed. A
database crash, storage failure, operator error, or corrupt backup can
cause downtime or data loss depending on deployment configuration.

**Mitigation:** Production requires managed/durable storage, automated
backups, point-in-time recovery where available, restore drills,
monitoring, and documented RPO/RTO. Docker Compose is a development
environment, not a production HA design.

## 3. Concurrency guarantees depend on every write path

The no-double-booking guarantee is only as strong as the database
constraints and transaction/locking discipline. A future admin script,
direct SQL operation, or new endpoint that bypasses the shared
reservation invariant can reintroduce overlaps.

**Mitigation:** Use a unified capacity-owning reservations table and
exclusion constraint where possible. Restrict database write
permissions, centralize mutation services, and test all mutation paths
with concurrent connections. Review schema changes carefully.

## 4. Expiry worker delays

The expiry worker may be stopped, delayed, or repeatedly failing.
Persisted hold status may therefore remain `active` after `expires_at`.

**Mitigation:** All request paths must compare `expires_at` to database
time and ignore/transition expired holds. Correctness must never rely on
worker punctuality. Delayed cleanup can still increase table bloat and
operational noise.

## 5. Clock and time-zone complexity

Application clocks may differ. Venue time zones can change politically,
and daylight-saving rules can change. Local times can be ambiguous or
nonexistent around DST transitions.

**Mitigation:** Use database time for expiry, UTC instants for stored
intervals, IANA zone names for venue-local recurrence, and explicit DST
policy. Re-test when timezone database versions change. Existing
confirmed occurrences remain fixed instants if venue settings later
change.

## 6. Recurring series are not a promise of future availability forever

V1 creates a bounded number of concrete occurrences (maximum 12) and
applies all-or-nothing conflict handling. A future venue closure or
operational change does not automatically rewrite the series.

**Mitigation:** Keep series bounded, expose each occurrence, and provide
a cancellation workflow. A future version may support rolling
generation, exception dates, and notifications.

## 7. Refund is a recorded policy outcome, not money movement

The MVP persists `full` or `none` and the calculated amount. It does not
communicate with a payment provider, verify settlement, handle
chargebacks, or guarantee that money reaches a member.

**Mitigation:** If real payments are introduced, use a payment ledger,
provider idempotency keys, an outbox, reconciliation jobs, and clear
pending/failed refund states. Do not make network calls inside the
booking transaction.

## 8. Pricing scope is intentionally limited

V1 rejects bookings crossing peak/off-peak boundaries and assumes a
defined duration granularity. It does not handle taxes, discounts,
coupons, surge pricing, negotiated rates, or currency conversion.

**Mitigation:** Confirm these rules with the club before launch. Store
integer minor units and snapshot the price. Introduce explicit line
items if split pricing is later required.

## 9. Member cap semantics may not match club policy

V1 counts future confirmed booking occurrences across the club and
separately caps live holds. A client may expect holds or an entire
recurring series to count differently.

**Mitigation:** Obtain explicit approval of the counting rule. Keep the
rule centralized and test concurrent confirmation/recurrence operations.

## 10. Staff utilization depends on operating-hour configuration

If court opening hours are incomplete or inaccurate, utilization
percentages will be misleading. Calendar-time denominator is not
equivalent to actual available operating time.

**Mitigation:** Configure and validate opening hours, maintenance
closures, and venue holidays. Return the denominator basis in the API
response.

## 11. Authentication and identity integration

The MVP assumes a trusted bearer-token identity and member mapping. A
weak or misconfigured identity provider, token leakage, authorization
bug, or incorrect role assignment can expose member data or permit
unauthorized cancellation/report access.

**Mitigation:** Validate issuer/audience/signature/expiry, use
short-lived tokens, protect secrets, test object ownership, audit staff
access, and perform security review before production.

## 12. Denial of service and hold hoarding

Even with a live-hold cap, malicious or automated users can create
repeated holds, consume database connections, or probe availability.

**Mitigation:** Apply per-member/IP rate limits, maximum query ranges,
request timeouts, database pool limits, monitoring, and abuse controls.
CAPTCHA or stronger bot protection may be needed for public
unauthenticated discovery.

## 13. Single-region / single-database architecture

The MVP has no multi-region active-active write design. Network
partitions and regional outages can make the service unavailable. Do not
deploy multiple independent writable databases without a global
reservation consistency design.

**Mitigation:** Start with one authoritative PostgreSQL primary and
tested failover. Multi-region writes require a separate architecture
review.

## 14. Notifications are out of scope

Members may not receive reminders or confirmation messages unless a
notification integration is added. Email/SMS delivery is not guaranteed
by this backend.

**Mitigation:** Add an outbox and asynchronous notification provider
integration, with retries and delivery status.

## 15. Observability is not automatic

Logs alone may not reveal slow queries, deadlocks, lock contention,
expiry lag, or rising conflict rates.

**Mitigation:** Add metrics for hold creation conflicts, confirm
retries, expired-hold lag, transaction duration, database pool
saturation, worker heartbeat, and utilization query latency. Alert on
sustained failures.

## 16. Test limitations

Tests can prove behavior for modeled scenarios but cannot prove the
absence of every production race, infrastructure fault, or unmodeled
write path. SQLite-based tests do not validate PostgreSQL-specific
constraints or locking behavior.

**Mitigation:** Run concurrency/integration tests against PostgreSQL 15
in CI; add stress tests and production monitoring. Keep a manual
failure-mode review in release checklists.

## 17. Data retention and privacy

The MVP's audit retention, account deletion, export, and privacy policy
are not fully specified.

**Mitigation:** Define retention with the club, minimize personal data,
avoid sensitive data in logs, and implement applicable privacy/legal
requirements before production.

## 18. Operational deployment

`docker compose up` is a local development acceptance requirement, not a
production deployment strategy. It does not by itself provide TLS
termination, secrets management, horizontal scaling policy, backup
automation, or orchestration.

**Mitigation:** Use a production deployment platform with managed
secrets, TLS, monitoring, backups, controlled migrations, and a rollback
plan.

## 19. Development auth fallback and minute rounding

`AUTH_REQUIRED=false` (the Docker/CI default) accepts a stable development
member when no valid JWT is supplied. This is intentional for the fixed
contract walkthrough but is not an identity system; leaving it enabled in
a public deployment would let anyone act as that member. Minute-based
pricing uses integer floor division (`rate * minutes // 60`), so very
short intervals can round to zero minor units.

**Mitigation:** Set `AUTH_REQUIRED=true` and configure `JWT_SECRET` in any
shared environment. Require a minimum billable duration or a minimum
charge if the club disallows zero-value bookings.
