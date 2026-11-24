"""Normalize authorized ICAO DOC 8643 exports into typed reference records."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path

from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceLabel,
    default_reference_root,
)
from foundry.reference_sources.raw import (
    RAW_REFERENCE_MANIFEST_VERSION,
    RawSnapshotError,
    RawSnapshotInfo,
    read_raw_snapshot,
    write_raw_snapshot,
)

ICAO_SOURCE_ID = normalize_source_id("icao-doc8643")
ICAO_SOURCE_VERSION = "icao-doc8643-export"
ICAO_SOURCE_URL = "https://www.icao.int/operational-safety/doc-8643-aircraft-type-designators"
ICAO_LICENSE_ID = "NOASSERTION"
ICAO_SCHEME_ID = (
    "https://damminhtien.github.io/ontology-research/ontology/domain/aviation#"
    "aircraftTypeDesignators"
)
AVIATION_NS = "https://damminhtien.github.io/ontology-research/ontology/domain/aviation#"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"
_DESIGNATOR = re.compile(r"[A-Z0-9]{2,4}")
_ASSERTION_FIELDS = {
    "manufacturer_code": ("icaoManufacturerCode", XSD_STRING),
    "model_no": ("icaoModelNumber", XSD_STRING),
    "model_name": ("icaoModelName", XSD_STRING),
    "model_version": ("icaoModelVersion", XSD_STRING),
    "engine_count": ("icaoEngineCount", XSD_INTEGER),
    "engine_type": ("icaoEngineType", XSD_STRING),
    "aircraft_desc": ("icaoAircraftDescription", XSD_STRING),
    "description": ("icaoDescription", XSD_STRING),
    "wtc": ("icaoWakeTurbulenceCategory", XSD_STRING),
}


class IcaoDoc8643Error(ValueError):
    """Raised when an official DOC 8643 export cannot be normalized safely."""


def _text_row(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value).strip()
    raise IcaoDoc8643Error("DOC 8643 row values must be strings or numbers")


def _json_rows(content: bytes) -> list[dict[str, object]]:
    try:
        payload = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IcaoDoc8643Error("DOC 8643 JSON export is invalid UTF-8 JSON") from exc
    if isinstance(payload, dict):
        payload = payload.get("data", payload.get("results"))
    if not isinstance(payload, list) or any(not isinstance(row, dict) for row in payload):
        raise IcaoDoc8643Error("DOC 8643 JSON export must contain a list of object rows")
    return payload


def _csv_rows(content: bytes) -> list[dict[str, object]]:
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise IcaoDoc8643Error("DOC 8643 CSV export is not valid UTF-8") from exc
    try:
        reader = csv.DictReader(StringIO(decoded, newline=""))
        if reader.fieldnames is None:
            raise IcaoDoc8643Error("DOC 8643 CSV export has no header")
        return [dict(row) for row in reader]
    except csv.Error as exc:
        raise IcaoDoc8643Error("DOC 8643 CSV export is malformed") from exc


def _normalize_rows(rows: list[dict[str, object]]) -> dict[str, dict[str, set[str]]]:
    normalized: dict[str, dict[str, set[str]]] = {}
    for row_number, source_row in enumerate(rows, start=1):
        values = {str(key).strip().casefold(): value for key, value in source_row.items()}
        code = _text_row(values.get("tdesig")).upper()
        if not _DESIGNATOR.fullmatch(code):
            raise IcaoDoc8643Error(f"DOC 8643 row {row_number} has an invalid or missing tdesig")
        row_values = normalized.setdefault(code, {})
        for field in _ASSERTION_FIELDS:
            value = _text_row(values.get(field))
            if not value:
                continue
            if field == "engine_count":
                try:
                    value = str(int(value))
                except ValueError as exc:
                    raise IcaoDoc8643Error(
                        f"DOC 8643 row {row_number} has a non-integer engine_count"
                    ) from exc
            row_values.setdefault(field, set()).add(value)
    if not normalized:
        raise IcaoDoc8643Error("DOC 8643 export contains no designator rows")
    return normalized


def parse_icao_doc8643_records(
    content: bytes,
    *,
    content_type: str,
    source_version: str,
    retrieved_at: str,
) -> tuple[ReferenceConcept | ReferenceAssertion, ...]:
    """Parse official CSV/JSON rows as designator concepts and field assertions."""
    if not isinstance(source_version, str) or not source_version.strip():
        raise IcaoDoc8643Error("source_version must be supplied for a DOC 8643 export")
    if content_type == "text/csv":
        rows = _csv_rows(content)
    elif content_type == "application/json":
        rows = _json_rows(content)
    else:
        raise IcaoDoc8643Error("DOC 8643 export content_type must be text/csv or application/json")

    records: list[ReferenceConcept | ReferenceAssertion] = []
    for code, field_values in sorted(_normalize_rows(rows).items()):
        concept_id = f"urn:icao:doc8643:{code}"
        names = tuple(
            ReferenceLabel(language="en", value=value)
            for value in sorted(field_values.get("model_name", set()))
        )
        records.append(
            ReferenceConcept(
                source_record_key=stable_source_record_key(ICAO_SOURCE_ID, f"concept:{code}"),
                source_id=ICAO_SOURCE_ID,
                source_version=source_version.strip(),
                license_id=ICAO_LICENSE_ID,
                license_url=None,
                retrieved_at=retrieved_at,
                concept_id=concept_id,
                scheme_id=ICAO_SCHEME_ID,
                code=code,
                labels=names,
            )
        )
        for field, values in sorted(field_values.items()):
            predicate_name, datatype = _ASSERTION_FIELDS[field]
            for value in sorted(values):
                records.append(
                    ReferenceAssertion(
                        source_record_key=stable_source_record_key(
                            ICAO_SOURCE_ID, f"assertion:{code}:{field}:{value}"
                        ),
                        source_id=ICAO_SOURCE_ID,
                        source_version=source_version.strip(),
                        license_id=ICAO_LICENSE_ID,
                        license_url=None,
                        retrieved_at=retrieved_at,
                        subject=concept_id,
                        predicate=f"{AVIATION_NS}{predicate_name}",
                        object_kind="literal",
                        literal_value=value,
                        datatype_iri=datatype,
                        evidence_locator=f"DOC 8643 {source_version.strip()} designator {code}",
                    )
                )
    return tuple(records)


def _content_type_for_path(path: Path) -> str:
    suffix = path.suffix.casefold()
    if suffix == ".csv":
        return "text/csv"
    if suffix == ".json":
        return "application/json"
    raise IcaoDoc8643Error("DOC 8643 export path must end in .csv or .json")


def import_icao_doc8643_file(
    *,
    path: Path,
    root: Path | None = None,
    source_version: str,
    retrieved_at: str | None = None,
) -> tuple[tuple[ReferenceConcept | ReferenceAssertion, ...], RawSnapshotInfo]:
    """Archive and normalize a user-supplied export obtained under valid access."""
    resolved_path = path.expanduser().resolve()
    content_type = _content_type_for_path(resolved_path)
    content = resolved_path.read_bytes()
    if not isinstance(source_version, str) or not source_version.strip():
        raise IcaoDoc8643Error("source_version must be supplied for a DOC 8643 export")
    retrieval_time = retrieved_at or datetime.now(UTC).isoformat()
    reference_root = (root or default_reference_root()).expanduser().resolve()
    raw_info = write_raw_snapshot(
        content,
        root=reference_root,
        source_id=ICAO_SOURCE_ID,
        source_version=source_version.strip(),
        source_url=ICAO_SOURCE_URL,
        license_id=ICAO_LICENSE_ID,
        license_url=None,
        content_type=content_type,
        retrieved_at=retrieval_time,
    )
    return (
        parse_icao_doc8643_records(
            content,
            content_type=content_type,
            source_version=source_version,
            retrieved_at=retrieval_time,
        ),
        raw_info,
    )


def load_latest_icao_doc8643_from_raw(
    *, root: Path, retrieved_at: str | None = None
) -> tuple[ReferenceConcept | ReferenceAssertion, ...]:
    """Replay the latest verified raw ICAO export without network access."""
    source_digest = hashlib.sha256(ICAO_SOURCE_ID.encode("utf-8")).hexdigest()[:24]
    manifest_path = root / "raw" / "sources" / source_digest / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IcaoDoc8643Error("cannot read the ICAO DOC 8643 raw manifest") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("source_id") != ICAO_SOURCE_ID
        or manifest.get("schema_version") != RAW_REFERENCE_MANIFEST_VERSION
        or not isinstance(manifest.get("snapshots"), list)
    ):
        raise IcaoDoc8643Error("ICAO DOC 8643 raw manifest is malformed or unsupported")
    entries = [entry for entry in manifest["snapshots"] if isinstance(entry, dict)]
    if not entries:
        raise IcaoDoc8643Error("no archived ICAO DOC 8643 export is available")
    latest = max(entries, key=lambda entry: str(entry.get("retrieved_at", "")))
    snapshot_id = latest.get("id")
    source_version = latest.get("source_version")
    content_type = latest.get("content_type")
    if not all(isinstance(value, str) and value for value in (snapshot_id, source_version)):
        raise IcaoDoc8643Error("ICAO DOC 8643 raw manifest entry is incomplete")
    if content_type not in {"text/csv", "application/json"}:
        raise IcaoDoc8643Error("ICAO DOC 8643 raw manifest has an unsupported content type")
    if latest.get("license_id") != ICAO_LICENSE_ID:
        raise IcaoDoc8643Error("ICAO DOC 8643 raw manifest license metadata is unexpected")
    try:
        content = read_raw_snapshot(root, ICAO_SOURCE_ID, snapshot_id)
    except RawSnapshotError as exc:
        raise IcaoDoc8643Error("archived ICAO DOC 8643 bytes failed hash validation") from exc
    return parse_icao_doc8643_records(
        content,
        content_type=content_type,
        source_version=source_version,
        retrieved_at=retrieved_at or str(latest.get("retrieved_at", "")),
    )
