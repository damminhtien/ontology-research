"""Build a bounded, replayable Wikidata specification snapshot for vehicle models."""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.reference import (  # noqa: E402
    WIKIDATA_SOURCE_ID,
    ReferenceError,
    default_reference_root,
    read_reference_snapshot,
)
from foundry.reference_sources.wikidata_vehicle_specs import (  # noqa: E402
    DEFAULT_MAX_MODELS,
    MAX_MODELS_PER_QUERY,
    VEHICLE_HAS_SPECIFICATION,
    build_vehicle_specification_snapshot,
    collect_wikidata_vehicle_specifications,
    load_latest_wikidata_vehicle_specifications_from_raw,
    select_vehicle_model_qids,
)
from foundry.reference_sources.wikidata_vehicles import WikidataVehicleError  # noqa: E402


def main() -> int:
    """Fetch one bounded model batch or replay its latest archived raw response."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--max-models", type=int, default=DEFAULT_MAX_MODELS)
    parser.add_argument(
        "--model-qid",
        action="append",
        default=[],
        help="explicit Wikidata model QID; repeat to select a curated sample",
    )
    parser.add_argument("--from-raw", action="store_true")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--backoff-seconds", type=float, default=5.0)
    args = parser.parse_args()
    if (
        not 1 <= args.max_models <= MAX_MODELS_PER_QUERY
        or args.timeout <= 0
        or args.retries < 0
        or args.backoff_seconds < 0
    ):
        parser.error(
            f"max-models must be 1..{MAX_MODELS_PER_QUERY}, timeout positive, "
            "and retry values nonnegative"
        )
    if args.from_raw and args.model_qid:
        parser.error("--from-raw replays the archived selection; do not pass --model-qid")

    root = args.root.expanduser().resolve()
    try:
        source_snapshot = read_reference_snapshot(root, WIKIDATA_SOURCE_ID)
        if args.from_raw:
            batch = load_latest_wikidata_vehicle_specifications_from_raw(root=root)
        else:
            model_qids = select_vehicle_model_qids(
                source_snapshot,
                max_models=args.max_models,
                requested_qids=args.model_qid,
            )
            batch, raw_info = collect_wikidata_vehicle_specifications(
                root=root,
                model_qids=model_qids,
                timeout=args.timeout,
                retries=args.retries,
                backoff=args.backoff_seconds,
                retrieved_at=datetime.now(UTC).isoformat(),
            )
        snapshot_id, model_count, assertion_count = build_vehicle_specification_snapshot(
            root=root,
            batch=batch,
        )
    except (OSError, ReferenceError, ValueError, WikidataVehicleError) as exc:
        parser.error(str(exc))

    source = f"raw={batch.raw_snapshot_ids[-1]}" if args.from_raw else f"raw={raw_info.id}"
    spec_count = sum(
        assertion.predicate == VEHICLE_HAS_SPECIFICATION for assertion in batch.assertions
    )
    print(
        f"Wikidata vehicle specifications: models={model_count}; quantities={spec_count}; "
        f"assertions={assertion_count}; snapshot={snapshot_id}; {source}; "
        "raw values, units, statement IDs and qualifiers preserved"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
