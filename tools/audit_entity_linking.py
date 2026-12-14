#!/usr/bin/env python3
"""Summarize event-level identity links and AIS reference enrichment."""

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
LOCATED_AT = "https://damminhtien.github.io/ontology-research/ontology/core#locatedAt"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from foundry.events import EventLog  # noqa: E402
from foundry.paths import production_event_log_path, reference_path  # noqa: E402
from foundry.reference import read_reference_snapshot  # noqa: E402
from foundry.reference_query import MemoryReferenceReadModel  # noqa: E402
from foundry.reference_resolution import REFERENCE_RESOLUTION_SOURCE_ID  # noqa: E402
from foundry.reference_sources.ais_types import AIS_SCHEME_ID, ITU_SOURCE_ID  # noqa: E402
from foundry.vehicle_enrichment import (  # noqa: E402
    VEHICLE_REPORTED_CLASSIFICATION_CODE,
    vehicle_reference_enrichment,
)


def audit(log_path: Path, root: Path) -> dict:
    """Count events and evaluate observed AIS codes on verified reference snapshots."""
    itu = read_reference_snapshot(root, ITU_SOURCE_ID)
    resolution = read_reference_snapshot(root, REFERENCE_RESOLUTION_SOURCE_ID)
    lookup = MemoryReferenceReadModel([itu, resolution])
    events = Counter()
    predicates = Counter()
    sources = Counter()
    match_evidence = Counter()
    match_sources = Counter()
    review_actions = Counter()
    records = defaultdict(list)
    classifications = []
    locations = []
    superseded = set()
    digest = hashlib.sha256()
    checkpoint = 0
    times = []
    for event in EventLog(log_path).iter_all():
        data = event.payload
        checkpoint = event.sequence or checkpoint + 1
        digest.update(json.dumps(asdict(event), sort_keys=True, ensure_ascii=False).encode())
        digest.update(b"\n")
        events[event.event_type] += 1
        times.append(event.occurred_at)
        if event.event_type in {"EntityCreated", "SourceRecordMatched"}:
            entity_id = data.get("entity_id")
            if entity_id:
                records[entity_id].append(
                    {
                        "sequence": checkpoint,
                        "event_type": event.event_type,
                        "source_id": data.get("source_id"),
                        "evidence_type": (data.get("identity_evidence") or {}).get("type"),
                    }
                )
            if event.event_type == "SourceRecordMatched":
                match_evidence[(data.get("identity_evidence") or {}).get("type", "missing")] += 1
                match_sources[data.get("source_id", "missing")] += 1
        elif event.event_type == "ResolutionReviewResolved":
            review_actions[data.get("action", "missing")] += 1
        elif event.event_type == "AssertionSuperseded":
            superseded.add(data.get("assertion_id"))
        elif event.event_type == "AssertionMade":
            if data.get("supersedes"):
                superseded.add(data["supersedes"])
            predicate = data.get("predicate_iri", "missing")
            predicates[predicate] += 1
            sources.update(set(data.get("source_ids") or ()))
            if predicate == VEHICLE_REPORTED_CLASSIFICATION_CODE:
                classifications.append((checkpoint, data))
            elif predicate == LOCATED_AT:
                locations.append((checkpoint, data))

    matched_entities = [
        rows
        for rows in records.values()
        if any(x["event_type"] == "SourceRecordMatched" for x in rows)
    ]
    multi_source = [rows for rows in records.values() if len({x["source_id"] for x in rows}) > 1]
    linked_example = next(
        (
            rows
            for rows in multi_source
            if any(x["evidence_type"] == "authoritative_identifier" for x in rows)
        ),
        [],
    )
    active = [
        (seq, row)
        for seq, row in classifications
        if row.get("assertion_id") not in superseded and row.get("status", "asserted") == "asserted"
    ]
    by_code = Counter()
    exact_results = Counter()
    attribution_complete = 0
    case = None
    case_subject = None
    cached = {}
    for sequence, row in active:
        code = row.get("object", {}).get("value")
        result = vehicle_reference_enrichment([row], lookup)
        items = result["classifications"]
        status = items[0]["status"] if len(items) == 1 else "missing_or_multiple"
        exact_results[status] += 1
        by_code[str(code)] += 1
        has_locator = any(
            ev.get("source_id") in row.get("source_ids", []) and bool(ev.get("locator"))
            for ev in row.get("evidence", [])
            if isinstance(ev, dict)
        )
        attribution_complete += int(has_locator)
        if status == "resolved" and items[0].get("scheme_id") == AIS_SCHEME_ID:
            cached[str(code)] = len(items[0].get("model_candidates", []))
        if code == "70" and case is None:
            case_subject = row.get("subject_id")
            case = {
                "event_sequence": sequence,
                "assertion_id": row.get("assertion_id"),
                "source_id": (row.get("source_ids") or [None])[0],
                "valid_from": row.get("valid_from"),
                "valid_until": row.get("valid_until"),
                "code": code,
                "scheme_id": items[0].get("scheme_id") if items else None,
                "status": status,
                "concept_ids": [
                    concept["concept_id"] for item in items for concept in item["concepts"]
                ],
                "model_candidates": len(result["model_candidates"]),
                "asserted_models": len(result["asserted_models"]),
                "source_evidence_with_locator": has_locator,
            }
    location_case = next(
        (
            {
                "event_sequence": seq,
                "object_kind": row.get("object", {}).get("kind"),
                "valid_from": row.get("valid_from"),
                "valid_until": row.get("valid_until"),
                "source_ids": row.get("source_ids", []),
            }
            for seq, row in locations
            if case
            and case_subject
            and row.get("subject_id") == case_subject
            and row.get("valid_from") == case["valid_from"]
            and row.get("valid_until") == case["valid_until"]
            and row.get("assertion_id") not in superseded
            and row.get("status", "asserted") == "asserted"
        ),
        None,
    )
    return {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "scope": (
            "committed event stream and latest ITU and resolution snapshots; "
            "event counts are not accuracy estimates"
        ),
        "event_log": {
            "basename": log_path.name,
            "checkpoint_sequence": checkpoint,
            "normalized_event_stream_sha256": digest.hexdigest(),
            "first_event_time": min(times) if times else None,
            "last_event_time": max(times) if times else None,
            "event_counts": dict(sorted(events.items())),
        },
        "identity": {
            "source_record_matched_events": events["SourceRecordMatched"],
            "matched_events_by_evidence": dict(sorted(match_evidence.items())),
            "matched_events_by_source": dict(sorted(match_sources.items())),
            "distinct_entity_ids_with_match_events": len(matched_entities),
            "entity_ids_with_multiple_identity_event_sources": len(multi_source),
            "review_resolved_actions": dict(sorted(review_actions.items())),
            "merge_events": events["EntityMerged"],
            "split_events": events["EntitySplit"],
            "case_identity_event_chain": linked_example,
        },
        "assertions": {
            "made_by_predicate": dict(sorted(predicates.items())),
            "made_by_source": dict(sorted(sources.items())),
        },
        "ais": {
            "itu_snapshot": {"id": itu.info.id, "sha256": itu.info.content_sha256},
            "crosswalk_snapshot": {
                "id": resolution.info.id,
                "sha256": resolution.info.content_sha256,
            },
            "active_assertions": len(active),
            "distinct_codes": len(by_code),
            "counts_by_code": dict(sorted(by_code.items())),
            "resolution_status": dict(sorted(exact_results.items())),
            "assertions_with_source_locator": attribution_complete,
            "distinct_resolved_codes_with_crosswalk_candidates": sum(
                n > 0 for n in cached.values()
            ),
            "case_code_70": case,
            "case_location_at_same_time": location_case,
        },
    }


def main() -> int:
    """Write the evidence inventory and selected reproducible examples."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, default=production_event_log_path())
    parser.add_argument("--reference-root", type=Path, default=reference_path())
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = audit(args.log.expanduser(), args.reference_root.expanduser())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.output} at event checkpoint {report['event_log']['checkpoint_sequence']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
