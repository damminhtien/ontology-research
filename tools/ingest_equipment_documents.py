#!/usr/bin/env python3
"""Archive bounded research documents as provenance-bearing evidence.

This command never maps document titles or prose into canonical equipment
identity.  It writes an external JSONL evidence manifest and can optionally
register the document versions in an explicitly supplied event log.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.assertions import register_document  # noqa: E402
from foundry.events import EventLog  # noqa: E402
from foundry.reference import default_reference_root  # noqa: E402
from foundry.reference_sources.document_evidence import (  # noqa: E402
    SIPRI_LICENSE_ID,
    SIPRI_SOURCE_ID,
    SIPRI_SOURCE_URL,
    SIPRI_SOURCE_VERSION,
    UNROCA_LICENSE_ID,
    UNROCA_SOURCE_ID,
    UNROCA_SOURCE_URL,
    UNROCA_SOURCE_VERSION,
    WIKIPEDIA_DUMP_LICENSE_ID,
    WIKIPEDIA_DUMP_LICENSE_URL,
    WIKIPEDIA_DUMP_SOURCE_ID,
    WIKIPEDIA_DUMP_SOURCE_URL,
    WIKIPEDIA_DUMP_SOURCE_VERSION,
    DocumentEvidenceError,
    parse_document_manifest_csv,
    parse_document_manifest_json,
    parse_wikipedia_xml_dump,
)
from foundry.reference_sources.raw import RawSnapshotError, write_raw_snapshot  # noqa: E402


def _parser() -> argparse.ArgumentParser:
    """Build the evidence ingestion CLI parser."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        required=True,
        choices=("wikipedia-dump", "sipri-arms-transfers", "unroca"),
    )
    parser.add_argument("--path", type=Path, required=True, help="local authorized payload")
    parser.add_argument("--root", type=Path, default=default_reference_root())
    parser.add_argument("--output", type=Path, help="external JSONL evidence manifest")
    parser.add_argument("--event-log", type=Path, help="optional explicit event-log path")
    parser.add_argument("--source-version")
    parser.add_argument("--retrieved-at")
    parser.add_argument("--license-id", help="override the source registry license declaration")
    parser.add_argument("--license-url")
    parser.add_argument(
        "--format", choices=("json", "csv"), help="manifest format for SIPRI/UNROCA"
    )
    parser.add_argument("--wiki", default="en", help="Wikimedia project code for XML dumps")
    parser.add_argument("--max-documents", type=int, default=1_000)
    parser.add_argument("--include-text", action="store_true")
    parser.add_argument(
        "--allow-redistribution",
        action="store_true",
        help="declare that the caller has separately cleared redistribution terms",
    )
    return parser


def _read(path: Path) -> bytes:
    """Read a non-empty local evidence payload."""
    try:
        content = path.expanduser().resolve().read_bytes()
    except OSError as exc:
        raise DocumentEvidenceError(f"cannot read evidence payload {path}: {exc}") from exc
    if not content:
        raise DocumentEvidenceError(f"evidence payload {path} is empty")
    return content


def _source_metadata(args: argparse.Namespace) -> tuple[str, str, str, str | None, str]:
    """Resolve source metadata without claiming an external license."""
    defaults = {
        "wikipedia-dump": (
            WIKIPEDIA_DUMP_SOURCE_ID,
            WIKIPEDIA_DUMP_SOURCE_VERSION,
            WIKIPEDIA_DUMP_LICENSE_ID,
            WIKIPEDIA_DUMP_LICENSE_URL,
            WIKIPEDIA_DUMP_SOURCE_URL,
        ),
        "sipri-arms-transfers": (
            SIPRI_SOURCE_ID,
            SIPRI_SOURCE_VERSION,
            SIPRI_LICENSE_ID,
            None,
            SIPRI_SOURCE_URL,
        ),
        "unroca": (
            UNROCA_SOURCE_ID,
            UNROCA_SOURCE_VERSION,
            UNROCA_LICENSE_ID,
            None,
            UNROCA_SOURCE_URL,
        ),
    }
    source_id, version, license_id, license_url, source_url = defaults[args.source]
    resolved_license = args.license_id or license_id
    if args.allow_redistribution and resolved_license == "NOASSERTION":
        raise DocumentEvidenceError(
            "--allow-redistribution requires an explicit cleared --license-id"
        )
    return (
        source_id,
        args.source_version or version,
        resolved_license,
        args.license_url or license_url,
        source_url,
    )


