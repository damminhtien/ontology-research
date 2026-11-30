"""Build bounded aviation reference snapshots from Wikidata and aviation sources."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.reference import (
    ReferenceConcept,
    ReferenceEntity,
    default_reference_root,
    write_reference_snapshot,
)
from foundry.reference_sources.icao_doc8643 import (
    IcaoDoc8643Error,
    import_icao_doc8643_file,
    load_latest_icao_doc8643_from_raw,
)
from foundry.reference_sources.icao_doc8643_mirror import (
    IcaoDoc8643MirrorError,
    fetch_latest_icao_doc8643_mirror_records,
    load_latest_icao_doc8643_mirror_from_raw,
)
from foundry.reference_sources.wikidata_vehicles import (
    MAX_WIKIDATA_PAGE_SIZE,
    MAX_WIKIDATA_RECORDS_PER_KIND,
    WikidataVehicleError,
    collect_wikidata_aviation_records,
    load_wikidata_aviation_records_from_raw,
    merge_wikidata_records_with_latest_snapshot,
)


def main() -> int:
    """Build source-scoped aviation reference snapshots."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", choices=("wikidata", "icao", "icao-mirror", "all"), default="wikidata"
    )
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--page-size", type=int, default=500)
    parser.add_argument("--max-records", type=int, default=500)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--backoff-seconds", type=float, default=5.0)
    parser.add_argument(
        "--from-raw",
        action="store_true",
        help="replay the newest complete Wikidata batch without network access",
    )
    parser.add_argument(
        "--allow-partial-raw",
        action="store_true",
        help=(
            "replay the newest archived page prefix per taxonomy and merge it into the "
            "existing snapshot"
        ),
    )
    parser.add_argument(
        "--icao-file",
        type=Path,
        help="authorized ICAO DOC 8643 CSV or JSON export; the tool does not fetch it",
    )
    parser.add_argument(
        "--icao-source-version",
        help="source edition or export version recorded with the ICAO snapshot",
    )
    parser.add_argument(
        "--icao-from-raw",
        action="store_true",
        help="replay the latest verified ICAO raw export without network access",
    )
    parser.add_argument(
        "--mirror-from-raw",
        action="store_true",
        help="replay the latest verified GitHub mirror payload without network access",
    )
    args = parser.parse_args()
    if (
        not 1 <= args.page_size <= MAX_WIKIDATA_PAGE_SIZE
        or not 1 <= args.max_records <= MAX_WIKIDATA_RECORDS_PER_KIND
        or args.timeout <= 0
        or args.retries < 0
        or args.backoff_seconds < 0
    ):
        parser.error(
            f"page size must be 1..{MAX_WIKIDATA_PAGE_SIZE} and record limit 1.."
            f"{MAX_WIKIDATA_RECORDS_PER_KIND}; retry values cannot be negative"
        )
    if args.from_raw and args.source not in {"wikidata", "all"}:
        parser.error("--from-raw requires --source wikidata or --source all")
    if args.allow_partial_raw and not args.from_raw:
        parser.error("--allow-partial-raw requires --from-raw")
    if args.allow_partial_raw and args.source != "wikidata":
        parser.error("--allow-partial-raw requires --source wikidata")
    if args.icao_from_raw and args.source not in {"icao", "all"}:
        parser.error("--icao-from-raw requires --source icao or --source all")
    if args.icao_file and args.icao_from_raw:
        parser.error("choose either --icao-file or --icao-from-raw")
    if args.source in {"icao", "all"} and not (args.icao_file or args.icao_from_raw):
        parser.error("--source icao/all requires --icao-file or --icao-from-raw")
    if args.icao_file and not args.icao_source_version:
        parser.error("--icao-file requires --icao-source-version")
    if args.source not in {"icao", "all"} and (args.icao_file or args.icao_source_version):
        parser.error("ICAO options require --source icao or --source all")
    if args.mirror_from_raw and args.source != "icao-mirror":
        parser.error("--mirror-from-raw requires --source icao-mirror")
    if args.source == "icao-mirror" and (args.icao_from_raw or args.from_raw):
        parser.error("use --mirror-from-raw for --source icao-mirror")

    root = args.root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    retrieved_at = datetime.now(UTC).isoformat()

    if args.source in {"wikidata", "all"}:
        if args.from_raw:
            records = load_wikidata_aviation_records_from_raw(
                root=root,
                allow_partial=args.allow_partial_raw,
            )
            raw_count = 0
            raw_label = (
                "replayed partial archived pages and merged existing records"
                if args.allow_partial_raw
                else "replayed archived pages"
            )
        else:
            records, raw_infos = collect_wikidata_aviation_records(
                root=root,
                page_size=args.page_size,
                max_records=args.max_records,
                timeout=args.timeout,
                retries=args.retries,
                backoff=args.backoff_seconds,
                retrieved_at=retrieved_at,
            )
            raw_count = len(raw_infos)
            raw_label = f"archived pages={raw_count}"
        if records:
            merged_records = merge_wikidata_records_with_latest_snapshot(root=root, records=records)
            entity_counts: Counter[str] = Counter()

            def count_entities():
                for record in merged_records:
                    if isinstance(record, ReferenceEntity):
                        entity_counts[record.entity_kind] += 1
                    yield record

            snapshot = write_reference_snapshot(count_entities(), root=root)
            counts = {
                kind: entity_counts[kind]
                for kind in (
                    "vehicle_family",
                    "vehicle_model",
                    "manufacturer",
                )
            }
            print(
                "Wikidata: "
                f"{counts['vehicle_family']} families, {counts['vehicle_model']} models, "
                f"{counts['manufacturer']} manufacturers; snapshot={snapshot.id}; {raw_label}"
            )
        else:
            print("Wikidata: no records returned; no empty snapshot published")

    if args.source in {"icao", "all"}:
        try:
            if args.icao_from_raw:
                records = load_latest_icao_doc8643_from_raw(root=root)
                raw_label = "replayed archived export"
            else:
                records, raw_info = import_icao_doc8643_file(
                    path=args.icao_file,
                    root=root,
                    source_version=args.icao_source_version,
                    retrieved_at=retrieved_at,
                )
                raw_label = f"raw={raw_info.id}"
            snapshot = write_reference_snapshot(records, root=root)
            designators = sum(isinstance(record, ReferenceConcept) for record in records)
            assertions = len(records) - designators
            print(
                f"ICAO DOC 8643: {designators} designators, {assertions} field assertions; "
                f"snapshot={snapshot.id}; {raw_label}; license=NOASSERTION"
            )
        except (OSError, IcaoDoc8643Error) as exc:
            parser.error(str(exc))
    if args.source == "icao-mirror":
        try:
            if args.mirror_from_raw:
                records = load_latest_icao_doc8643_mirror_from_raw(root=root)
                raw_label = "replayed archived GitHub mirror payload"
            else:
                records, raw_info = fetch_latest_icao_doc8643_mirror_records(
                    root=root,
                    timeout=args.timeout,
                    retrieved_at=retrieved_at,
                )
                raw_label = f"revision={raw_info.source_version}; raw={raw_info.id}"
            snapshot = write_reference_snapshot(records, root=root)
            designators = sum(isinstance(record, ReferenceConcept) for record in records)
            assertions = len(records) - designators
            print(
                "DOC 8643 GitHub mirror (provisional, not ICAO-issued): "
                f"{designators} designators, {assertions} field assertions; "
                f"snapshot={snapshot.id}; {raw_label}; license=NOASSERTION"
            )
        except (OSError, IcaoDoc8643MirrorError) as exc:
            parser.error(str(exc))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except WikidataVehicleError as exc:
        raise SystemExit(f"Wikidata aviation ingest failed: {exc}") from exc
