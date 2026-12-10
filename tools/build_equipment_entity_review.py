#!/usr/bin/env python3
"""Build a provenance-bearing, candidate-only review report for equipment entities."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.provenance import normalize_source_id  # noqa: E402
from foundry.reference import (  # noqa: E402
    ReferenceError,
    ReferenceSnapshot,
    default_reference_root,
    read_reference_snapshot,
)
from foundry.reference_resolution import (  # noqa: E402
    ReferenceEntityMatchCandidate,
    propose_reference_entity_candidates,
    reference_entity_iri,
)


def _snapshot_payload(snapshot: ReferenceSnapshot) -> dict[str, object]:
    """Expose the immutable source metadata needed to reproduce a review."""
    return {
        "source_id": snapshot.info.source_id,
        "snapshot_id": snapshot.info.id,
        "source_version": snapshot.info.source_version,
        "content_sha256": snapshot.info.content_sha256,
        "rows": snapshot.info.rows,
    }


def _candidate_id(candidate: ReferenceEntityMatchCandidate) -> str:
    """Create a stable report identifier for one source-record pair."""
    payload = "\0".join(
        (
            candidate.source_entity.source_id,
            candidate.source_entity.source_record_key,
            candidate.target_entity.source_id,
            candidate.target_entity.source_record_key,
        )
    )
    return f"urn:equipment:review-candidate:{hashlib.sha256(payload.encode()).hexdigest()}"


def _entity_payload(entity) -> dict[str, object]:
    """Serialize an entity without losing source-record provenance."""
    return {
        "entity_id": reference_entity_iri(entity),
        "entity_kind": entity.entity_kind,
        "source_id": entity.source_id,
        "source_version": entity.source_version,
        "source_record_key": entity.source_record_key,
        "names": [asdict(name) for name in entity.names],
    }


def _candidate_payload(candidate: ReferenceEntityMatchCandidate) -> dict[str, object]:
    """Serialize one candidate while keeping review policy explicit."""
    return {
        "candidate_id": _candidate_id(candidate),
        "source": _entity_payload(candidate.source_entity),
        "target": _entity_payload(candidate.target_entity),
        "match_status": "candidate",
        "review_required": candidate.review_required,
        "candidate_method": candidate.candidate_method,
        "ranking_score": candidate.ranking_score,
        "ranking_score_is_probability": False,
        "mapping_basis": candidate.mapping_basis,
        "evidence_locator": candidate.evidence_locator,
        "retrieved_at": candidate.retrieved_at,
    }


def build_report(
    *,
    root: Path,
    source_id: str,
    target_id: str,
    source_snapshot: str | None,
    target_snapshot: str | None,
    source_kinds: frozenset[str] | None,
    target_kinds: frozenset[str] | None,
    minimum_similarity: float,
    max_candidates: int,
) -> dict[str, object]:
    """Read two verified snapshots and build a bounded review report."""
    source = read_reference_snapshot(root, normalize_source_id(source_id), source_snapshot)
    target = read_reference_snapshot(root, normalize_source_id(target_id), target_snapshot)
    candidates = propose_reference_entity_candidates(
        source.entities,
        target.entities,
        source_kinds=source_kinds,
        target_kinds=target_kinds,
        minimum_similarity=minimum_similarity,
    )
    selected = candidates[:max_candidates]
    return {
        "report_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "policy": {
            "source_kinds": sorted(source_kinds) if source_kinds is not None else None,
            "target_kinds": sorted(target_kinds) if target_kinds is not None else None,
            "minimum_similarity": minimum_similarity,
            "match_status": "candidate",
            "review_required": True,
            "canonical_merge_performed": False,
        },
        "source": _snapshot_payload(source),
        "target": _snapshot_payload(target),
        "candidate_count": len(candidates),
        "returned_count": len(selected),
        "truncated": len(selected) < len(candidates),
        "candidates": [_candidate_payload(candidate) for candidate in selected],
    }


def main() -> int:
    """Write or print a candidate-only cross-source entity review report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--source-snapshot")
    parser.add_argument("--target-id", required=True)
    parser.add_argument("--target-snapshot")
    parser.add_argument("--source-kind", action="append", dest="source_kinds")
    parser.add_argument("--target-kind", action="append", dest="target_kinds")
    parser.add_argument("--minimum-similarity", type=float, default=0.5)
    parser.add_argument("--max-candidates", type=int, default=100_000)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 0.0 <= args.minimum_similarity <= 1.0:
        parser.error("--minimum-similarity must be between zero and one")
    if not 1 <= args.max_candidates <= 100_000:
        parser.error("--max-candidates must be between 1 and 100000")
    if normalize_source_id(args.source_id) == normalize_source_id(args.target_id):
        parser.error("source-id and target-id must identify different reference sources")

    try:
        report = build_report(
            root=args.root.expanduser().resolve(),
            source_id=args.source_id,
            target_id=args.target_id,
            source_snapshot=args.source_snapshot,
            target_snapshot=args.target_snapshot,
            source_kinds=frozenset(args.source_kinds) if args.source_kinds else None,
            target_kinds=frozenset(args.target_kinds) if args.target_kinds else None,
            minimum_similarity=args.minimum_similarity,
            max_candidates=args.max_candidates,
        )
    except (OSError, ReferenceError, ValueError) as exc:
        parser.error(str(exc))

    encoded = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        output = args.output.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(encoded, encoding="utf-8")
        print(
            f"wrote {output}; candidates={report['candidate_count']}; "
            f"returned={report['returned_count']}"
        )
    else:
        print(encoded, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