def _content_type(args: argparse.Namespace) -> str:
    """Choose a raw snapshot media type without inspecting source content."""
    suffix = args.path.suffix.casefold()
    if args.source == "wikipedia-dump":
        return (
            "application/gzip"
            if suffix == ".gz"
            else "application/x-bzip2"
            if suffix == ".bz2"
            else "application/xml"
        )
    return "text/csv" if (args.format == "csv" or suffix == ".csv") else "application/json"


def _records(args: argparse.Namespace, content: bytes, metadata) -> tuple:
    """Parse one source payload into document evidence records."""
    source_id, source_version, license_id, license_url, source_url = metadata
    if args.source == "wikipedia-dump":
        return parse_wikipedia_xml_dump(
            content,
            source_version=source_version,
            retrieved_at=args.retrieved_at,
            license_id=license_id,
            license_url=license_url,
            source_uri=source_url,
            wiki=args.wiki,
            max_documents=args.max_documents,
        )
    parser = parse_document_manifest_csv if args.format == "csv" else parse_document_manifest_json
    return parser(
        content,
        source_id=source_id,
        source_version=source_version,
        license_id=license_id,
        license_url=license_url,
        retrieved_at=args.retrieved_at,
        max_documents=args.max_documents,
    )


def _write_manifest(path: Path, records: tuple, *, include_text: bool) -> None:
    """Atomically write a replayable external evidence manifest."""
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(
        json.dumps(record.as_json(include_text=include_text), ensure_ascii=False, sort_keys=True)
        + "\n"
        for record in records
    )
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(payload, encoding="utf-8")
    temporary.replace(path)


def _register_documents(args: argparse.Namespace, records: tuple) -> int:
    """Optionally register evidence documents in a caller-selected log."""
    if args.event_log is None:
        return 0
    log = EventLog(args.event_log.expanduser().resolve())
    for record in records:
        register_document(
            log=log,
            uri=record.uri,
            title=record.title,
            source_system=record.source_id,
            content_ref=record.uri,
            record_id=record.record_id,
            content=record.text or None,
            content_hash=record.content_hash,
        )
    return len(records)


def main() -> int:
    """Archive and optionally register source documents."""
    parser = _parser()
    args = parser.parse_args()
    if args.max_documents < 1:
        parser.error("--max-documents must be positive")
    if args.source == "wikipedia-dump" and args.format is not None:
        parser.error("--format is only valid for SIPRI or UNROCA manifests")
    root = args.root.expanduser().resolve()
    output = args.output or root / "document-evidence" / f"{args.source}.jsonl"
    try:
        content = _read(args.path)
        metadata = _source_metadata(args)
        raw = write_raw_snapshot(
            content,
            root=root,
            source_id=metadata[0],
            source_version=metadata[1],
            source_url=metadata[4],
            license_id=metadata[2],
            license_url=metadata[3],
            content_type=_content_type(args),
            retrieved_at=args.retrieved_at,
        )
        records = _records(args, content, metadata)
        _write_manifest(output, records, include_text=args.include_text)
        registered = _register_documents(args, records)
    except (DocumentEvidenceError, OSError, RawSnapshotError, ValueError) as exc:
        parser.error(str(exc))
    print(
        f"{args.source}: documents={len(records)}; raw={raw.id}; output={output}; "
        f"registered={registered}; source={metadata[0]}; license={metadata[2]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
