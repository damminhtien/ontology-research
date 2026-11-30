"""Promote verified latest reference snapshots into the PostgreSQL read model."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.postgres import PostgresDatabase
from foundry.postgres_reference import PostgresVehicleReferenceReadModel
from foundry.reference import ReferenceSnapshot, default_reference_root, read_reference_snapshot
from foundry.reference_monitoring import append_projection_receipt
from foundry.reference_validation import validate_reference_snapshot_batch
from tools.cq_runner import run_competency_queries

_REFERENCE_PROJECTION_TABLES = (
    "reference_assertions",
    "reference_concepts",
    "reference_entities",
    "reference_entity_identifiers",
    "reference_entity_relations",
    "reference_snapshot_state",
    "reference_source_records",
)


def _publication_preflight(snapshots: Sequence[ReferenceSnapshot]) -> None:
    """Validate the loaded batch and repository semantics before database writes."""
    validate_reference_snapshot_batch(snapshots)
    failed = [result["id"] for result in run_competency_queries() if not result["passed"]]
    if failed:
        raise ValueError(f"competency-query regression failed: {', '.join(failed)}")
    subprocess.run(["make", "validate", "dag"], cwd=REPO_ROOT, check=True)


def _available_sources(root: Path) -> tuple[str, ...]:
    """Discover normalized snapshot manifests by their recorded source IDs."""
    source_ids = []
    for manifest_path in sorted((root / "sources").glob("*/manifest.json")):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot read reference manifest {manifest_path}: {exc}") from exc
        source_id = manifest.get("source_id")
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError(f"reference manifest has no source_id: {manifest_path}")
        source_ids.append(source_id)
    return tuple(sorted(set(source_ids)))


def main() -> int:
    """Load all latest source snapshots or a selected source into PostgreSQL."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument(
        "--source-id",
        action="append",
        help="project one source (repeatable); default discovers all reference manifests",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="run snapshot, CQ, SHACL and DAG preflight without connecting to PostgreSQL",
    )
    parser.add_argument(
        "--database-url",
        default=os.environ.get("FOUNDRY_DATABASE_URL"),
        help="PostgreSQL DSN; defaults to FOUNDRY_DATABASE_URL",
    )
    args = parser.parse_args()
    if not args.check_only and not args.database_url:
        parser.error("--database-url or FOUNDRY_DATABASE_URL is required")

    root = args.root.expanduser().resolve()
    try:
        source_ids = tuple(args.source_id) if args.source_id else _available_sources(root)
        snapshots = [read_reference_snapshot(root, source_id) for source_id in source_ids]
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    if not snapshots:
        print(f"No normalized reference snapshots found under {root}; nothing promoted")
        return 0

    try:
        _publication_preflight(snapshots)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(f"publication preflight failed: {exc}")
    print(
        "Preflight passed: normalized provenance, candidate crosswalks, "
        "51 competency queries, SHACL and dependency DAG."
    )
    if args.check_only:
        return 0

    database = PostgresDatabase(args.database_url)
    database.migrate()
    read_model = PostgresVehicleReferenceReadModel(database)
    changed = 0
    for snapshot in snapshots:
        promoted = read_model.replace_snapshot(snapshot)
        changed += int(promoted)
        state = "promoted" if promoted else "already current"
        try:
            append_projection_receipt(root, snapshot, state)
        except OSError as exc:
            print(f"warning: projection receipt could not be recorded: {exc}", file=sys.stderr)
        print(
            f"{state}: {snapshot.info.source_id} snapshot={snapshot.info.id} "
            f"records={sum(snapshot.info.rows.values())}"
        )
    if changed:
        with database.transaction() as connection:
            for table in _REFERENCE_PROJECTION_TABLES:
                connection.execute(f"ANALYZE {table}")
        print(f"Updated query planner statistics for {len(_REFERENCE_PROJECTION_TABLES)} tables")
    print(f"Reference sources={len(snapshots)}; changed={changed}; projection=PostgreSQL")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
