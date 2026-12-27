# Verified local test results

Test environment: Python 3.12, FastAPI 0.141.1, Uvicorn 0.52.1, PyJWT 2.13.0, HTTPX 0.28.1. Single local Uvicorn process, SQLite WAL on local storage, evaluation mode enabled. Results are from local execution, not a hosted deployment.

## Integration suite

`python -m unittest discover -s tests -v`

7 tests passed:
- Authentication, idempotency, state transitions and cancellation.
- Capacity and parallel accept attempts (including replay of accepted offers).
- Concurrent idempotency-key creation.
- Forged, stale, amount-mismatched payment events and replay.
- Grounded tracking, location changes, ETA and support answer.
- Optional model tool routing (mocked provider; no remote model used).
- 30-second expiry logic (shortened test TTL for speed), next rider, offline exclusion.

## HTTP load simulation

`python -m scripts.simulator --url http://127.0.0.1:8767 --orders 300 --riders 100`

```json
{
  "created": 300,
  "delivered": 300,
  "duplicate_assignments": 0,
  "capacity_violations": 0,
  "unique_assignments": 300,
  "duration_seconds": 57.06,
  "riders": 100,
  "requested_orders": 300,
  "rider_failures": []
}
```

Direct database verification: 300 delivered orders; zero orders with more than one accepted offer.

## Real HTTP SSE test

`python -m scripts.sse_smoke --url http://127.0.0.1:8767`

Observed stream:

| Event | State | ETA seconds |
|---|---|---:|
| snapshot | PLACED | null |
| status | ACCEPTED | null |
| status | READY | null |
| assigned | READY | 280 |
| status | PICKED_UP | 280 |
| location | PICKED_UP | 28 |
| status | DELIVERED | 0 |

Hosted performance, persistent disk behavior, and optional external AI provider integration must be verified after deploying.

## Concurrency performance update — 26 Dec 2026

The database now reuses its connections, serializes writes with a process-local
lock plus SQLite transactions, and filters rider capacity in indexed SQL.
The integration suite now has **9 passing tests**, including 100 concurrent
order/payment/location workflows and a pooled read-snapshot regression test.

Re-ran the unchanged HTTP simulator against a single local Uvicorn process:
```json
{
  "created": 300,
  "delivered": 300,
  "duplicate_assignments": 0,
  "capacity_violations": 0,
  "unique_assignments": 300,
  "duration_seconds": 34.96,
  "riders": 100,
  "requested_orders": 300,
  "rider_failures": []
}
```

The real HTTP SSE smoke test also passed. These are local results, not a
measurement of Render's free instance. Re-run the hosted benchmark after
deploying the update. If it fails, inspect the server-side traceback and CPU/
memory metrics rather than treating the HTTP status alone as a root cause.

## Small-instance performance update — 26 Dec 2026

- 11/11 integration tests passed, including the two new authentication and
  rate-limiting regression tests.
- The unchanged 300-order / 100-rider HTTP simulator completed on a local
  single-process Uvicorn server in **16.07 seconds**.
- The server was also tested under an approximate low-CPU constraint:
  pinned to one CPU and allowed to run for 10 ms of each 100 ms period
  (SIGSTOP/SIGCONT); the simulator ran separately. This is a local synthetic
  duty-cycle experiment, not a measurement of Render's actual CPU allocation,
  network latency, storage or proxy behavior.

```json
{
  "created": 300,
  "delivered": 300,
  "duplicate_assignments": 0,
  "capacity_violations": 0,
  "unique_assignments": 300,
  "duration_seconds": 53.39,
  "riders": 100,
  "requested_orders": 300,
  "rider_failures": []
}
```

Both fresh databases were audited directly: 300 DELIVERED orders, and zero
orders with more than one accepted offer. The real HTTP SSE smoke test passed.
Live Render performance still requires verification; these local results
do not establish a hosted pass. The simulator and required API contract
were not changed.


## Live deployment verification — 26 Dec 2026

Candidate-reported terminal output against the free Render Docker service
at https://tomato-live-backend-0ymn.onrender.com, application commit c39cdb3:

| Metric | Live run 1 | Live run 2 |
|---|---:|---:|
| Orders requested / created / delivered | 300 / 300 / 300 | 300 / 300 / 300 |
| Riders | 100 | 100 |
| Unique assignments | 300 | 300 |
| Duplicate assignments | 0 | 0 |
| Capacity violations | 0 | 0 |
| Rider failures | 0 | 0 |
| Duration (seconds) | 122.28 | 123.33 |

All orders were delivered in both runs. The strict 120-second target was
narrowly missed in both runs; do not claim a hosted timing pass.
The unchanged live SSE smoke command subsequently passed:

```text
SSE PASS: [["snapshot", "PLACED", null], ["status", "ACCEPTED", null],
["status", "READY", null], ["assigned", "READY", 280],
["status", "PICKED_UP", 280], ["location", "PICKED_UP", 28],
["status", "DELIVERED", 0]]
```

Free hosting can suspend on inactivity, has limited compute and uses
ephemeral local storage. These observations do not guarantee future uptime
or performance. The evaluator should create fresh actors and orders.
