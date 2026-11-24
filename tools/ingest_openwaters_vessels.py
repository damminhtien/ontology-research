"""Ingest archived Open Waters AIS vessel positions into the production event log.

Usage:
    .venv/bin/python tools/ingest_openwaters_vessels.py [--dry-run]
    .venv/bin/python tools/ingest_openwaters_vessels.py --input-root /path/to/openwaters
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.events import (  # noqa: E402
    EVENT_TYPE_REVIEW_QUEUED,
    EVENT_TYPE_REVIEW_RESOLVED,
    EventLog,
    make_event,
)
from foundry.identity import IdentityService  # noqa: E402
from foundry.ingestion import IngestionPipeline  # noqa: E402
from foundry.lake import default_lake_root, persist_events  # noqa: E402
from foundry.openwaters import map_openwaters_vessel_record  # noqa: E402
from foundry.osint_consolidation import ingest_position  # noqa: E402
from foundry.osint_sources import PositionRecord  # noqa: E402
from foundry.paths import data_root, production_event_log_path  # noqa: E402
from foundry.provenance import normalize_source_id  # noqa: E402
from foundry.storage import identity_service_for_log  # noqa: E402

OPENWATERS_SOURCE_ID = normalize_source_id("openwaters-vessels-vn-scs")


def _read_records(input_root: Path) -> tuple[list[dict[str, Any]], int]:
    records: list[dict[str, Any]] = []
    invalid_lines = 0
    for path in sorted(input_root.glob("*/records/openwaters-vessels-vn-scs.jsonl")):
        with path.open(encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, start=1):
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    invalid_lines += 1
                    continue
                if not isinstance(row, dict):
                    invalid_lines += 1
                    continue
                row.setdefault("_archive_path", str(path))
                row.setdefault("_archive_line", line_number)
                records.append(row)
    return records, invalid_lines


def _deduplicate_positions(
    records: list[dict[str, Any]],
) -> tuple[list[PositionRecord], int, tuple[str, ...]]:
    """Merge repeated archived copies of the same point and flag core conflicts."""
    positions_by_id = {}
    duplicate_rows = 0
    conflicts: set[str] = set()
    for record in records:
        position = map_openwaters_vessel_record(record)
        if position is None:
            continue
        previous = positions_by_id.get(position.position_record_id)
        if previous is None:
            positions_by_id[position.position_record_id] = position
            continue

        duplicate_rows += 1
        previous_core = (
            previous.source_id,
            previous.source_record_id,
            previous.external_namespace,
            previous.external_id,
            previous.observed_at,
            previous.location_iri,
        )
        position_core = (
            position.source_id,
            position.source_record_id,
            position.external_namespace,
            position.external_id,
            position.observed_at,
            position.location_iri,
        )
        if previous_core != position_core:
            conflicts.add(position.position_record_id)
            continue

        measurements = {
            str(item["name"]): dict(item)
            for item in previous.measurements
            if isinstance(item.get("name"), str)
        }
        measurements.update(
            {
                str(item["name"]): dict(item)
                for item in position.measurements
                if isinstance(item.get("name"), str)
            }
        )
        positions_by_id[position.position_record_id] = replace(
            position,
            measurements=tuple(measurements[name] for name in sorted(measurements)),
        )

    positions = [positions_by_id[key] for key in sorted(positions_by_id)]
    return positions, duplicate_rows, tuple(sorted(conflicts))


def _openwaters_events(log: EventLog) -> list:
    """Return all Open Waters event-log rows for idempotent lake reconciliation."""
    events = []
    for event in log.iter_all():
        payload = event.payload
        if event.event_type in {"EntityCreated", "SourceRecordMatched"}:
            matched = payload.get("source_id") == OPENWATERS_SOURCE_ID
        elif event.event_type == "AssertionMade":
            matched = OPENWATERS_SOURCE_ID in payload.get("source_ids", [])
        elif event.event_type in {EVENT_TYPE_REVIEW_QUEUED, EVENT_TYPE_REVIEW_RESOLVED}:
            matched = payload.get("external_source") == "openwaters-vessel-key"
        else:
            matched = False
        if matched:
            events.append(event)
    return events


def _dismiss_resolved_openwaters_reviews(
    log: EventLog, identity: IdentityService, external_ids: set[str]
) -> int:
    """Dismiss stale review events once their exact source key is registered."""
    queued = {}
    dismissed = set()
    for event in log.iter_all():
        if event.event_type == EVENT_TYPE_REVIEW_QUEUED:
            if event.payload.get("external_source") == "openwaters-vessel-key":
                queued[event.event_id] = event
        elif event.event_type == EVENT_TYPE_REVIEW_RESOLVED:
            dismissed.add(event.payload.get("review_event_id"))

    resolutions = []
    for review_id, event in queued.items():
        if review_id in dismissed:
            continue
        external_id = event.payload.get("external_id")
        if (
            not isinstance(external_id, str)
            or external_id not in external_ids
            or not identity.store.external_owners("openwaters-vessel-key", external_id)
        ):
            continue
        resolutions.append(
            make_event(
                EVENT_TYPE_REVIEW_RESOLVED,
                {
                    "review_event_id": review_id,
                    "action": "dismiss",
                    "external_source": "openwaters-vessel-key",
                    "external_id": external_id,
                    "reason": "source identity key was ingested successfully",
                    "actor": "openwaters-vessel-ingest",
                },
            )
        )
    if resolutions:
        log.extend(resolutions)
    return len(resolutions)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input-root",
        type=Path,
        default=data_root() / "data" / "openwaters",
        help="Open Waters crawl archive root",
    )
    parser.add_argument("--log", type=Path, default=production_event_log_path())
    parser.add_argument("--lake", type=Path, default=None)
    parser.add_argument("--no-lake", action="store_true", help="skip the lake write")
    parser.add_argument("--dry-run", action="store_true", help="parse and count without writing")
    args = parser.parse_args()

    input_root = args.input_root.expanduser()
    rows, invalid_lines = _read_records(input_root)
    positions, duplicate_rows, conflicts = _deduplicate_positions(rows)
    print(
        f"archives: {input_root} | records: {len(rows)} "
        f"| mapped positions: {len(positions) + duplicate_rows} "
        f"| unique positions: {len(positions)} | duplicate archive rows: {duplicate_rows} "
        f"| conflicting position IDs: {len(conflicts)} | invalid JSON rows: {invalid_lines}"
    )
    if conflicts:
        print("conflicts: " + ", ".join(conflicts[:10]), file=sys.stderr)
        return 1
    if args.dry_run:
        print("dry run: event log and lake were not changed")
        return 0

    log = EventLog(args.log.expanduser())
    identity, _apply_projection = identity_service_for_log(log)
    pipeline = IngestionPipeline(
        identity=identity,
        log=log,
        ontology_path=REPO_ROOT / "ontology" / "core" / "core.ttl",
        shapes_path=REPO_ROOT / "shapes" / "core_shapes.ttl",
    )
    outcomes: Counter[str] = Counter()
    for position in positions:
        try:
            position_result = ingest_position(pipeline, position)
        except Exception as exc:  # pragma: no cover - command boundary with operator context
            outcomes["errors"] += 1
            print(
                f"{position.source_id} {position.position_record_id}: {exc}",
                file=sys.stderr,
            )
            continue
        outcomes["entities_created"] += int(position_result.entity.is_new)
        outcomes["entity_records_linked"] += 1
        assertions = (
            position_result.location_assertion,
            *position_result.classification_assertions,
        )
        outcomes["assertions_written"] += sum(not item.replayed for item in assertions)
        outcomes["classification_assertions_written"] += sum(
            not item.replayed for item in position_result.classification_assertions
        )
        outcomes["duplicates"] += int(position_result.location_assertion.replayed)
        outcomes["classification_assertions_deduplicated"] += sum(
            item.replayed for item in position_result.classification_assertions
        )
        outcomes["rejected"] += int(
            not position_result.entity.accepted or any(not item.accepted for item in assertions)
        )

    print("results: " + json.dumps(dict(sorted(outcomes.items())), sort_keys=True))
    dismissed_reviews = _dismiss_resolved_openwaters_reviews(
        log,
        identity,
        {position.external_id for position in positions},
    )
    if dismissed_reviews:
        print(f"reviews: dismissed {dismissed_reviews} stale Open Waters item(s)")
    if not args.no_lake:
        lake_root = args.lake.expanduser() if args.lake else default_lake_root()
        source_events = _openwaters_events(log)
        files = persist_events(source_events, lake_root)
        print(
            f"lake: reconciled {len(source_events)} Open Waters event(s); "
            f"wrote {sum(file.rows for file in files)} to {lake_root.resolve()}"
        )
    return 1 if outcomes["errors"] or outcomes["rejected"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
