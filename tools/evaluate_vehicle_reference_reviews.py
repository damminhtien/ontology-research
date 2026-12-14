#!/usr/bin/env python3
"""Freeze and score reference crosswalk and vessel classification review datasets."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from foundry.events import EventLog  # noqa: E402
from foundry.openwaters import map_openwaters_vessel_record  # noqa: E402
from foundry.paths import data_root, production_event_log_path, reference_path  # noqa: E402
from foundry.reference import read_reference_snapshot  # noqa: E402
from foundry.reference_query import MemoryReferenceReadModel  # noqa: E402
from foundry.reference_resolution import (  # noqa: E402
    REFERENCE_RESOLUTION_SOURCE_ID,
    reference_entity_iri,
)
from foundry.reference_sources.ais_types import AIS_SCHEME_ID, ITU_SOURCE_ID  # noqa: E402
from foundry.vehicle_enrichment import (  # noqa: E402
    VEHICLE_REPORTED_CLASSIFICATION_CODE,
    vehicle_reference_enrichment,
)
from tools.vehicle_reference_review import (  # noqa: E402
    FAMILIES,
    SEED,
    ais_group,
    case_id,
    score_crosswalks,
    score_vessels,
    select_crosswalks,
    valid_imo,
)

DEFAULT_DIR = data_root() / "evaluations" / "vehicle-reference-adjudication-v1"
RESOLUTION_SNAPSHOT = "snap-20261130T153335Z-46080584"


def digest(path: Path) -> str:
    """Return the SHA-256 of a file."""
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def write_json(path: Path, value: object) -> None:
    """Write a reproducible JSON artifact."""
    path.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    """Write review rows as JSON Lines."""
    with path.open("w", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    """Read a review file if it exists."""
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def _snapshot(root: Path, source: str, snapshot_id: str):
    return read_reference_snapshot(root, source, snapshot_id)


def crosswalk_sample(root: Path, snapshot_id: str) -> tuple[list[dict], dict, list[dict]]:
    """Pin candidates and their exact source and target reference records."""
    resolution = _snapshot(root, REFERENCE_RESOLUTION_SOURCE_ID, snapshot_id)
    rows = MemoryReferenceReadModel._build_crosswalks(resolution.assertions)
    cache = {}
    for row in rows:
        qualifiers = {item["name"]: item["value"] for item in row.get("review", [])}
        if row.get("match_status") != "candidate" or row.get("from_source") not in FAMILIES:
            raise ValueError("unexpected candidate in resolution snapshot")
        for source, version in (
            (row["from_source"], qualifiers["sourceSnapshotId"]),
            (row["to_source"], qualifiers["targetSnapshotId"]),
        ):
            if (source, version) not in cache:
                cache[(source, version)] = _snapshot(root, source, version)
    records = {}
    for snapshot in cache.values():
        for concept in snapshot.concepts:
            records[(snapshot.info.id, concept.concept_id)] = asdict(concept)
        for entity in snapshot.entities:
            records[(snapshot.info.id, reference_entity_iri(entity))] = asdict(entity)
    population = []
    for row in rows:
        q = {item["name"]: item["value"] for item in row["review"]}
        family = FAMILIES[row["from_source"]]
        method = q["candidateMethod"]
        stratum = f"{family}/all" if family == "ais" else f"{family}/{method}"
        population.append(
            {
                "case_id": case_id("crosswalk", row["crosswalk_id"]),
                "crosswalk_id": row["crosswalk_id"],
                "stratum": stratum,
                "source_snapshot": q["sourceSnapshotId"],
                "target_snapshot": q["targetSnapshotId"],
                "source": records[(q["sourceSnapshotId"], row["source_identifier"])],
                "target": records[(q["targetSnapshotId"], row["target_entity"])],
            }
        )
    selected, counts = select_crosswalks(population)
    snapshots = [
        {"source_id": s.info.source_id, "id": s.info.id, "sha256": s.info.content_sha256}
        for s in cache.values()
    ]
    snapshots.append(
        {
            "source_id": resolution.info.source_id,
            "id": resolution.info.id,
            "sha256": resolution.info.content_sha256,
        }
    )
    return selected, counts, sorted(snapshots, key=lambda row: row["source_id"])


def vessel_cases(archive: Path, log_path: Path, root: Path, itu_id: str):
    """Choose the latest observation per checksum-valid IMO and resolve its code."""
    by_position = defaultdict(list)
    files = sorted(archive.glob("*/records/openwaters-vessels-vn-scs.jsonl"))
    if not files:
        raise ValueError("no Open Waters archive files found")
    for path in files:
        for record in read_jsonl(path):
            pos = map_openwaters_vessel_record(record)
            if pos is None:
                continue
            props = record["raw_record"]["properties"]
            imo = valid_imo(props.get("imo"))
            if imo is None:
                continue
            codes = [signal.code for signal in pos.reported_classifications]
            by_position[pos.position_record_id].append(
                {
                    "imo": imo,
                    "mmsi": str(props.get("mmsi", "")),
                    "name": str(props.get("name") or ""),
                    "observed_at": pos.observed_at,
                    "codes": codes,
                }
            )
    observations = defaultdict(list)
    for position_id, copies in by_position.items():
        unique = {json.dumps(item, sort_keys=True) for item in copies}
        if len(unique) == 1:
            row = copies[0]
            observations[row["imo"]].append({**row, "position_id": position_id})
    events = []
    active = {}
    superseded = set()
    checkpoint = 0
    for event in EventLog(log_path).iter_all():
        checkpoint = event.sequence or checkpoint + 1
        payload = event.payload
        if event.event_type == "AssertionSuperseded":
            superseded.add(payload.get("assertion_id"))
        if event.event_type != "AssertionMade":
            continue
        if payload.get("supersedes"):
            superseded.add(payload["supersedes"])
        if payload.get("predicate_iri") == VEHICLE_REPORTED_CLASSIFICATION_CODE:
            active[event.idempotency_key] = payload
    active = {key: val for key, val in active.items() if val.get("assertion_id") not in superseded}
    query = MemoryReferenceReadModel([_snapshot(root, ITU_SOURCE_ID, itu_id)])
    for imo, rows in sorted(observations.items()):
        latest = max(item["observed_at"] for item in rows)
        selected = [item for item in rows if item["observed_at"] == latest]
        identities = {(item["mmsi"], item["name"].casefold()) for item in selected}
        codes = {code for item in selected for code in item["codes"]}
        assertions = []
        for item in selected:
            for code in item["codes"]:
                key = (
                    f"osint-classification:openwaters-vessels-vn-scs:{item['position_id']}:"
                    f"ship_type:{AIS_SCHEME_ID}:{code}"
                )
                if key in active:
                    assertions.append(active[key])
        classification = vehicle_reference_enrichment(assertions, query)["classifications"]
        resolved_codes = {
            entry["code"] for entry in classification if entry["status"] == "resolved"
        }
        if len(codes) == 1 and codes == resolved_codes:
            prediction = ais_group(next(iter(codes)))
            status = "resolved" if prediction != "unknown" else "unclassified_code"
        else:
            prediction, status = "unknown", "missing_ambiguous_or_unresolved"
        events.append(
            {
                "case_id": case_id("vessel", imo),
                "imo": imo,
                "names": sorted({item["name"] for item in selected if item["name"]}),
                "observed_at": latest,
                "identity_conflict": len(identities) != 1,
                "prediction_status": status,
                "predicted_group": prediction,
            }
        )
    return events, checkpoint, [{"file": str(path), "sha256": digest(path)} for path in files]


def prepare(args):
    """Create immutable input queues and their manifest."""
    directory = args.output_dir.expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    filenames = (
        "crosswalk-review.jsonl",
        "vessel-review.jsonl",
        "vessel-private.jsonl",
        "manifest.json",
    )
    if any((directory / name).exists() for name in filenames):
        raise ValueError("output already exists; choose a new directory")
    sample, populations, snapshots = crosswalk_sample(args.reference_root, args.snapshot)
    itu_id = next(s["id"] for s in snapshots if s["source_id"] == ITU_SOURCE_ID)
    vessels, checkpoint, archives = vessel_cases(
        args.archive, args.event_log, args.reference_root, itu_id
    )
    blind = [
        {
            key: value
            for key, value in row.items()
            if key not in ("predicted_group", "prediction_status")
        }
        for row in vessels
    ]
    write_jsonl(directory / filenames[0], sample)
    write_jsonl(directory / filenames[1], blind)
    write_jsonl(directory / filenames[2], vessels)
    manifest = {
        "version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "seed": SEED,
        "snapshot_id": args.snapshot,
        "snapshots": snapshots,
        "archive_files": archives,
        "event_log": str(args.event_log),
        "event_checkpoint_sequence": checkpoint,
        "population_by_stratum": populations,
        "vessels": len(vessels),
        "sample_by_stratum": dict(Counter(row["stratum"] for row in sample)),
        "files": {name: digest(directory / name) for name in filenames[:3]},
    }
    write_json(directory / filenames[3], manifest)
    print(
        json.dumps(
            {
                "sample": manifest["sample_by_stratum"],
                "vessels": len(vessels),
                "checkpoint": checkpoint,
            },
            indent=2,
        )
    )


def score(args):
    """Validate review files and produce an aggregate quality report."""
    directory = args.output_dir.expanduser()
    manifest = json.loads((directory / "manifest.json").read_text())
    for name, expected in manifest["files"].items():
        if digest(directory / name) != expected:
            raise ValueError(f"frozen input changed: {name}")
    sample = read_jsonl(directory / "crosswalk-review.jsonl")
    vessels = read_jsonl(directory / "vessel-private.jsonl")
    votes = defaultdict(list)
    evidence = defaultdict(list)
    for name, target, allowed in (
        ("crosswalk-decisions.jsonl", votes, {r["case_id"] for r in sample}),
        ("vessel-evidence.jsonl", evidence, {r["case_id"] for r in vessels}),
    ):
        for row in read_jsonl(directory / name):
            if row.get("case_id") not in allowed:
                raise ValueError(f"unknown case ID in {name}")
            target[row["case_id"]].append(row)
    result = {
        "version": 1,
        "manifest_sha256": digest(directory / "manifest.json"),
        "generated_at": datetime.now(UTC).isoformat(),
        "crosswalk": score_crosswalks(sample, manifest["population_by_stratum"], votes),
        "vessel_classification": score_vessels(vessels, evidence),
    }
    write_json(args.report, result)
    print(json.dumps(result, indent=2, sort_keys=True))


def main() -> int:
    """Execute preparation or scoring."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "score"))
    parser.add_argument("--reference-root", type=Path, default=reference_path())
    parser.add_argument("--archive", type=Path, default=data_root() / "data" / "openwaters")
    parser.add_argument("--event-log", type=Path, default=production_event_log_path())
    parser.add_argument("--snapshot", default=RESOLUTION_SNAPSHOT)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--report", type=Path, default=DEFAULT_DIR / "aggregate-report.json")
    args = parser.parse_args()
    try:
        (prepare if args.command == "prepare" else score)(args)
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
