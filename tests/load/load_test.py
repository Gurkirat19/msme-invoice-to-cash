#!/usr/bin/env python3
"""Small, safe load/stress check for the MSME Invoice-to-Cash API.

Stdlib only (urllib + concurrent.futures) — no pip installs needed.

Defaults are deliberately gentle: the public health endpoint, 50 requests,
5 concurrent workers, against localhost. Point it at a local Django server
to get a baseline; do NOT hammer the production deployment (Render free
tier is a single small instance shared with real demo traffic, and a
meaningful prod number would need a staging environment anyway). As a
guardrail, non-localhost targets are refused above 200 requests or 20
concurrent workers unless --allow-remote is passed explicitly.

Examples:
    # local health baseline (defaults)
    python3 tests/load/load_test.py

    # local dashboard (authenticated; token from POST /api/auth/token/)
    LOAD_TEST_TOKEN=<jwt> python3 tests/load/load_test.py \
        --endpoint dashboard --requests 200 --concurrency 10

Exit code is 1 if any request errored (non-2xx or transport failure),
so the script can gate a CI smoke step; 0 only when every request was 2xx.
See docs/load-testing.md for recorded local numbers and their conditions.
"""

from __future__ import annotations

import argparse
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

ENDPOINTS = {
    "health": "/api/health/",       # public, no DB work
    "dashboard": "/api/dashboard/",  # authenticated, real DB queries
}

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
REMOTE_MAX_REQUESTS = 200
REMOTE_MAX_CONCURRENCY = 20


def percentile(sorted_values: list[float], pct: float) -> float:
    """Nearest-rank percentile of an already-sorted list."""
    if not sorted_values:
        return 0.0
    rank = max(1, math.ceil(len(sorted_values) * pct / 100))
    return sorted_values[min(rank, len(sorted_values)) - 1]


def one_request(url: str, token: str | None, timeout: float) -> tuple[float, str]:
    """Return (latency_seconds, outcome) where outcome is 'ok' or a label."""
    headers = {"Accept": "application/json", "User-Agent": "msme-load-test/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers, method="GET")
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read()
            status = response.status
        outcome = "ok" if 200 <= status < 300 else f"http-{status}"
    except urllib.error.HTTPError as exc:
        exc.read()
        outcome = f"http-{exc.code}"
    except Exception as exc:  # URLError, timeout, connection reset, ...
        outcome = f"error:{type(exc).__name__}"
    return time.perf_counter() - start, outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gentle load check for the Invoice-to-Cash API (stdlib only).")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000",
                        help="API base URL (default: %(default)s)")
    parser.add_argument("--endpoint", choices=sorted(ENDPOINTS), default="health",
                        help="which endpoint to hit (default: %(default)s; "
                             "dashboard needs --token / LOAD_TEST_TOKEN)")
    parser.add_argument("--concurrency", type=int, default=5,
                        help="concurrent workers (default: %(default)s)")
    parser.add_argument("--requests", type=int, default=50,
                        help="total requests to send (default: %(default)s)")
    parser.add_argument("--timeout", type=float, default=10.0,
                        help="per-request timeout in seconds (default: %(default)s)")
    parser.add_argument("--token", default=os.environ.get("LOAD_TEST_TOKEN"),
                        help="JWT access token for --endpoint dashboard "
                             "(or set LOAD_TEST_TOKEN)")
    parser.add_argument("--allow-remote", action="store_true",
                        help="permit >%d requests / >%d workers against a "
                             "non-localhost target (staging only — never prod)"
                             % (REMOTE_MAX_REQUESTS, REMOTE_MAX_CONCURRENCY))
    args = parser.parse_args(argv)

    if args.requests < 1 or args.concurrency < 1:
        parser.error("--requests and --concurrency must be >= 1")
    host = urlparse(args.base_url).hostname or ""
    if host not in LOCAL_HOSTS:
        print(f"WARNING: target {args.base_url} is not localhost. "
              "Do not load-test production; use a local or staging server.",
              file=sys.stderr)
        if not args.allow_remote and (
                args.requests > REMOTE_MAX_REQUESTS
                or args.concurrency > REMOTE_MAX_CONCURRENCY):
            parser.error(
                f"refusing {args.requests} requests at concurrency "
                f"{args.concurrency} against non-localhost {host!r}; "
                "lower the volume or pass --allow-remote (staging only).")
    if args.endpoint == "dashboard" and not args.token:
        print("WARNING: --endpoint dashboard without a token will measure "
              "401 responses, not dashboard work.", file=sys.stderr)

    url = args.base_url.rstrip("/") + ENDPOINTS[args.endpoint]
    print(f"GET {url}  requests={args.requests} concurrency={args.concurrency} "
          f"timeout={args.timeout}s")

    wall_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        results = list(pool.map(
            lambda _: one_request(url, args.token, args.timeout),
            range(args.requests)))
    wall = time.perf_counter() - wall_start

    latencies = sorted(latency for latency, _ in results)
    outcomes = Counter(outcome for _, outcome in results)
    errors = args.requests - outcomes.get("ok", 0)
    to_ms = lambda seconds: seconds * 1000  # noqa: E731

    print(f"completed={args.requests} ok={outcomes.get('ok', 0)} "
          f"errors={errors} error_rate={errors / args.requests:.1%}")
    if errors:
        print("outcomes: " + ", ".join(
            f"{label}={count}" for label, count in sorted(outcomes.items())))
    print(f"wall_time={wall:.2f}s throughput={args.requests / wall:.1f} req/s")
    print(f"latency ms: min={to_ms(latencies[0]):.1f} "
          f"mean={to_ms(statistics.fmean(latencies)):.1f} "
          f"p50={to_ms(percentile(latencies, 50)):.1f} "
          f"p95={to_ms(percentile(latencies, 95)):.1f} "
          f"p99={to_ms(percentile(latencies, 99)):.1f} "
          f"max={to_ms(latencies[-1]):.1f}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
