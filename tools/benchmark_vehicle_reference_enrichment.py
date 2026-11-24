#!/usr/bin/env python3
"""Measure archived vessel classification enrichment against PostgreSQL reference data."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())
if (REPO_ROOT / "tools").as_posix() not in sys.path:
    sys.path.insert(0, (REPO_ROOT / "tools").as_posix())

from ingest_openwaters_vessels import _deduplicate_positions, _read_records  # noqa: E402

from foundry.console.api import intelligence, projection  # noqa: E402
from foundry.console.app import create_app  # noqa: E402
from foundry.events import EventLog  # noqa: E402
from foundry.identity import IdentityService  # noqa: E402
from foundry.ingestion import IngestionPipeline  # noqa: E402
from foundry.osint_consolidation import ingest_position  # noqa: E402
from foundry.paths import data_root  # noqa: E402
from foundry.postgres import PostgresDatabase  # noqa: E402
from foundry.postgres_reference import PostgresVehicleReferenceReadModel  # noqa: E402
from foundry.provenance import normalize_source_id  # noqa: E402
from foundry.reference_sources.ais_types import AIS_SCHEME_ID  # noqa: E402
from foundry.vehicle_enrichment import vehicle_reference_enrichment  # noqa: E402

DEFAULT_INPUT_ROOT = data_root() / "data" / "openwaters"
DEFAULT_OUTPUT = REPO_ROOT / "benchmarks/evaluations/reports/vehicle-reference-enrichment-v1.json"


def _sha256(path: Path) -> str:
    """Hash one archived input without reading the whole file into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _nearest_rank(values: list[float], fraction: float) -> float:
    """Return a nearest-rank percentile from a nonempty sample."""
    if not values or not 0 < fraction <= 1:
        raise ValueError("percentile requires samples and a fraction in (0, 1]")
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def _postgres_snapshot_state(database: PostgresDatabase) -> dict[str, object]:
    """Read the projected snapshot manifest and PostgreSQL version."""
    with database.connection() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        version = connection.execute("SHOW server_version").fetchone()[0]
        snapshots = connection.execute(
            """SELECT source_id, snapshot_id, source_version, content_sha256
               FROM reference_snapshot_state ORDER BY source_id"""
        ).fetchall()
    return {
        "postgresql_version": version,
        "snapshots": [
            {
                "source_id": row[0],
                "snapshot_id": row[1],
                "source_version": row[2],
                "content_sha256": row[3],
            }
            for row in snapshots
        ],
    }


def _resolve_probe_position(positions, adapter: PostgresVehicleReferenceReadModel):
    """Choose the first stable archived AIS signal present in the PG projection."""
    by_code = {}
    for position in positions:
        for signal in position.reported_classifications:
            if signal.scheme_id == AIS_SCHEME_ID:
                by_code.setdefault(signal.code, position)
    for code in sorted(by_code):
        result = adapter.vehicle_identifier(AIS_SCHEME_ID, code)
        concepts = result.get("concepts") or []
        if len(concepts) == 1:
            return by_code[code], code, concepts[0]["concept_id"]
    raise RuntimeError("no archived AIS code has exactly one projected PostgreSQL concept")


def _enrich_and_validate(
    assertions: list[dict],
    adapter: PostgresVehicleReferenceReadModel,
    *,
    code: str,
) -> dict:
    """Run the same enrichment service used by the entity intelligence route."""
    result = vehicle_reference_enrichment(assertions, adapter)
    matches = [
        item
        for item in result["classifications"]
        if item.get("scheme_id") == AIS_SCHEME_ID and item.get("code") == code
    ]
    if len(matches) != 1 or matches[0]["status"] != "resolved":
        raise RuntimeError("archived AIS signal did not resolve to one exact reference concept")
    if len(matches[0].get("concepts") or []) != 1:
        raise RuntimeError("archived AIS signal returned an unexpected concept count")
    if any(
        candidate.get("assigned_to_vehicle") is True
        for candidate in matches[0].get("model_candidates") or []
    ):
        raise RuntimeError("type classification must not assign a model to an individual vessel")
    return matches[0]


