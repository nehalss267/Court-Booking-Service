# API Contract

## Court Booking Backend

**Base path:** `/`\
**Versioning:** V1 is unversioned for the fixed test contract. A
production rollout should introduce `/v1` before public clients depend
on it.\
**Content type:** `application/json`\
**Authentication:** `Authorization: Bearer <token>` except health
endpoints. In local/CI mode (`AUTH_REQUIRED=false`, the default) a stable
development member is used when no valid token is supplied; production
must set `AUTH_REQUIRED=true`, where missing/invalid tokens return `401`.\
**Time format:** RFC 3339 / ISO-8601 with offset. API responses
normalize instants to UTC (`Z`). Venue-local recurrence fields include
an IANA time-zone name.

## 1. Common conventions

### Identity and authorization

-   Member ID is derived from the authenticated principal. Clients must
    not submit `member_id` to claim ownership.
-   Staff-only routes require `staff` role.
-   A member may read or mutate only their own holds/bookings.
-   IDs are UUIDs.

### Interval semantics

All booking intervals are half-open: `[start_at, end_at)`. `start_at`
must be strictly before `end_at`. Adjacent intervals are allowed; any
positive overlap is rejected.

### Idempotency

-   `POST /holds` accepts `Idempotency-Key` (opaque client-generated
    value, scoped to member and endpoint). It is honored when present;
    when absent a new hold is created.
-   Confirm is naturally idempotent by `hold_id`: one hold can produce
    at most one booking.
-   Cancel is naturally idempotent by booking ID: repeated calls return
    the persisted cancellation result.
-   Reusing a create-hold idempotency key with a different normalized
    payload returns `409 IDEMPOTENCY_KEY_REUSED`.
-   Store idempotency records in the same transaction as the resulting
    resource.

### Error envelope

``` json
{
  "error": {
    "code": "SLOT_UNAVAILABLE",
    "message": "The requested court interval is no longer available.",
    "details": {},
    "request_id": "req_..."
  }
}
```

Common status codes: - `400` malformed request / invalid interval. -
`401` missing or invalid authentication. - `403` authenticated but not
authorized. - `404` resource absent or not visible to caller. - `409`
conflict, expired hold, booking cap, or idempotency mismatch. - `422`
structurally valid JSON that violates field/business validation. - `429`
rate/hold limit exceeded. - `500` unexpected server error; no partial
transaction state is committed.

## 2. Fixed contract endpoints

## POST `/holds`

Create a temporary reservation.

**Headers**

``` http
Authorization: Bearer <token>
Idempotency-Key: 4cbf...
Content-Type: application/json
```

**Request**

``` json
{
  "court_id": "9cbb3c2a-95d8-4c7d-8e5d-8e7f5b8f2e01",
  "start_at": "2027-01-12T10:00:00+05:30",
  "end_at": "2027-01-12T11:00:00+05:30"
}
```

**201 Created**

``` json
{
  "id": "2ab70d42-7e48-4a48-b2b8-f3f07b34e9b0",
  "status": "active",
  "court_id": "9cbb3c2a-95d8-4c7d-8e5d-8e7f5b8f2e01",
  "start_at": "2027-01-12T04:30:00Z",
  "end_at": "2027-01-12T05:30:00Z",
  "expires_at": "2027-01-12T04:35:00Z",
  "price_quote": {
    "amount_minor": 50000,
    "currency": "INR",
    "pricing_band": "off_peak"
  }
}
```

**Rules** - TTL defaults to five minutes and is server-controlled. -
`amount_minor = hourly_minor_units * duration_minutes // 60`; durations
need not be whole hours. - A successful live hold blocks overlapping
holds/bookings on that court. -
Availability reads do not guarantee a later hold will succeed. - Expired
holds do not block, even if their status has not yet been changed by the
cleanup worker. - A member may have at most three live holds
(assumption). - Price quote is calculated from venue-local pricing
configuration and is retained for the hold lifetime.

**Errors** - `404 COURT_NOT_FOUND` - `409 SLOT_UNAVAILABLE` -
`409 IDEMPOTENCY_KEY_REUSED` - `409 BOOKING_LIMIT_REACHED` only if
product policy later counts holds; V1 uses
`429 ACTIVE_HOLD_LIMIT_REACHED` for hold cap. - `422 INVALID_INTERVAL`,
`422 OUTSIDE_BOOKING_HORIZON`, `422 OUTSIDE_OPERATING_HOURS`,
`422 CROSSES_PRICING_BAND` - `429 ACTIVE_HOLD_LIMIT_REACHED`

## POST `/holds/{id}/confirm`

Convert a live hold into one confirmed booking.

**Request**

``` json
{}
```

