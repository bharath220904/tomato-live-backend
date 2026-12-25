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