def _measure_api_route(
    *,
    log: EventLog,
    adapter: PostgresVehicleReferenceReadModel,
    entity_id: str,
    source_id: str,
    code: str,
    concept_id: str,
    warmups: int,
    runs: int,
) -> dict[str, object]:
    """Measure the FastAPI route in-process against the PostgreSQL adapter."""
    env_keys = (
        "FOUNDRY_EVENT_LOG",
        "FOUNDRY_DATABASE_URL",
        "FOUNDRY_PROVENANCE_TOKENS",
    )
    previous_env = {key: os.environ.get(key) for key in env_keys}
    previous_projection_state = (projection._model_cache, projection._model_log_fingerprint)
    previous_identity_state = (intelligence._identity_cache, intelligence._identity_cache_key)
    previous_reference_service = intelligence.reference_query_service
    os.environ["FOUNDRY_EVENT_LOG"] = log.path.as_posix()
    os.environ.pop("FOUNDRY_DATABASE_URL", None)
    os.environ["FOUNDRY_PROVENANCE_TOKENS"] = json.dumps(
        {"vehicle-reference-benchmark": [source_id]}
    )
    projection._model_cache = None
    projection._model_log_fingerprint = None
    intelligence._identity_cache = None
    intelligence._identity_cache_key = None
    intelligence.reference_query_service = lambda: adapter
    try:
        with TestClient(create_app()) as client:
            headers = {"Authorization": "Bearer vehicle-reference-benchmark"}

            def request_and_validate() -> None:
                response = client.get(
                    f"/api/v1/entities/{entity_id}/vehicle-reference",
                    headers=headers,
                )
                if response.status_code != 200:
                    raise RuntimeError(
                        f"vehicle reference API returned HTTP {response.status_code}"
                    )
                body = response.json()
                matches = [
                    item
                    for item in body["classifications"]
                    if item.get("scheme_id") == AIS_SCHEME_ID and item.get("code") == code
                ]
                if len(matches) != 1 or matches[0]["status"] != "resolved":
                    raise RuntimeError("vehicle reference API did not resolve the archived signal")
                if matches[0]["concepts"][0]["concept_id"] != concept_id:
                    raise RuntimeError("vehicle reference API returned a different AIS concept")
                if not matches[0].get("source_ids") or not matches[0].get("evidence"):
                    raise RuntimeError("vehicle reference API response lost source provenance")
                if any(
                    candidate.get("assigned_to_vehicle") is True
                    for candidate in matches[0].get("model_candidates") or []
                ):
                    raise RuntimeError("vehicle reference API assigned a model without evidence")

            for _ in range(warmups):
                request_and_validate()
            samples_ms = []
            for _ in range(runs):
                started = time.perf_counter()
                request_and_validate()
                samples_ms.append((time.perf_counter() - started) * 1000)
    finally:
        intelligence.reference_query_service = previous_reference_service
        projection._model_cache, projection._model_log_fingerprint = previous_projection_state
        intelligence._identity_cache, intelligence._identity_cache_key = previous_identity_state
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    return {
        "boundary": "FastAPI vehicle-reference route via in-process TestClient",
        "reference_adapter": type(adapter).__name__,
        "entity_read_model": "temporary event log and in-memory projection",
        "tcp_or_concurrent_load_measured": False,
        "http_status": 200,
        "source_provenance_returned": True,
        "model_assigned": False,
        "warmups": warmups,
        "runs": runs,
        "p50_ms": round(statistics.median(samples_ms), 3),
        "p95_ms": round(_nearest_rank(samples_ms, 0.95), 3),
    }


