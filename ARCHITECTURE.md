# Tomato Live — Architecture

## Scope and deployment

A single Python 3.12 / FastAPI deployable supplies the REST API, an independent
asynchronous dispatch worker, SQLite WAL storage, SSE tracking, and order
support. The assignment permits one deployable with separate modules. The
current evaluation URL is hosted on a single free Render Docker instance.
This is an evaluation implementation, not a production-scale, highly available
50,000-orders-per-day deployment.

## Component diagram

```mermaid
flowchart LR
    C[Customer / restaurant / rider / admin] --> A[FastAPI REST API]
    P[Mock payment provider] -->|Signed webhook| A
    A --> J[JWT and role checks + validation]
    J --> O[Order state machine]
    J --> L[Location ingestion]
    J --> S[Support tool router]
    O -->|READY: enqueue only| Q[(Durable dispatch jobs)]
    Q --> W[Independent async dispatch worker]
    L --> G[(SQLite R-tree)]
    G --> W
    O --> D[(SQLite WAL tables)]
    W --> D
    S -->|Authorized order lookup and delay classification| D
    D --> E[(Tracking event log)]
    E --> T[SSE gateway]
    T --> C
```

The HTTP handler never runs dispatch inline. It records a ready order and its
queue job in the same transaction, then returns. A lifespan-managed task
independently polls due jobs and processes short transactions of at most eight
jobs. The SQLite file contains the queue, business records and event log, with
one writer and six pooled read-only connections. The synchronous HTTP pool
defaults to eight threads. Each mutation takes the writer lock and uses
`BEGIN IMMEDIATE`; readers use WAL snapshots and do not share a connection
concurrently.

## Data model

```mermaid
erDiagram
    ACTORS ||--o{ ORDERS : "customer / restaurant"
    ACTORS o|--o{ ORDERS : "assigned rider"
    ACTORS ||--o| RIDER_GEO : "current indexed point"
    ORDERS ||--o{ OFFERS : "offer history"
    ACTORS ||--o{ OFFERS : "offered to rider"
    ORDERS ||--o| DISPATCH_JOBS : "queued work"
    ORDERS ||--o{ PAYMENT_EVENTS : "signed event receipts"
    ORDERS ||--o{ TRACKING_EVENTS : "ordered tracking events"
```

| Table | Key fields and constraints |
|---|---|
| actors | UUID id, role, capacity, lat, lng, last_ping; role/capacity checks; index on role and last_ping |
| rider_geo | R*Tree virtual table keyed by actor SQLite rowid; stores point bounding boxes for spatial search |
| orders | UUID id, customer_id, restaurant_id, optional rider_id, state, total, paid, pickup/dropoff coordinates, items_json, idem_key, request_hash, timestamps; unique (customer_id, idem_key); index (rider_id, status) |
| offers | UUID id, order_id, rider_id, state, created_at, expires_at; partial unique indexes for a pending offer and accepted offer per order; rider/state/expiry and history indexes |
| dispatch_jobs | order_id primary key, due_at; index on due_at |
| payment_events | provider event id primary key, order_id, payload_hash, received_at |
| tracking_events | increasing seq primary key, order_id, kind, JSON payload, created_at; index (order_id, seq) |

The R*Tree row is associated with a rider's actor rowid by application logic,
not a foreign-key constraint on the virtual table. Actor roles and order
ownership are checked against stored records.

## Order lifecycle, payment, and dispatch

```mermaid
flowchart LR
    P[PLACED] -->|Payment succeeded + restaurant accepts| A[ACCEPTED]
    A --> R[READY]
    R -->|Assigned rider picks up| K[PICKED_UP]
    K --> D[DELIVERED]
    P --> C[CANCELLED]
    A --> C
    R -->|Restaurant/admin only| C
```

- Creation requires an Idempotency-Key. The per-customer unique key plus a
  normalized payload hash makes identical retries return the same order and
  conflicting payloads return 409.
