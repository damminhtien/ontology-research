"""Seed a small event log for the Ontology Console Data Monitor view.

Runs the real ingestion pipeline end-to-end: entities, location observations,
and one deliberately rejected record so the console shows the review path too.

Usage: .venv/bin/python tools/seed_console_data.py [--force]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.events import EventLog
from foundry.identity import IdentityService
from foundry.ingestion import IngestionPipeline

DEFAULT_LOG = REPO_ROOT / "data" / "events.jsonl"

SOURCE_REGISTRY = "https://data.example/source/gov-registry"
SOURCE_SAT = "https://data.example/source/sat-pass-0820"
LOC_CAM_RANH = "https://data.example/entity/loc-cam-ranh"


def main() -> int:
    """Seed the demo event log."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="overwrite an existing log")
    args = parser.parse_args()

    log_path = DEFAULT_LOG
    if log_path.exists() or any(log_path.parent.glob(f"{log_path.name}*")):
        if not args.force:
            print(f"{log_path} already exists; use --force to overwrite.")
            return 0
        for p in log_path.parent.glob(f"{log_path.name}*"):
            p.unlink(missing_ok=True)

    pipeline = IngestionPipeline(
        identity=IdentityService(),
        log=EventLog(log_path),
        ontology_path=REPO_ROOT / "ontology" / "core" / "core.ttl",
        shapes_path=REPO_ROOT / "shapes" / "core_shapes.ttl",
    )

    entities = (
        ("Coast Guard Region 4", "Organization", "wikidata", "Q1001"),
        ("Maritime Headquarters", "Organization", "wikidata", "Q1002"),
        ("Patrol Vessel Alpha", "Platform", "imo", "9000001"),
        ("Maritime Cutter Bravo", "Platform", "imo", "9000002"),
        ("Cam Ranh Naval Base", "Facility", "wikidata", "Q1003"),
        ("Da Nang Coastal Station", "Facility", "wikidata", "Q1004"),
        ("Hai Phong Port Facility", "Facility", "wikidata", "Q1005"),
        ("KN 290 Fisheries Ship", "Platform", "imo", "9000003"),
    )

    for i, (name, entity_type, ext_src, ext_id) in enumerate(entities, 1):
        result = pipeline.ingest_entity(
            name=name,
            entity_type=entity_type,
            source_id=SOURCE_REGISTRY,
            record_id=f"rec-{i:03d}",
            external_source=ext_src,
            external_id=ext_id,
        )
        status = "accepted " if result.accepted else "rejected "
        print(f"{status}{name} -> {result.canonical_id}")

    loc_hanoi = "https://data.example/entity/loc-hanoi"
    loc_danang = "https://data.example/entity/loc-danang"
    loc_haiphong = "https://data.example/entity/loc-haiphong"

    observations = (
        ("Patrol Vessel Alpha", LOC_CAM_RANH, "2026-08-20T03:00:00Z"),
        ("Maritime Cutter Bravo", loc_hanoi, "2026-08-21T09:30:00Z"),
        ("Cam Ranh Naval Base", LOC_CAM_RANH, "2026-08-01T00:00:00Z"),
        ("Da Nang Coastal Station", loc_danang, "2026-08-01T00:00:00Z"),
        ("Hai Phong Port Facility", loc_haiphong, "2026-08-01T00:00:00Z"),
        ("KN 290 Fisheries Ship", loc_danang, "2026-08-22T08:00:00Z"),
    )

    for platform, loc_uri, at_time in observations:
        is_platform = any(k in platform for k in ("Vessel", "Ship", "Cutter"))
        result = pipeline.ingest_location_observation(
            entity_name=platform,
            entity_type="Platform" if is_platform else "Facility",
            location_uri=loc_uri,
            valid_from=at_time,
            source_ids=[SOURCE_SAT],
            confidence=0.9,
        )
        status = "accepted " if result.accepted else "rejected "
        print(f"{status}observation of {platform}")

    # Deliberate review queue entry: same name from different source with different ID
    rejected = pipeline.ingest_entity(
        name="Patrol Vessel Alpha",
        entity_type="Platform",
        source_id="https://data.example/source/ais-stream",
        record_id="ais-record-pva",
        external_source="mmsi",
        external_id="574000001",
    )
    print(f"rejected (expected) review queue entry: {rejected.reason.splitlines()[0]}")

    events = EventLog(log_path).read_all()
    print(f"\nSeeded {len(events)} events into {log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