**200 OK** (first confirmation and all successful retries)

``` json
{
  "booking": {
    "id": "c6f52b11-5a18-4fd1-9ec5-6cde2d50ab12",
    "status": "confirmed",
    "court_id": "9cbb3c2a-95d8-4c7d-8e5d-8e7f5b8f2e01",
    "start_at": "2027-01-12T04:30:00Z",
    "end_at": "2027-01-12T05:30:00Z",
    "amount_minor": 50000,
    "currency": "INR",
    "pricing_band": "off_peak"
  },
  "hold": {
    "id": "2ab70d42-7e48-4a48-b2b8-f3f07b34e9b0",
    "status": "confirmed",
    "expires_at": "2027-01-12T04:35:00Z"
  }
}
```

**Rules** - The authenticated member must own the hold, unless staff
authorization is explicitly implemented. - If the hold is already
confirmed, return the same booking. - If `expires_at <= database_now`,
return `409 HOLD_EXPIRED`. - Confirmation and booking creation are one
transaction. - The member's active future booking count is checked under
a member-level lock/serialization strategy. - If the member cap is
reached, return `409 ACTIVE_BOOKING_LIMIT_REACHED`; hold remains active
until expiry unless the implementation explicitly releases it. V1 leaves
it active so the member can retry after cancelling another booking,
provided it has not expired.

**Errors** - `404 HOLD_NOT_FOUND` - `409 HOLD_EXPIRED` -
`409 HOLD_NOT_ACTIVE` - `409 ACTIVE_BOOKING_LIMIT_REACHED` -
`403 NOT_HOLD_OWNER`

## POST `/bookings/{id}/cancel`

Cancel a confirmed booking and persist the refund outcome.

**Request**

``` json
{
  "reason": "Schedule changed"
}
```

`reason` is optional, max 500 characters.

**200 OK**

``` json
{
  "id": "c6f52b11-5a18-4fd1-9ec5-6cde2d50ab12",
  "status": "cancelled",
  "cancelled_at": "2027-01-10T04:30:00Z",
  "refund": {
    "outcome": "full",
    "amount_minor": 50000,
    "currency": "INR",
    "policy": "at_least_24_hours"
  }
}
```

**Rules** - Full refund if cancellation timestamp is at or before
`start_at - 24 hours`. - No refund if cancellation is later than that
cutoff. - Repeated cancellation returns the original persisted result
and timestamp. - A cancelled booking no longer blocks the slot. - The
first cancellation transition is atomic with the refund outcome/audit
event. - V1 does not call a payment processor.

**Errors** - `404 BOOKING_NOT_FOUND` - `403 NOT_BOOKING_OWNER` -
`409 BOOKING_NOT_CANCELLABLE` for non-confirmed states.

## GET `/courts/{id}/availability`

Return availability and occupied intervals for a court in a requested
window.

**Query parameters** - `from` required RFC3339 timestamp. - `to`
required RFC3339 timestamp. - Optional `slot_minutes` to request a
generated slot grid (default 60). - Optional `include_prices` boolean
(default true).

**Example**
`GET /courts/{id}/availability?from=2027-01-12T00:00:00%2B05:30&to=2027-01-13T00:00:00%2B05:30&slot_minutes=60`

**200 OK**

``` json
{
  "court_id": "9cbb3c2a-95d8-4c7d-8e5d-8e7f5b8f2e01",
  "venue_id": "a9c6d64e-cd11-4c2a-9f6d-0f2d4d9f0c88",
  "timezone": "Asia/Kolkata",
  "from": "2027-01-11T18:30:00Z",
  "to": "2027-01-12T18:30:00Z",
  "availability_is_advisory": true,
  "slots": [
    {
      "start_at": "2027-01-12T04:30:00Z",
      "end_at": "2027-01-12T05:30:00Z",
      "available": true,
      "price_quote": {
        "amount_minor": 50000,
        "currency": "INR",
        "pricing_band": "off_peak"
      }
    }
  ],
  "occupied_intervals": [
    {
      "start_at": "2027-01-12T06:30:00Z",
      "end_at": "2027-01-12T07:30:00Z",
      "kind": "booking"
    }
  ]
}
```

**Rules** - `from < to`; maximum query span is configurable (assumption:
31 days). - Excludes expired holds even if not yet physically cleaned
up. - Includes active holds as occupied to avoid misleading members. -
Cancelled bookings are excluded. - This endpoint is informational; only
`POST /holds` claims a slot.

