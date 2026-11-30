"""Build candidate-only vehicle model crosswalks from reference snapshots."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.provenance import normalize_source_id
from foundry.reference import (
    ReferenceError,
    default_reference_root,
    read_reference_snapshot,
    write_reference_snapshot,
)
from foundry.reference_contracts import ReferenceAssertion, ReferenceQualifier
from foundry.reference_resolution import (
    REFERENCE_RESOLUTION_SOURCE_ID,
    REFERENCE_RESOLUTION_SOURCE_VERSION,
    VEHICLE_FROM_SOURCE,
    VEHICLE_MATCH_STATUS,
    VEHICLE_TO_SOURCE,
    propose_reference_concept_crosswalks,
    propose_vehicle_model_crosswalks,
)


def main() -> int:
    """Read two normalized snapshots and publish pair-scoped review candidates."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--source-id", default="icao-doc8643")
    parser.add_argument("--source-snapshot", help="source snapshot ID; defaults to latest")
    parser.add_argument("--target-id", default="wikidata")
    parser.add_argument("--target-snapshot", help="target snapshot ID; defaults to latest")
    parser.add_argument("--scheme-id", help="limit source concepts to one identifier scheme")
    parser.add_argument(
        "--target-kind",
        choices=("vehicle-model", "concept"),
        default="vehicle-model",
        help="target records to compare; concept links remain review-only",
    )
    parser.add_argument(
        "--target-scheme-id", help="limit target concepts to one classification scheme"
    )
    args = parser.parse_args()

    root = args.root.expanduser().resolve()
    source_id = normalize_source_id(args.source_id)
    target_id = normalize_source_id(args.target_id)
    if source_id == target_id:
        parser.error("source-id and target-id must identify different reference sources")
    if args.target_kind != "concept" and args.target_scheme_id:
        parser.error("--target-scheme-id requires --target-kind concept")

    try:
        source = read_reference_snapshot(root, source_id, args.source_snapshot)
        target = read_reference_snapshot(root, target_id, args.target_snapshot)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))

    concepts = tuple(
        concept
        for concept in source.concepts
        if args.scheme_id is None or concept.scheme_id == args.scheme_id
    )
    if not concepts:
        parser.error(f"no concepts found in {source.info.source_id} for the selected scheme")
    if args.target_kind == "vehicle-model":
        target_records = tuple(
            entity for entity in target.entities if entity.entity_kind == "vehicle_model"
        )
        if not target_records:
            parser.error(f"no vehicle models found in {target.info.source_id}")
        candidates = propose_vehicle_model_crosswalks(concepts, target_records)
    else:
        target_records = tuple(
            concept
            for concept in target.concepts
            if args.target_scheme_id is None or concept.scheme_id == args.target_scheme_id
        )
        if not target_records:
            parser.error(
                f"no target concepts found in {target.info.source_id} for the selected scheme"
            )
        candidates = propose_reference_concept_crosswalks(concepts, target_records)
    if not candidates:
        print(
            f"No {args.target_kind} candidates: concepts={len(concepts)}, "
            f"targets={len(target_records)}; "
            "no empty snapshot published"
        )
        return 0

    candidate_assertions = tuple(
        assertion for candidate in candidates for assertion in candidate.to_assertions()
    )
    candidate_assertions = _add_input_snapshot_ids(
        candidate_assertions, source.info.id, target.info.id
    )
    try:
        existing = read_reference_snapshot(root, REFERENCE_RESOLUTION_SOURCE_ID)
    except ReferenceError:
        existing_assertions = ()
    else:
        existing_assertions = existing.assertions
    preserved = _preserve_other_pairs(
        existing_assertions,
        source_id=source.info.source_id,
        target_id=target.info.source_id,
    )
    assertions = tuple(
        sorted(
            (
                *preserved,
                *candidate_assertions,
            ),
            key=lambda assertion: assertion.source_record_key,
        )
    )
    snapshot = write_reference_snapshot(assertions, root=root)
    print(
        f"Candidate crosswalks={len(candidates)}; assertions={len(assertions)}; "
        f"snapshot={snapshot.id}; source={source.info.source_id}@{source.info.id}; "
        f"target={target.info.source_id}@{target.info.id}; target_kind={args.target_kind}; "
        "all mappings require review"
    )
    return 0


def _add_input_snapshot_ids(
    assertions: tuple[ReferenceAssertion, ...], source_snapshot_id: str, target_snapshot_id: str
) -> tuple[ReferenceAssertion, ...]:
    """Record the exact input snapshots used to rank each candidate group."""
    result = []
    for assertion in assertions:
        if assertion.predicate != VEHICLE_MATCH_STATUS:
            result.append(assertion)
            continue
        result.append(
            replace(
                assertion,
                qualifiers=(
                    *assertion.qualifiers,
                    ReferenceQualifier("sourceSnapshotId", source_snapshot_id),
                    ReferenceQualifier("targetSnapshotId", target_snapshot_id),
                ),
            )
        )
    return tuple(result)


def _preserve_other_pairs(
    assertions: tuple[ReferenceAssertion, ...], *, source_id: str, target_id: str
) -> tuple[ReferenceAssertion, ...]:
    """Keep existing crosswalk groups except the source/target pair being rebuilt."""
    from_sources: dict[str, str] = {}
    to_sources: dict[str, str] = {}
    for assertion in assertions:
        if assertion.object_kind != "entity" or assertion.object_id is None:
            continue
        if assertion.predicate == VEHICLE_FROM_SOURCE:
            from_sources[assertion.subject] = assertion.object_id
        elif assertion.predicate == VEHICLE_TO_SOURCE:
            to_sources[assertion.subject] = assertion.object_id

    replaced_subjects = {
        subject
        for subject, candidate_source_id in from_sources.items()
        if candidate_source_id == source_id and to_sources.get(subject) == target_id
    }
    retained = []
    for assertion in assertions:
        if assertion.subject in replaced_subjects:
            continue
        if assertion.source_version != REFERENCE_RESOLUTION_SOURCE_VERSION:
            assertion = replace(assertion, source_version=REFERENCE_RESOLUTION_SOURCE_VERSION)
        if assertion.predicate == VEHICLE_MATCH_STATUS and not {
            qualifier.name for qualifier in assertion.qualifiers
        }.issuperset({"sourceSnapshotId", "targetSnapshotId"}):
            # Legacy groups have no reliable record of which source snapshot
            # produced them. Keep them visible, but make monitoring flag them
            # for regeneration instead of assigning current snapshot IDs.
            assertion = replace(
                assertion,
                qualifiers=(
                    *assertion.qualifiers,
                    ReferenceQualifier("sourceSnapshotId", "unverified"),
                    ReferenceQualifier("targetSnapshotId", "unverified"),
                ),
            )
        retained.append(assertion)
    return tuple(retained)


if __name__ == "__main__":
    raise SystemExit(main())
