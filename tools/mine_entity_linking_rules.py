#!/usr/bin/env python3
"""Mine bounded source-record identity candidates with ontology-scoped rules."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from foundry.events import EventLog  # noqa: E402
from foundry.linking_rules import (  # noqa: E402
    candidate_fingerprint,
    event_records,
    mine_candidates,
    reference_records,
)
from foundry.paths import production_event_log_path, reference_path  # noqa: E402
from foundry.reference import read_reference_snapshot  # noqa: E402

REFERENCE_SOURCES = (
    "itu-r-m1371",
    "wikidata",
    "faa-aircraft-reference",
    "icao-doc8643-mirror-github",
)


def run(
    log_path: Path, root: Path, *, max_block_size: int, max_pairs: int
) -> tuple[dict, list[dict]]:
    """Mine one stable event-log snapshot and return a privacy-preserving report."""
    checkpoint = 0
    event_count = 0
    digest = hashlib.sha256()

    def events():
        nonlocal checkpoint, event_count
        for event in EventLog(log_path).iter_all():
            checkpoint = event.sequence or checkpoint + 1
            event_count += 1
            digest.update(json.dumps(asdict(event), ensure_ascii=False, sort_keys=True).encode())
            digest.update(b"\n")
            yield event

    records = event_records(events())
    snapshots = [read_reference_snapshot(root, source) for source in REFERENCE_SOURCES]
    records.extend(reference_records(snapshots))
    result = mine_candidates(records, max_block_size=max_block_size, max_pairs=max_pairs)
    candidates = result.pop("candidates")
    return {
        "report_version": 1,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "scope": (
            "Equality patterns proposed from ontology/source fields and applied to "
            "identity events, Open Waters location evidence, and reference records; "
            "review candidates only"
        ),
        "input": {
            "basename": log_path.name,
            "checkpoint_sequence": checkpoint,
            "events": event_count,
            "normalized_event_stream_sha256": digest.hexdigest(),
            "reference_snapshots": [
                {
                    "source_id": snapshot.info.source_id,
                    "snapshot_id": snapshot.info.id,
                    "content_sha256": snapshot.info.content_sha256,
                }
                for snapshot in snapshots
            ],
        },
        "limits": {"max_block_size": max_block_size, "max_unique_pairs": max_pairs},
        "result": {**result, "candidate_sha256": candidate_fingerprint(candidates)},
        "limitations": [
            "Rule patterns are ontology-guided hypotheses; counts measure candidate support, "
            "not identity precision.",
            "Records are event versions and may repeat a single source record or canonical entity.",
            "Recorded entity IDs are historical event payloads, not current merge/split "
            "projections; superseded assertions are not filtered.",
            "Event mappings use source identity and Open Waters reported-identity fields; "
            "reference mappings use only explicitly reported labels, scheme and code.",
            "Oversized blocks are omitted and counted; this candidate set is not an "
            "exhaustive entity census.",
            "No rules execute a MATCH, relation assertion, cannot-link or merge.",
            "Candidate generation does not enforce cannot-link, time validity or identifier reuse; "
            "all require independent checks before any identity decision.",
            "Co-occurring rule patterns can share fields and are not independent evidence.",
            "This run has no independent same-entity labels and does not estimate "
            "correctness or recall.",
        ],
    }, candidates


def main() -> int:
    """Run the offline miner and write a report with an optional local review queue."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, default=production_event_log_path())
    parser.add_argument("--reference-root", type=Path, default=reference_path())
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--review-queue", type=Path)
    parser.add_argument("--max-block-size", type=int, default=100)
    parser.add_argument("--max-pairs", type=int, default=100_000)
    args = parser.parse_args()
    if args.review_queue is not None and args.review_queue.exists():
        parser.error("review queue already exists; choose a new path")
    try:
        report, candidates = run(
            args.log.expanduser(),
            args.reference_root.expanduser(),
            max_block_size=args.max_block_size,
            max_pairs=args.max_pairs,
        )
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.review_queue is not None:
        args.review_queue.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(args.review_queue, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            for candidate in candidates:
                stream.write(json.dumps(candidate, ensure_ascii=False, sort_keys=True) + "\n")
    print(
        f"wrote {args.output}: checkpoint={report['input']['checkpoint_sequence']}, "
        f"records={report['result']['records']}, "
        f"candidates={report['result']['unique_candidate_pairs']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