## 3. Additional endpoints (recommended)

  -----------------------------------------------------------------------------------
  Method                  Path                                Purpose
  ----------------------- ----------------------------------- -----------------------
  GET                     `/venues`                           Browse active venues

  GET                     `/venues/{id}`                      Venue details, time
                                                              zone, operating hours

  GET                     `/courts`                           List courts with venue
                                                              filters

  GET                     `/courts/{id}`                      Court details

  POST                    `/recurring-bookings`               Create weekly series
                                                              atomically

  GET                     `/recurring-bookings/{id}`          Retrieve series and
                                                              occurrences

  POST                    `/recurring-bookings/{id}/cancel`   Cancel future
                                                              occurrences/series per
                                                              policy

  GET                     `/bookings`                         List caller's bookings

  GET                     `/bookings/{id}`                    Retrieve booking

  GET                     `/staff/venues/{id}/utilization`    Staff weekly
                                                              utilization

  GET                     `/health/live`                      Process liveness

  GET                     `/health/ready`                     Database readiness
  -----------------------------------------------------------------------------------

### POST `/recurring-bookings`

**Request**

``` json
{
  "court_id": "9cbb3c2a-95d8-4c7d-8e5d-8e7f5b8f2e01",
  "weekday": 2,
  "local_start_time": "18:00:00",
  "duration_minutes": 60,
  "timezone": "Asia/Kolkata",
  "first_date": "2027-01-05",
  "occurrence_count": 8
}
```

`weekday` uses ISO numbering: Monday=1 through Sunday=7. Exactly one of
`occurrence_count` or `until_date` is required.

**201 Created**

``` json
{
  "series_id": "b7a2a9f3-3f75-4d93-8f6a-29bffbfe25a4",
  "status": "active",
  "created_occurrences": 8,
  "occurrences": [
    {
      "booking_id": "c6f52b11-5a18-4fd1-9ec5-6cde2d50ab12",
      "start_at": "2027-01-05T12:30:00Z",
      "end_at": "2027-01-05T13:30:00Z",
      "status": "confirmed"
    }
  ]
}
```

**Rules** - All occurrences are created in one transaction; any conflict
rejects the whole request. - The three-active-future-booking cap applies
to the number of occurrences created. - Weekly wall-clock time is
interpreted in venue time zone. - Nonexistent local times due to DST are
rejected. Ambiguous times choose earlier offset. - The request is capped
at 12 occurrences in V1.

### GET `/staff/venues/{venue_id}/utilization`

**Query:** `week_start=2027-01-04` (Monday, venue-local date).

**Response**

``` json
{
  "venue_id": "a9c6d64e-cd11-4c2a-9f6d-0f2d4d9f0c88",
  "week_start": "2027-01-04",
  "timezone": "Asia/Kolkata",
  "utilization_basis": "configured_open_minutes",
  "total_open_minutes": 3360,
  "booked_minutes": 1260,
  "utilization_percent": 37.5,
  "active_hold_minutes": 120,
  "courts": [
    {
      "court_id": "9cbb3c2a-95d8-4c7d-8e5d-8e7f5b8f2e01",
      "total_open_minutes": 1680,
      "booked_minutes": 720,
      "utilization_percent": 42.86
    }
  ]
}
```

## 4. Data model summary

-   `venues`: id, name, timezone, currency, active.
-   `courts`: id, venue_id, name, active.
-   `court_opening_hours`: court_id, weekday, opens_local, closes_local.
-   `pricing_windows`: venue_id, weekday, start_local, end_local, band,
    amount_minor_per_hour.
-   `reservations`: one capacity-owning table for both resource views.
    Columns: id, member_id, court_id, kind (`hold`/`booking`), state,
    start_at, end_at, expires_at, quote_amount_minor, currency,
    pricing_band, source_hold_id (unique nullable), series_id nullable,
    cancelled_at, cancel_reason, refund_outcome, refund_amount_minor,
    idempotency_key, request_hash, created_at, updated_at. A partial GiST
    exclusion constraint covers active holds and confirmed bookings.
    `GET`/`POST` hold and booking payloads are projections of rows with
    `kind=hold` and `kind=booking` respectively.
-   `recurring_series`: id, member_id, court_id, weekday,
    local_start_time, duration_minutes, timezone, start_date,
    end_date/count, status.
-   `idempotency_records`: member_id, endpoint, key, request_hash,
    resource_id, response_json, created_at.
-   `audit_events`: id, actor_id, entity_type, entity_id, action,
    occurred_at, metadata.

## 5. Contract notes

-   Do not expose SQL/database exception text to clients.
-   Return stable error codes; tests should assert codes and status
    rather than prose.
-   Monetary values are integer minor units; never use floating-point
    arithmetic for money.
-   `GET availability` must not be implemented as a guarantee or
    reservation.
-   OpenAPI generated by FastAPI should match these examples and include
    response schemas.
