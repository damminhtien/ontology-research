#!/usr/bin/env python3
"""Measure Vehicle Reference endpoints over loopback HTTP with bounded concurrency."""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import math
import platform
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx2

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE_URL = "http://127.0.0.1:8765"
DEFAULT_OUTPUT = REPO_ROOT / "benchmarks/evaluations/reports/vehicle-reference-http-tcp-v1.json"
IDENTIFIER_PATH = "/api/v1/reference/identifiers/ais/70"
CROSSWALK_PATH = "/api/v1/reference/crosswalks?status=candidate&limit=1&offset=0"
MAX_CONCURRENCY = 100


def _validate_loopback_url(value: str) -> str:
    """Reject non-loopback hosts so the benchmark cannot load a remote service."""
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("base URL must be an absolute HTTP(S) URL")
    try:
        is_loopback = ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        is_loopback = parsed.hostname.casefold() == "localhost"
    if not is_loopback:
        raise ValueError("benchmark base URL must use a loopback host")
    if parsed.username or parsed.password:
        raise ValueError("base URL must not contain credentials")
    return value.rstrip("/")


def _percentile(values: list[float], quantile: float) -> float:
    """Return a nearest-rank percentile for a non-empty sample."""
    if not values:
        raise ValueError("percentile requires at least one observation")
    if not 0 < quantile <= 1:
        raise ValueError("quantile must be in (0, 1]")
    ordered = sorted(values)
    rank = max(0, math.ceil(quantile * len(ordered)) - 1)
    return ordered[rank]


def _validate_response(path: str, payload: object) -> int | None:
    """Check the expected lookup and candidate-page shape; return total if present."""
    if not isinstance(payload, dict):
        raise RuntimeError(f"unexpected response body for {path}")
    if path == IDENTIFIER_PATH:
        concepts = payload.get("concepts")
        if payload.get("code") != "70" or not isinstance(concepts, list) or not concepts:
            raise RuntimeError("AIS code 70 lookup did not return its reference concept")
        return len(concepts)
    if path.startswith("/api/v1/reference/crosswalks?"):
        crosswalks = payload.get("crosswalks")
        total = payload.get("total")
        if not isinstance(total, int) or not isinstance(crosswalks, list) or not crosswalks:
            raise RuntimeError("candidate crosswalk page did not return a result")
        return total
    raise ValueError(f"no response validation is defined for {path}")


async def _request(client: httpx2.AsyncClient, path: str) -> tuple[float, int, int | None]:
    """Make one GET and verify that the route returns a valid result."""
    started = time.perf_counter()
    response = await client.get(path)
    elapsed_ms = (time.perf_counter() - started) * 1000
    if response.status_code != 200:
        raise RuntimeError(f"{path} returned HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError(f"{path} returned invalid JSON") from exc
    total = _validate_response(path, payload)
    return elapsed_ms, len(response.content), total


async def _measure_route(
    client: httpx2.AsyncClient,
    *,
    path: str,
    concurrency: int,
    warmups_per_worker: int,
    runs_per_worker: int,
) -> dict[str, object]:
    """Run one route with a fixed number of independent request workers."""

    async def warm_up() -> None:
        for _ in range(warmups_per_worker):
            await _request(client, path)

    await asyncio.gather(*(warm_up() for _ in range(concurrency)))
    measured: list[tuple[float, int, int | None]] = []

    async def worker() -> None:
        for _ in range(runs_per_worker):
            measured.append(await _request(client, path))

    started = time.perf_counter()
    await asyncio.gather(*(worker() for _ in range(concurrency)))
    wall_seconds = time.perf_counter() - started
    latencies = [row[0] for row in measured]
    response_totals = [row[2] for row in measured if row[2] is not None]
    return {
        "path": path,
        "concurrency": concurrency,
        "warmups_per_worker": warmups_per_worker,
        "runs_per_worker": runs_per_worker,
        "measured_requests": len(measured),
        "wall_seconds": round(wall_seconds, 4),
        "requests_per_second": round(len(measured) / wall_seconds, 2),
        "p50_ms": round(statistics.median(latencies), 3),
        "p95_ms": round(_percentile(latencies, 0.95), 3),
        "p99_ms": round(_percentile(latencies, 0.99), 3),
        "max_ms": round(max(latencies), 3),
        "median_response_bytes": int(statistics.median(row[1] for row in measured)),
        "observed_result_total": max(response_totals) if response_totals else None,
    }


async def _run(
    *,
    base_url: str,
    concurrency: int,
    warmups: int,
    runs: int,
    timeout_seconds: float,
) -> dict[str, object]:
    """Benchmark one-client and concurrent loopback request patterns."""
    limits = httpx2.Limits(
        max_connections=concurrency,
        max_keepalive_connections=concurrency,
    )
    timeout = httpx2.Timeout(timeout_seconds)
    results = []
    async with httpx2.AsyncClient(
        base_url=base_url,
        limits=limits,
        timeout=timeout,
        trust_env=False,
        follow_redirects=False,
    ) as client:
        for path in (IDENTIFIER_PATH, CROSSWALK_PATH):
            for workers in sorted({1, concurrency}):
                results.append(
                    await _measure_route(
                        client,
                        path=path,
                        concurrency=workers,
                        warmups_per_worker=warmups,
                        runs_per_worker=runs,
                    )
                )

    return {
        "report_version": 1,
        "created_at_utc": datetime.now(UTC).isoformat(),
        "transport": "HTTP over TCP loopback with connection reuse",
        "scope": (
            "local Vehicle Reference API backed by the configured PostgreSQL read model; "
            "not external production traffic"
        ),
        "base_url": base_url,
        "python_version": platform.python_version(),
        "http_client": f"httpx2 {httpx2.__version__}",
        "timeout_seconds": timeout_seconds,
        "results": results,
    }


def main() -> int:
    """Run the bounded loopback HTTP benchmark and write its JSON report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--warmups", type=int, default=10, help="per worker and route")
    parser.add_argument("--runs", type=int, default=51, help="per worker and route")
    parser.add_argument("--timeout-seconds", type=float, default=10.0)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    try:
        base_url = _validate_loopback_url(args.base_url)
    except ValueError as exc:
        parser.error(str(exc))
    if not 1 <= args.concurrency <= MAX_CONCURRENCY:
        parser.error(f"concurrency must be between 1 and {MAX_CONCURRENCY}")
    if args.warmups < 0 or args.runs < 1:
        parser.error("warmups must be nonnegative and runs must be positive")
    if not math.isfinite(args.timeout_seconds) or args.timeout_seconds <= 0:
        parser.error("timeout must be a positive finite number")

    report = asyncio.run(
        _run(
            base_url=base_url,
            concurrency=args.concurrency,
            warmups=args.warmups,
            runs=args.runs,
            timeout_seconds=args.timeout_seconds,
        )
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"report={args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
