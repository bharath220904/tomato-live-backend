# Tomato Live — order dispatch and live tracking

Backend submission for Software Engineer (Backend), Round 2. FastAPI, Python 3.12, SQLite WAL with R*Tree geographic indexing, a durable dispatch queue, JWT authentication, signed payment webhooks, SSE, and grounded order-support tools.

## Live evaluation links

- Backend: https://tomato-live-backend-0ymn.onrender.com
- Swagger/OpenAPI: https://tomato-live-backend-0ymn.onrender.com/docs
- Health: https://tomato-live-backend-0ymn.onrender.com/health
- Optional visual dashboard: https://tomato-live-backend-0ymn.onrender.com/dashboard

See [ARCHITECTURE.md](ARCHITECTURE.md) for the dedicated architecture diagram,
data model, concurrency invariants and trade-offs.

## Architecture

```mermaid
flowchart LR
    C[Customer / Restaurant / Rider] --> API[FastAPI + JWT]
    API --> DB[(SQLite WAL)]
    API --> Q[(Dispatch jobs)]
    Rider[Rider location pings] --> API
    API --> GEO[(R*Tree index)]
    Q --> W[Asynchronous dispatch worker]
    GEO --> W
    W --> DB
    DB --> E[(Tracking event log)]
    E --> SSE[SSE gateway]
    SSE --> C
    P[Mock payment provider] --> API
    API --> S[Support tool router]
    S --> DB
```

HTTP READY transitions atomically write a dispatch job, then return. The independent async worker polls due jobs in small batches of up to eight; each job can create at most one pending offer and schedules its expiration. All reservations created earlier in a batch are visible to subsequent jobs in the same transaction. On acceptance, the same database transaction checks order state, expiry, ownership, freshness and capacity, assigns the rider, records the accepted offer and removes the job. The partial unique indexes guard against duplicate active/accepted offers.

### Why SQLite for this single-deployable evaluation?

SQLite WAL permits concurrent readers with a short serialized write transaction. The application reuses a single writer behind a process lock and a bounded pool of six read-only connections. Requests wait for the writer without opening many competing SQLite connections. Every mutation still uses BEGIN IMMEDIATE; offer selection filters capacity with indexed SQL counts before distance ranking. The HTTP worker pool defaults to eight threads (HTTP_WORKER_THREADS, range 1–64), limiting contention on small instances. JWT signatures are validated before the handler; the handler resolves the actor in the database within its own worker. Offer polling reuses a single reader connection for identity resolution and the offer query. Direct ASGI rate limiting and reusing the event snapshot as the response reduce overhead without changing the API. SQLite R*Tree narrows the candidate set geographically; exact Haversine distance ranks it. One rider's location is overwritten (not appended for every ping), while relevant order tracking events are appended. The indexed timestamp determines availability at query time, so silence for 60 seconds immediately excludes the rider at the next query. The queue and event log are durable when the database is stored on a persistent disk.

This is a single-instance design, not a horizontally distributed production architecture. For a city-wide fleet deployment, move order/offer transactions to PostgreSQL, use Redis GEO and TTL for locations, a durable broker with backpressure, and pub/sub for tracking fanout; archive tracking events. This implementation prioritizes correctness and the supplied benchmark over distributed infrastructure.

## Quick start on Windows (PowerShell)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:JWT_SECRET = (py -3.12 -c "import secrets; print(secrets.token_hex(32))")
$env:WEBHOOK_SECRET = "whsec_aiopen_r2_test"
$env:ENABLE_EVAL = "true"
$env:DATABASE_PATH = "./data/tomato.db"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open http://127.0.0.1:8000/docs and http://127.0.0.1:8000/health. The environment variables apply to the current terminal. Never commit your real JWT secret or private provider key. The webhook secret above is the required **public evaluation fixture**, not a production secret.

Linux/macOS:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export JWT_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export WEBHOOK_SECRET=whsec_aiopen_r2_test
export ENABLE_EVAL=true
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Docker: copy .env.example to .env, replace JWT_SECRET, then run `docker compose up --build`. The named volume persists database state.

## API contract

All protected endpoints use `Authorization: Bearer <token>`. Errors share `{"error":{"code":"...","message":"..."}}` with optional details. IDs are UUID strings. Orders expose id, status and numeric total, plus related fields.

