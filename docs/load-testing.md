# Load testing

`tests/load/load_test.py` is a small, stdlib-only (urllib +
`concurrent.futures`) load check. It reports throughput, p50/p95/p99
latency and error rate, and exits non-zero if any request errored, so it
can double as a CI smoke gate.

## Safety first

- **Never load-test the production deployment.** It runs on a single
  small Render free-tier instance shared with real demo traffic, and a
  number measured there would mostly measure that instance and the
  network path, not the code. Use a local server or a staging deploy.
- Defaults are gentle: `GET /api/health/`, 50 requests, 5 workers,
  localhost. Non-localhost targets get a warning, and volumes above
  200 requests / 20 workers against them are refused unless
  `--allow-remote` is passed (staging only).
- The API throttles anyway (DRF: anon 120/min, authenticated user
  600/min, login/webhook 60/min). Sustained volume above that measures
  the throttle (HTTP 429), not the endpoints — see the note below.

## Running it locally

```bash
# 1. Local backend on a throwaway DB, seeded with the demo org
cd backend
DJANGO_SECRET_KEY=test DJANGO_DEBUG=1 \
  DATABASE_URL=sqlite:////tmp/msme-loadtest.sqlite3 \
  python manage.py migrate --noinput
DJANGO_SECRET_KEY=test DJANGO_DEBUG=1 \
  DATABASE_URL=sqlite:////tmp/msme-loadtest.sqlite3 \
  python manage.py seed_demo
DJANGO_SECRET_KEY=test DJANGO_DEBUG=1 \
  DATABASE_URL=sqlite:////tmp/msme-loadtest.sqlite3 \
  python manage.py runserver 127.0.0.1:8765 --noreload

# 2. Health baseline (public endpoint, no DB work)
python3 tests/load/load_test.py --base-url http://127.0.0.1:8765 \
  --endpoint health --requests 200 --concurrency 10

# 3. Dashboard (authenticated, real DB queries) — get a token first
export LOAD_TEST_TOKEN=$(curl -s -X POST \
  http://127.0.0.1:8765/api/auth/token/ \
  -H 'Content-Type: application/json' \
  -d '{"username":"owner@demo.in","password":"demo12345"}' \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['access'])")
python3 tests/load/load_test.py --base-url http://127.0.0.1:8765 \
  --endpoint dashboard --requests 200 --concurrency 10
```

## Recorded local baseline (2026-12-11)

**Local-only numbers — not production claims.** Exact conditions:

- Client and server on the same shared Linux container (x86_64,
  `nproc` = 4, shared CPU), loopback only, no network RTT.
- Django **development server** (`runserver --noreload`, single threaded
  process), `DJANGO_DEBUG=1`, Python 3.12.3, Django 5.1.4.
- Throwaway SQLite DB in `/tmp`, seeded via `seed_demo` (one demo
  organisation, a handful of invoices/buyers — far smaller than any real
  ledger).
- 20-request warmup before each endpoint's measured runs; two measured
  runs per endpoint, 200 requests at concurrency 10. Dashboard requests
  carried the seeded owner's JWT. (The health runs also carried the
  token, because `LOAD_TEST_TOKEN` was exported in that shell; the
  endpoint itself is public.)

| Endpoint | Run | OK / errors | Throughput | p50 | p95 | p99 |
|---|---|---|---|---|---|---|
| `GET /api/health/` | 1 | 200 / 0 | 146 req/s | 38 ms | 350 ms | 595 ms |
| `GET /api/health/` | 2 | 200 / 0 | 133 req/s | 47 ms | 298 ms | 494 ms |
| `GET /api/dashboard/` | 1 | 200 / 0 | 70 req/s | 107 ms | 500 ms | 702 ms |
| `GET /api/dashboard/` | 2 | 200 / 0 | 67 req/s | 112 ms | 479 ms | 751 ms |

Throttle check, observed incidentally: an earlier dashboard run started
after 420 authenticated requests in the same minute and hit the
600/min user throttle part-way (179 OK, then 21 × HTTP 429, script exit
code 1). The server was restarted — which resets the in-memory throttle
cache — before the dashboard runs above. That is the throttle working
as designed, and it caps any single-user load test at 600 req/min
regardless of server capacity.

## How to read these numbers

- They are a **regression baseline for local development**, useful for
  spotting "this change made the dashboard 3× slower", nothing more.
- The dev server, `DEBUG=1`, SQLite, a tiny seed dataset, shared CPU
  and loopback networking each move the numbers a lot, in different
  directions. Production (gunicorn on Render, ephemeral SQLite, cold
  starts, real RTT) will look different — mostly worse on latency.
- The wide p50→p95 spread is typical of a single dev-server process
  under thread contention on shared CPU; don't read it as an endpoint
  property.
- For a production-representative number, run the same script against a
  staging deploy with production settings (gunicorn workers, Postgres,
  realistic data volume) and record those conditions alongside.