def benchmark(
    *,
    input_root: Path,
    database_url: str,
    warmups: int,
    runs: int,
) -> dict[str, object]:
    """Replay one archived vessel into temporary storage and measure PG-backed enrichment."""
    if warmups < 0 or runs < 20:
        raise ValueError("warmups must be nonnegative and runs must be at least 20")
    archive_paths = sorted(input_root.glob("*/records/openwaters-vessels-vn-scs.jsonl"))
    if not archive_paths:
        raise FileNotFoundError(f"no Open Waters vessel archives found under {input_root}")

    rows, invalid_lines = _read_records(input_root)
    positions, duplicate_rows, conflicts = _deduplicate_positions(rows)
    if conflicts:
        raise RuntimeError(f"archive contains {len(conflicts)} conflicting position IDs")
    code_counts = {
        code: sum(
            signal.code == code
            for position in positions
            for signal in position.reported_classifications
        )
        for code in sorted(
            {signal.code for position in positions for signal in position.reported_classifications}
        )
    }

    readonly_dsn = make_conninfo(database_url, options="-c default_transaction_read_only=on")
    database = PostgresDatabase(readonly_dsn)
    adapter = PostgresVehicleReferenceReadModel(database)
    position, code, concept_id = _resolve_probe_position(positions, adapter)
    snapshot_state = _postgres_snapshot_state(database)

    with tempfile.TemporaryDirectory(prefix="vehicle-reference-enrichment-") as temporary_root:
        log = EventLog(Path(temporary_root) / "events.jsonl")
        pipeline = IngestionPipeline(
            identity=IdentityService(),
            log=log,
            ontology_path=REPO_ROOT / "ontology" / "core" / "core.ttl",
            shapes_path=REPO_ROOT / "shapes" / "core_shapes.ttl",
        )
        ingested = ingest_position(pipeline, position)
        assertions = [
            dict(event.payload) for event in log.iter_all() if event.event_type == "AssertionMade"
        ]

        for _ in range(warmups):
            _enrich_and_validate(assertions, adapter, code=code)
        samples_ms = []
        for _ in range(runs):
            started = time.perf_counter()
            match = _enrich_and_validate(assertions, adapter, code=code)
            samples_ms.append((time.perf_counter() - started) * 1000)
        api_route = _measure_api_route(
            log=log,
            adapter=adapter,
            entity_id=ingested.entity.canonical_id,
            source_id=normalize_source_id(position.source_id),
            code=code,
            concept_id=concept_id,
            warmups=warmups,
            runs=runs,
        )

    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return {
        "created_at_utc": datetime.now(UTC).isoformat(),
        "git_revision": revision,
        "benchmark_script_sha256": _sha256(Path(__file__)),
        "boundary": "vehicle_reference_enrichment + PostgresVehicleReferenceReadModel",
        "latency_includes": ["PostgreSQL connections and queries", "Python enrichment"],
        "latency_excludes": ["TCP transport", "concurrent request load"],
        "input": {
            "source_id": "urn:source:openwaters-vessels-vn-scs",
            "archive_files": [
                {
                    "path": path.relative_to(input_root).as_posix(),
                    "sha256": _sha256(path),
                }
                for path in archive_paths
            ],
            "raw_jsonl_rows": len(rows),
            "invalid_json_rows": invalid_lines,
            "unique_mapped_positions": len(positions),
            "duplicate_mapped_rows": duplicate_rows,
            "conflicting_position_ids": len(conflicts),
            "positions_with_typed_ais_code": sum(code_counts.values()),
            "distinct_typed_ais_codes": len(code_counts),
        },
        "reference_projection": snapshot_state,
        "probe": {
            "scheme_id": AIS_SCHEME_ID,
            "code": code,
            "concept_id": concept_id,
            "status": match["status"],
            "concept_count": len(match["concepts"]),
            "model_candidate_count": len(match["model_candidates"]),
            "assigned_model": any(
                candidate.get("assigned_to_vehicle") is True
                for candidate in match["model_candidates"]
            ),
        },
        "measurements": {
            "postgres_enrichment": {
                "warmups": warmups,
                "runs": runs,
                "p50_ms": round(statistics.median(samples_ms), 3),
                "p95_ms": round(_nearest_rank(samples_ms, 0.95), 3),
            },
            "api_route_test_client": api_route,
        },
        "side_effects": {
            "postgresql_write": False,
            "production_event_log_write": False,
            "lake_write": False,
            "temporary_event_log": True,
        },
        "python_version": platform.python_version(),
    }


def main() -> int:
    """Run the local-data PostgreSQL enrichment benchmark and write its report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-root", type=Path, default=DEFAULT_INPUT_ROOT)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--warmups", type=int, default=10)
    parser.add_argument("--runs", type=int, default=101)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    result = benchmark(
        input_root=args.input_root.expanduser(),
        database_url=args.database_url,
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