| Method and path | Role / credential | Purpose |
|---|---|---|
| POST /api/eval/actors | Enabled by ENABLE_EVAL=true | Mint evaluation actors and JWTs |
| POST /api/orders | Customer, Idempotency-Key header | Create order |
| GET /api/orders/{id} | Owner customer, restaurant, assigned rider, admin | Current snapshot |
| POST /api/orders/{id}/status | Owner and transition role | Move state |
| POST /api/riders/{id}/location | That rider or admin | Upsert current lat/lng |
| GET /api/riders/{id}/offers | That rider or admin | Non-expired pending offers |
| POST /api/riders/{id}/offers/{offerId}/accept | That rider or admin | Atomic assignment |
| GET /api/riders/{id} | That rider or admin | Current location/online status |
| GET /api/orders/{id}/track | Order participant or admin | SSE tracking |
| POST /api/payments/webhook | HMAC signature | Payment succeeded event |
| POST /api/support/ask | Authorized order participant | Grounded support answer |
| POST /api/admin/actors | Admin | Provision actors |
| GET /api/admin/delays | Admin | Classify active order delay reasons |
| GET /docs | Public | Swagger/OpenAPI |
| GET /health | Public | DB and worker health |

### Evaluation actors

```json
{"riders":2,"restaurants":1,"customers":1,"near":{"lat":13.05,"lng":80.23},"rider_capacity":2}
```

Response includes riders (id/token/capacity), restaurants and customers (id/token). Created actors receive the supplied near coordinates; riders start online and must continue pinging. Evaluation hook is disabled by default; explicitly enable it for judging. In production, disable this hook, replace fixture secret, and bootstrap an administrator on the trusted server using `python -m scripts.create_admin`.

### Test logins / evaluator credentials

This API uses 24-hour actor JWTs, not shared usernames/passwords or
hard-coded login tokens. With evaluation mode enabled, create fresh
customer, restaurant and rider test identities using the documented endpoint.
The response supplies each actor's id and bearer token. In Swagger, authorize
using the token belonging to the role being tested. In PowerShell:

```powershell
$base = "https://tomato-live-backend-0ymn.onrender.com"
$testActors = Invoke-RestMethod -Method Post -Uri "$base/api/eval/actors" -ContentType "application/json" -Body '{"riders":2,"restaurants":1,"customers":1,"near":{"lat":13.05,"lng":80.23},"rider_capacity":2}'
$customerHeaders = @{Authorization = "Bearer " + $testActors.customers[0].token}
$restaurantHeaders = @{Authorization = "Bearer " + $testActors.restaurants[0].token}
$riderHeaders = @{Authorization = "Bearer " + $testActors.riders[0].token}
```

No external login or personal account is required to use this evaluator hook.
For admin testing on a trusted local instance, set the local environment
variables and run `python -m scripts.create_admin` to generate an administrator
token. There is deliberately no public admin-token creation endpoint or
shared administrator login. Do not commit minted tokens.

### Create order

Customer bearer token, `Idempotency-Key: kitchen-test-001`.

```json
{"restaurant_id":"<restaurant-id>","total":250,"pickup":{"lat":13.05,"lng":80.23},"dropoff":{"lat":13.06,"lng":80.24},"items":[{"name":"meal","quantity":1}]}
```

Pickup/dropoff may be omitted for evaluation actors that have coordinates. Same key and same normalized request return the existing order (200); changed request with same key returns 409. Key scope is per customer. Monetary amounts use the same units in the order and payment (up to two decimal places).

### Signed mock payment

The exact raw bytes are signed: HMAC-SHA256(secret, ASCII timestamp + "." + raw JSON bytes). Header `X-Signature: t=<unix-seconds>,v1=<hex>`. Example body:

```json
{"id":"event-001","type":"payment.succeeded","data":{"order_id":"<id>","amount":250}}
```

Use `scripts/simulator.py` for correctly signed requests. The verification checks freshness (±300 seconds), constant-time signature comparison, actual order total and unique event ID. Replayed IDs return 409 without changing the order. A different valid event for an already paid order does not charge it a second time. A payment only marks it paid; restaurant ACCEPTED is then permitted.

### State machine and cancellation

PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED.
- ACCEPTED and READY: the order's restaurant (or admin). ACCEPTED requires payment.
- PICKED_UP and DELIVERED: the assigned rider (or admin).
- Customer can cancel PLACED/ACCEPTED; restaurant/admin can cancel until pickup. Cannot cancel after pickup, or transition terminal orders. Cancellation clears the dispatch job and pending offer; cancelled orders no longer occupy capacity. Refund processing is outside this mock-payment scope.
- Assigned order stays READY until actual pickup; assignment is represented by rider_id and an SSE assigned event.

### Dispatch and rider pings

```json
{"lat":13.051,"lng":80.231}
```

Send every five seconds. Default search radius 8 km. Queue worker picks the nearest eligible free rider; pending offers reserve capacity for 30 seconds. On expiration, the worker tries another available rider; prior riders are considered again after a cooldown if no new candidate exists. Accept at/after expiry returns 409, including if the worker has not yet processed the timeout. Repeating an already successful accept returns the same assignment, not a second assignment. Pending reservations plus active assignments cannot exceed rider capacity.

### Live SSE

```bash
curl -N -H "Authorization: Bearer CUSTOMER_TOKEN" http://localhost:8000/api/orders/ORDER_ID/track
```

The stream is text/event-stream, with standard SSE id and data fields. Fresh subscriptions immediately receive a snapshot, then messages of type status, payment, assigned, location or connectivity. Reconnect with Last-Event-ID to replay persisted events; heartbeat comments prevent idle connections, and offline changes are detected even without new pings. Use fetch streaming in browsers to add the bearer header. ETA uses straight-line Haversine distances adjusted by a 1.25 road factor at a configurable 25 km/h; before pickup it includes remaining distance to pickup and onward to dropoff. ETA is null without an online assigned rider and zero upon delivery. It is an estimate, not live traffic routing.

### Grounded support

```json
{"order_id":"<id>","question":"Why is my order late?"}
```

The tool router calls get_order_data (authorized database lookup) and classify_delay (observed state and freshness). It returns a factual answer, status, delay_reason, ETA and tool_calls trace. No guessed traffic or invented state. The default offline intent router works without an AI API key. Optionally set SUPPORT_LLM_URL (full OpenAI-compatible /chat/completions endpoint), SUPPORT_LLM_MODEL and SUPPORT_LLM_KEY to route via a model's function call. The model only selects a whitelisted tool; authoritative arguments/results and natural-language rendering are server controlled. Provider failures fall back to local intent routing. The optional provider receives the user's question; no order record is sent.

## Tests and simulator

```bash
python -m unittest discover -s tests -v
# Run against a separate, empty server with ENABLE_EVAL=true:
python -m scripts.sse_smoke --url http://localhost:8000
python -m scripts.simulator --url http://localhost:8000 --orders 200 --riders 100
python -m scripts.simulator --url http://localhost:8000 --orders 300 --riders 100
```

Use a fresh test database for each simulator run so previous evaluation actors do not receive offers. If you failed a run on Render, do not delete production data: use a separate test instance or a clean disposable evaluation deployment. Existing seeded riders can remain online for up to 60 seconds after a run. The simulator creates actors, posts signed payments, transitions orders, sends moving rider pings, concurrently accepts offers, delivers, and checks duplicate assignment and capacity violations. CI runs the integration test suite.

## Deploy and submit

- Create a **new public GitHub repository** after brief unlock. Push the folder contents, including Dockerfile, README and render.yaml (not .env or data).
- Render: connect GitHub and create a web service using Docker, or use the supplied Blueprint. The Docker command uses PORT from the host. The fixture webhook secret and enabled eval flag in render.yaml match the brief; JWT_SECRET is generated. Check /health and /docs. The Docker command disables routine request access logs to reduce logging overhead on small instances; application errors are still logged.
- **Recommended for reliable evaluation:** paid single-instance service with a persistent disk mounted at /app/data (set DATABASE_PATH=/app/data/tomato.db). A free service can sleep and lose SQLite data on restart. See https://render.com/docs/free and https://render.com/docs/disks. Do not use several replicas against separate SQLite files.
- Test the actual public URL with the smoke and simulator scripts before submitting. Keep the evaluator hook enabled until evaluation ends; disable afterwards.
- Submit the public GitHub repo URL and live base URL as requested by the form. Submission locks links; verify first.

