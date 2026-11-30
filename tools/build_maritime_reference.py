"""Fetch and publish bounded maritime reference vocabularies.

Examples:
    .venv/bin/python tools/build_maritime_reference.py --source all
    AIS with a previously downloaded document:
    .venv/bin/python tools/build_maritime_reference.py --source ais
        --ais-source-path /tmp/m1371.docx
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.reference import (
    default_reference_root,
    write_reference_snapshot,
)
from foundry.reference_sources.ais_types import (
    ITU_CONTENT_TYPE,
    ITU_LICENSE_ID,
    ITU_LICENSE_URL,
    ITU_SOURCE_ID,
    ITU_SOURCE_URL,
    ITU_SOURCE_VERSION,
    fetch_itu_recommendation,
    parse_ais_ship_type_concepts,
)
from foundry.reference_sources.raw import write_raw_snapshot
from foundry.reference_sources.wikidata_vehicles import (
    MAX_WIKIDATA_PAGE_SIZE,
    MAX_WIKIDATA_RECORDS_PER_KIND,
    collect_wikidata_maritime_records,
    load_wikidata_maritime_records_from_raw,
    merge_wikidata_records_with_latest_snapshot,
)


def main() -> int:
    """Build one or both source-scoped maritime reference snapshots."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("ais", "wikidata", "all"), default="all")
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--page-size", type=int, default=500)
    parser.add_argument(
        "--max-records",
        type=int,
        default=500,
        help="maximum ship types and ship classes to fetch, per taxonomy kind",
    )
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--backoff-seconds", type=float, default=5.0)
    parser.add_argument(
        "--from-raw",
        action="store_true",
        help="replay the newest complete archived Wikidata batch without network access",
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
        "--ais-source-path", type=Path, help="use a previously downloaded official ITU DOCX"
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
            f"{MAX_WIKIDATA_RECORDS_PER_KIND}; timeout positive; retry values nonnegative"
        )
    if args.from_raw and args.source == "ais":
        parser.error("--from-raw requires --source wikidata or --source all")
    if args.allow_partial_raw and not args.from_raw:
        parser.error("--allow-partial-raw requires --from-raw")
    if args.allow_partial_raw and args.source != "wikidata":
        parser.error("--allow-partial-raw requires --source wikidata")

    root = args.root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    retrieved_at = datetime.now(UTC).isoformat()
    if args.source in {"ais", "all"}:
        content = (
            args.ais_source_path.expanduser().read_bytes()
            if args.ais_source_path
            else fetch_itu_recommendation(timeout=args.timeout)
        )
        raw_info = write_raw_snapshot(
            content,
            root=root,
            source_id=ITU_SOURCE_ID,
            source_version=ITU_SOURCE_VERSION,
            source_url=ITU_SOURCE_URL,
            license_id=ITU_LICENSE_ID,
            license_url=ITU_LICENSE_URL,
            content_type=ITU_CONTENT_TYPE,
            retrieved_at=retrieved_at,
        )
        concepts = parse_ais_ship_type_concepts(content, retrieved_at=retrieved_at)
        snapshot = write_reference_snapshot(concepts, root=root)
        code_count = sum(record.scheme_id.endswith("2026-02") for record in concepts)
        print(
            f"AIS: {code_count} type-field values; snapshot={snapshot.id}; "
            f"raw={raw_info.id}; license={snapshot.license_id}"
        )

    if args.source in {"wikidata", "all"}:
        if args.from_raw:
            records = load_wikidata_maritime_records_from_raw(
                root=root,
                allow_partial=args.allow_partial_raw,
            )
            raw_infos = ()
        else:
            records, raw_infos = collect_wikidata_maritime_records(
                root=root,
                page_size=args.page_size,
                max_records=args.max_records,
                timeout=args.timeout,
                retries=args.retries,
                backoff=args.backoff_seconds,
                retrieved_at=retrieved_at,
            )
        if records:
            records = merge_wikidata_records_with_latest_snapshot(root=root, records=records)
            snapshot = write_reference_snapshot(records, root=root)
            concept_count = snapshot.rows["concepts"]
            entity_count = snapshot.rows["entities"]
            raw_status = (
                (
                    "replayed partial archived pages and merged existing records"
                    if args.allow_partial_raw
                    else "replayed archived pages and merged existing records"
                )
                if args.from_raw
                else f"archived pages={len(raw_infos)}; merged existing records"
            )
            print(
                f"Wikidata: {concept_count} ship type concepts, {entity_count} entities; "
                f"snapshot={snapshot.id}; {raw_status}"
            )
        else:
            print("Wikidata: no records returned; no empty snapshot published")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
