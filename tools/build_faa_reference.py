"""Build a bounded reference snapshot from the FAA ACFTREF table."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.reference import (  # noqa: E402
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    default_reference_root,
    write_reference_snapshot,
)
from foundry.reference_sources.faa_aircraft import (  # noqa: E402
    FAA_MAX_MODELS_PER_SNAPSHOT,
    FAA_SOURCE_ID,
    FaaAircraftReferenceError,
    import_faa_acftref_file,
    load_latest_faa_acftref_from_raw,
)


def main() -> int:
    """Import ACFTREF from a ZIP/TXT file or replay its latest raw snapshot."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, help="FAA releasable ZIP or ACFTREF.txt")
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--source-version", help="override the date-derived source version")
    parser.add_argument("--max-models", type=int, default=500)
    parser.add_argument(
        "--from-raw",
        action="store_true",
        help="replay the latest archived ACFTREF table without reading a source ZIP",
    )
    args = parser.parse_args()
    if not 1 <= args.max_models <= FAA_MAX_MODELS_PER_SNAPSHOT:
        parser.error(f"--max-models must be between 1 and {FAA_MAX_MODELS_PER_SNAPSHOT}")
    if args.from_raw and args.path:
        parser.error("--from-raw cannot be combined with --path")
    if not args.from_raw and not args.path:
        parser.error("--path is required unless --from-raw is set")
    if args.source_version and args.from_raw:
        parser.error("--source-version applies only to a newly supplied source file")

    root = args.root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        if args.from_raw:
            records = load_latest_faa_acftref_from_raw(root=root, max_models=args.max_models)
            raw_label = "replayed archived ACFTREF"
        else:
            records, raw_info = import_faa_acftref_file(
                path=args.path,
                root=root,
                source_version=args.source_version,
                max_models=args.max_models,
            )
            raw_label = f"raw={raw_info.id}"
        snapshot = write_reference_snapshot(records, root=root)
    except (OSError, FaaAircraftReferenceError) as exc:
        parser.error(str(exc))

    concepts = sum(isinstance(record, ReferenceConcept) for record in records)
    assertions = sum(isinstance(record, ReferenceAssertion) for record in records)
    models = sum(
        isinstance(record, ReferenceEntity) and record.entity_kind == "vehicle_model"
        for record in records
    )
    manufacturers = sum(
        isinstance(record, ReferenceEntity) and record.entity_kind == "manufacturer"
        for record in records
    )
    print(
        f"FAA ACFTREF: {models} models, {manufacturers} manufacturer codes, "
        f"{concepts} code concepts, {assertions} assertions; "
        f"snapshot={snapshot.id}; source={FAA_SOURCE_ID}; {raw_label}; "
        f"license={snapshot.license_id}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