## Implementation limits / bonuses

Rate limiting is implemented per token in fixed one-minute windows (600/minute, configurable, process-local). Capacity two permits two concurrent orders, but this is **not** route-optimized batching. Surge-aware matching is not implemented. The evaluation fixture is intentionally unsuitable for a public production deployment. Free-tier performance depends on available CPU and storage; local tests are not a guarantee of hosted throughput. The durable queue is polled, not an external message broker.

## Module map

- app/main.py: routes, lifecycle, authorization integration, SSE, rate limiting
- app/db.py: schema, R*Tree, indexes and transaction boundaries
- app/orders.py: idempotency, state machine, ownership
- app/dispatch.py: durable queue, nearest offer, reservation and atomic acceptance
- app/geo.py: location upsert, geographic search
- app/tracking.py: snapshots, event log and ETA
- app/payments.py: HMAC, timestamp, amount and replay checks
- app/security.py: JWT issuance and validation
- app/support.py: tool-driven order answers and delay classifier
- scripts/: admin bootstrap, live simulator and SSE smoke test
- tests/: integration and concurrency tests

## Optional visual dashboard

Open `http://127.0.0.1:8000/dashboard` after starting the server with ENABLE_EVAL=true. Click Run live demo to create evaluation actors, an order, sign the required mock payment, offer/accept, simulate rider movement, track the real SSE stream and deliver. The coordinate plot is schematic (not road navigation); the accelerated motion pings are for a short demonstration. All displayed order data comes from the backend. The public test fixture is used solely for the mock HMAC, via Web Crypto (localhost or HTTPS required). Dashboard is unavailable when evaluation mode is disabled. The mandatory API contract is unchanged.


## Feature status and observed verification

| Requirement | Implementation and evidence |
|---|---|
| M1 Auth and roles | JWT, database-backed actor lookup, role/ownership checks, validation and consistent errors; local regression tests pass |
| M2 State machine / idempotency | Transactional transitions and unique idempotency keys; local tests pass |
| M3 Locations / offline detection | SQLite R*Tree, latest-point upsert, 60-second freshness; local tests pass |
| M4 Dispatch | Durable asynchronous queue, nearest eligible rider, 30-second expiry, capacity reservation and atomic acceptance; two latest live 300-order runs delivered every order with zero duplicate assignments and capacity violations, but took 122.28s and 123.33s (target 120s) |
| M5 Tracking | SSE snapshot, status, assignment, location, ETA and delivery; live smoke test passed |
| M6 Payments | Signed mock webhook, timestamp/amount validation and idempotent replay rejection; local tests pass and live simulator exercised signed payments |
| M7 Support | Deterministic tool-backed answers and delay codes; local tests pass; optional external model tool selection is mocked in tests and not verified with a live provider |
| G1 Integration tests | 11 tests passed in local execution |
| G2 Simulator | Unchanged 300-order/100-rider simulator; both latest live runs delivered 300/300 |
| Bonus | Per-token rate limiting implemented and tested locally. Route-optimized batching and surge-aware matching are not implemented |

### AI usage log

AI tools are permitted in this round. This project was developed with
substantial ChatGPT assistance: generating and revising the initial FastAPI
modules, SQLite schema and dispatch logic; the tracking and support code;
the optional dashboard; integration tests and simulator; deployment
configuration and documentation; and diagnosing concurrency errors and
optimizing performance after failed live tests. ChatGPT also ran local test
suites and benchmarks in its own workspace.

The candidate operated the Windows/VS Code project, installed and applied
updates, ran terminal tests, created and pushed the GitHub repository,
configured and deployed the Render service, and performed the live smoke
and load tests. The candidate should independently review the implementation
and be able to explain every shipped line before certifying the submission.
Reported live results are from the candidate's terminal output; local
synthetic results are not presented as live benchmarks. The optional external
AI tool-routing feature was not exercised against a real provider in the
observed tests.

### Hosted evaluation availability

The free Render instance can suspend on inactivity and may take time to wake
up. Local SQLite data is ephemeral across instance replacement or redeploy.
The evaluation hook creates fresh test identities without depending on
previous state. Keep the service, repository and evaluation configuration
available through the required 31 January review period. This is not a
guarantee of continuous uptime; production reliability would require
always-on compute and persistent storage.
