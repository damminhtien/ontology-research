#!/usr/bin/env python3
"""Measure indexed Vehicle Reference exact lookups in an isolated PostgreSQL schema."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from psycopg import connect
from psycopg.conninfo import make_conninfo
from psycopg.sql import SQL, Identifier

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.postgres import PostgresDatabase  # noqa: E402
from foundry.postgres_reference import PostgresVehicleReferenceReadModel  # noqa: E402

SCHEME_ID = "urn:benchmark:vehicle-reference:synthetic-type"
SOURCE_ID = "urn:source:vehicle-reference-postgres-benchmark"
LICENSE_URL = "https://creativecommons.org/publicdomain/zero/1.0/"
DEFAULT_OUTPUT = REPO_ROOT / "benchmarks/evaluations/reports/vehicle-reference-postgres-v1.json"


def _seed_concepts(database: PostgresDatabase, *, start: int, stop: int) -> None:
    """Append synthetic scheme/code rows in the adapter's typed projection tables."""
    if start >= stop:
        return
    with database.transaction() as connection:
        connection.execute(
            """INSERT INTO reference_source_records(
                   source_id, source_record_key, snapshot_id, record_type,
                   source_version, license_id, license_url, retrieved_at
               )
               SELECT %s, 'type:' || lpad(i::text, 6, '0'), 'synthetic-benchmark',
                      'concept', 'synthetic-v1', 'CC0-1.0', %s, now()
               FROM generate_series(%s::bigint, %s::bigint) AS i""",
            (SOURCE_ID, LICENSE_URL, start + 1, stop),
        )
        connection.execute(
            """INSERT INTO reference_concepts(
                   source_id, source_record_key, concept_id, scheme_id, code,
                   labels, broader_ids
               )
               SELECT %s, 'type:' || lpad(i::text, 6, '0'),
                      'urn:benchmark:vehicle-reference:concept:' || i,
                      %s, 'type-' || lpad(i::text, 6, '0'),
                      jsonb_build_array(jsonb_build_object(
                          'language', 'en',
                          'value', 'Synthetic vehicle type ' || lpad(i::text, 6, '0')
                      )),
                      ARRAY[]::text[]
               FROM generate_series(%s::bigint, %s::bigint) AS i""",
            (SOURCE_ID, SCHEME_ID, start + 1, stop),
        )
        connection.execute("ANALYZE reference_source_records")
        connection.execute("ANALYZE reference_concepts")


def _measure_lookup(
    adapter: PostgresVehicleReferenceReadModel,
    *,
    record_count: int,
    warmups: int,
    runs: int,
) -> dict[str, float | int]:
    """Measure an exact scheme/code lookup and verify every returned row."""
    code = f"type-{record_count:06d}"
    for _ in range(warmups):
        page = adapter.vehicle_types_page(scheme_id=SCHEME_ID, code=code, limit=1, offset=0)
        if page.total != 1 or len(page.items) != 1:
            raise RuntimeError(f"expected one result for {code}, got {page.total}")

    samples_ms = []
    for _ in range(runs):
        started = time.perf_counter()
        page = adapter.vehicle_types_page(scheme_id=SCHEME_ID, code=code, limit=1, offset=0)
        samples_ms.append((time.perf_counter() - started) * 1000)
        if page.total != 1 or len(page.items) != 1 or page.items[0]["code"] != code:
            raise RuntimeError(f"exact reference lookup returned an unexpected row for {code}")

    ordered = sorted(samples_ms)
    p95_index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return {
        "records": record_count,
        "runs": runs,
        "warmups": warmups,
        "p50_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[p95_index], 3),
    }


def _run_benchmark(
    *, dsn: str, scales: tuple[int, ...], warmups: int, runs: int
) -> dict[str, object]:
    """Create, measure and remove an isolated schema without touching other data."""
    schema = f"vehicle_ref_bench_{uuid4().hex}"
    with connect(dsn, autocommit=True) as connection:
        connection.execute(SQL("CREATE SCHEMA {}").format(Identifier(schema)))

    scoped_dsn = make_conninfo(dsn, options=f"-c search_path={schema},public")
    try:
        database = PostgresDatabase(scoped_dsn)
        database.migrate()
        adapter = PostgresVehicleReferenceReadModel(database)
        output: dict[str, object] = {
            "created_at_utc": datetime.now(UTC).isoformat(),
            "adapter": "PostgresVehicleReferenceReadModel.vehicle_types_page",
            "lookup": {"scheme_id": SCHEME_ID, "exact_code": "type-NNNNNN"},
            "dataset": "synthetic scheme-scoped concepts; not source or accuracy data",
            "schema_scope": "isolated temporary schema, dropped after the run",
            "python_version": platform.python_version(),
            "scales": [],
        }
        with database.connection() as connection:
            output["postgresql_version"] = connection.execute("SHOW server_version").fetchone()[0]

        previous_scale = 0
        measurements = []
        for scale in scales:
            _seed_concepts(database, start=previous_scale, stop=scale)
            measurements.append(
                _measure_lookup(adapter, record_count=scale, warmups=warmups, runs=runs)
            )
            previous_scale = scale
        output["scales"] = measurements
        return output
    finally:
        with connect(dsn, autocommit=True) as connection:
            connection.execute(SQL("DROP SCHEMA {} CASCADE").format(Identifier(schema)))


def main() -> int:
    """Run a non-destructive PostgreSQL adapter benchmark."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("FOUNDRY_DATABASE_URL"),
        help="PostgreSQL DSN used only to create and drop an isolated temporary schema",
    )
    parser.add_argument("--scales", type=int, nargs="+", default=[10_000, 100_000])
    parser.add_argument("--warmups", type=int, default=10)
    parser.add_argument("--runs", type=int, default=51)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or FOUNDRY_DATABASE_URL is required")
    if not args.scales or any(scale < 1 for scale in args.scales):
        parser.error("scales must contain positive record counts")
    if args.scales != sorted(set(args.scales)):
        parser.error("scales must be unique and in ascending order")
    if args.warmups < 0 or args.runs < 1:
        parser.error("warmups must be nonnegative and runs must be positive")

    result = _run_benchmark(
        dsn=args.database_url,
        scales=tuple(args.scales),
        warmups=args.warmups,
        runs=args.runs,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    print(f"report={args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
