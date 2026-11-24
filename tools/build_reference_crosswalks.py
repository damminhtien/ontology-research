"""Build candidate-only vehicle model crosswalks from reference snapshots."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.provenance import normalize_source_id
from foundry.reference import (
    default_reference_root,
    read_reference_snapshot,
    write_reference_snapshot,
)
from foundry.reference_resolution import propose_vehicle_model_crosswalks


def main() -> int:
    """Read two normalized source snapshots and publish review candidates."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--source-id", default="icao-doc8643")
    parser.add_argument("--source-snapshot", help="source snapshot ID; defaults to latest")
    parser.add_argument("--target-id", default="wikidata")
    parser.add_argument("--target-snapshot", help="target snapshot ID; defaults to latest")
    parser.add_argument("--scheme-id", help="limit source concepts to one identifier scheme")
    args = parser.parse_args()

    root = args.root.expanduser().resolve()
    source_id = normalize_source_id(args.source_id)
    target_id = normalize_source_id(args.target_id)
    if source_id == target_id:
        parser.error("source-id and target-id must identify different reference sources")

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
    models = tuple(entity for entity in target.entities if entity.entity_kind == "vehicle_model")
    if not concepts:
        parser.error(f"no concepts found in {source.info.source_id} for the selected scheme")
    if not models:
        parser.error(f"no vehicle models found in {target.info.source_id}")

    candidates = propose_vehicle_model_crosswalks(concepts, models)
    if not candidates:
        print(
            f"No model candidates: concepts={len(concepts)}, models={len(models)}; "
            "no empty snapshot published"
        )
        return 0

    assertions = tuple(
        assertion for candidate in candidates for assertion in candidate.to_assertions()
    )
    snapshot = write_reference_snapshot(assertions, root=root)
    print(
        f"Candidate crosswalks={len(candidates)}; assertions={len(assertions)}; "
        f"snapshot={snapshot.id}; source={source.info.source_id}@{source.info.id}; "
        f"target={target.info.source_id}@{target.info.id}; all mappings require review"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
