# 20-minute code walkthrough — Tomato Live

Read the implementation and run it yourself before submitting. These are explanations to understand, not memorized claims.

## 1. Architecture (2 minutes)
- FastAPI serves JWT-protected API routes; sync handlers run in a threadpool.
- The READY status route enqueues a durable job in the same transaction as the status change. It does not run dispatch.
- The worker is an async task in the application lifespan; synchronous DB operations run via asyncio.to_thread.
- SQLite WAL, indexed geographic data, tracking event log and SSE all operate in the same single deployable.

## 2. Double assignment (4 minutes)
Open app/dispatch.py and app/db.py.
- BEGIN IMMEDIATE acquires SQLite's writer lock before any read/check used to decide a write. A second writer waits, then sees the committed result.
- Partial unique indexes prevent two pending offers or two accepted offers for the same order.
- Each pending unexpired offer is a reservation. When choosing a rider, count READY and PICKED_UP assignments plus unexpired PENDING offers.
- accept_offer verifies offer ownership, pending state, deadline, unassigned READY order, online rider and capacity, then conditionally sets rider_id, accepts the offer, deletes the queue job and emits tracking in one transaction.
- If the server dies before commit, none of these writes persist; after commit the result is durable on persistent storage.
- Repeated acceptance of the same successful offer yields the same assignment, not another load slot.

## 3. Late acceptance (2 minutes)
The deadline is checked against the server clock under the write lock; exactly at expiry is too late. The caller gets HTTP 409. Worker expiry separately marks the offer EXPIRED and tries the next rider. If worker scheduling is delayed, the deadline condition still prevents acceptance of a stale offer. A rider cannot accept another rider's offer.

## 4. Location scalability (3 minutes)
Open geo.py. Each ping updates a rider's latest point in actors and the R*Tree. Search uses geographic bounding box and exact Haversine ranking, checks last_ping > now - 60, then checks pending and active load. After 60 seconds the rider is excluded without a cron-dependent flag. Every ping writes only the latest rider location and at most one tracking event per active order (bounded by capacity). SQLite serializes writes; for horizontally distributed scale, explain Redis GEO + TTL and Postgres atomic assignment and a broker/event bus. Don't claim this is Redis or PostGIS.

## 5. Payments and idempotency (3 minutes)
Show orders.py and payments.py. (customer_id, idem_key) unique; normalized request hash distinguishes retry from conflicting body. HMAC authenticates timestamp plus exact bytes; compare_digest, timestamp check, distinct event ID and amount matching. Duplicate event IDs receive 409 but produce no additional state mutation. Unpaid orders cannot transition to ACCEPTED.

## 6. Tracking and support (3 minutes)
Show tracking.py. SSE snapshot and sequence IDs give reconnectable tracking, with a polling event reader and heartbeat. ETA is approximate and null if offline. Show support.py: authorized DB lookup + deterministic delay classifier; optional model can choose a tool but cannot fabricate facts. Explain that shortage is an operational category, not proof of a specific cause.

## 7. Tests, limitations and deployment (3 minutes)
- Run tests, simulator and SSE smoke test; cite only observed results.
- Free host may sleep and lose the SQLite file; persistent single-instance deployment solves durability.
- Rate limiting is process-local; no true route optimization or surge model.
- Mock payments, not real money; eval hook must not be left enabled in production.

Likely questions:
1. Why queue instead of synchronous dispatch? READY returns quickly even with no available riders, and retry state survives process restarts on durable storage.
2. What if two restaurant requests mark READY concurrently? Transaction locks serialize them; only legal transition is accepted once.
3. What if no rider is near? Job retries without blocking HTTP.
4. What if rider goes offline after taking an order? Tracking marks them offline and ETA null. This demo does not automatically reassign already accepted orders; operational intervention is required.
5. Why reserve pending offers? Without reservation, the same rider could receive many offers that cannot be honored.
6. How would you scale past SQLite? Separate services with Postgres row-level locking, Redis GEO, queue and pub/sub; use global rate limiting and observability.


## Small-instance performance optimization

- Every order mutation and dispatch reservation still runs under a serialized
  SQLite `BEGIN IMMEDIATE` transaction; the partial unique indexes remain.
- The worker groups up to eight independent jobs in each transaction. Capacity
  checks include earlier reservations in that same batch. No route batching
  or surge-based assignment is claimed.
- The bounded HTTP worker pool reduces context switching and contention.
- JWT verification happens before a request handler; the handler checks the
  actor against the database in the same synchronous worker as its operation.
  This is not a bypass or an auth cache.
- The rate limiter is direct ASGI middleware, avoiding per-request task
  wrappers. A tracking event snapshot is reused for the corresponding API
  response rather than queried and calculated twice.
- SQLite location updates use `UPDATE ... RETURNING rowid` before the R*Tree
  update in the same transaction. Offline and expiry rules have not changed.