- Payments verify the HMAC of the exact raw body and timestamp, compare the
  signature in constant time, reject stale signatures, validate the total,
  and record the unique provider event ID. Replayed IDs return 409 with no
  repeated mutation. Restaurant acceptance is gated on paid status.
- The dispatcher searches within the configured radius using R*Tree bounds
  and exact Haversine distance. It excludes riders silent for 60 seconds,
  counts unexpired pending reservations plus active assigned orders against
  capacity, and selects the nearest eligible rider not yet tried.
- A pending offer expires after 30 seconds. The worker expires it and tries
  a different available rider; previously tried riders can be reconsidered
  after a cooldown. Unavailable jobs are scheduled for retry.
- An acceptance transaction validates actor/offer ownership, deadline,
  unassigned READY status, rider freshness, and capacity before conditionally
  assigning one rider. It accepts the offer, removes the queue job and
  records a tracking event atomically. Two concurrent accepts cannot both
  create assignments. A late accept returns 409, even before a worker
  processes the expired offer. Repeating an already-successful accept by the
  same rider is idempotent. Earlier reservations in a dispatch batch are
  visible to later jobs.
- A READY order remains READY after assignment until PICKED_UP. Only the
  appropriate restaurant/rider or administrator can move it forward;
  cancellation is permitted only by the specified roles before pickup.

## Tracking and support

Each ping updates the rider's latest location and freshness plus any relevant
active-order tracking events. Five-second pings are expected. Customers
authorize their order subscription; SSE yields a snapshot and subsequent
events with increasing sequence IDs, replay from Last-Event-ID, and heartbeat
comments. ETA uses Haversine distance with a 1.25 road-distance factor and
configurable 25 km/h average speed. It is not routing or traffic data.
An offline rider produces an unavailable live ETA.

`POST /api/support/ask` uses the `get_order_data` and `classify_delay` tools
from app/support.py. The data lookup enforces order ownership. The default
intent routing and answer rendering are deterministic; if an external
OpenAI-compatible model is configured it chooses a whitelisted tool, not an
order status or arbitrary arguments. An optional external provider has not
been verified live. Delay categories represent observed state, not invented
causes.

## Design trade-offs and operational limits

| Choice | Reason | Limitation / next step |
|---|---|---|
| Single SQLite WAL instance | Small deployment, transactional constraints, easy setup | Serial writer; migrate to PostgreSQL row-level transactions for distributed scale |
| R*Tree + Haversine | Indexed local proximity, no geo service to provision | Straight-line distance; use PostGIS or Redis GEO with TTL and routing data at scale |
| Database-backed dispatch queue | READY and queue insertion share a transaction; due jobs survive process restart on persistent storage | Polling and one worker; add durable broker, consumer idempotency, observability |
| Pooled reads and bounded worker threads | Lower contention and CPU overhead on small instances | One process; load-test additional services before growing fleet |
| SSE with persisted events | Simple one-way tracking, reconnect/replay | Polling creates read load; introduce pub/sub fanout and event retention |
| Signed mock payment | Demonstrates authentication, replay prevention, payment gating | Not real payment processing or refunds |
| Per-token rate limit | Basic abuse control, no extra infrastructure | Process-local fixed window; a production limiter would use shared state |
| Free Render hosting | Zero-cost evaluation deployment | Cold starts, ephemeral local storage, limited CPU; not always-on or durable across redeploys |
| Deterministic support + optional model | Grounded data, no required paid model key | Optional provider integration requires live validation |
| Capacity 2 | Supports two concurrent assignments | No route-optimized batching, surge-aware matching or automatic reassignment of an already accepted offline rider |

See README.md for setup, endpoint contract, test actor access, and AI usage.
See TEST_RESULTS.md for measured results and WALKTHROUGH.md for explanations.
The latest live runs completed 300/300 deliveries with zero duplicate
assignments, capacity violations or rider failures in 122.28s and 123.33s;
both slightly exceeded the 120-second benchmark. Live SSE passed.
