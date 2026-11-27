"""Normalize the public FAA make/model/series reference table.

ZIP input is read from the single ``ACFTREF.txt`` member. Registration,
owner, dealer, and other registry tables are never extracted or archived.
"""

from __future__ import annotations

import csv
import hashlib
import heapq
import json
import re
import zipfile
from collections import defaultdict
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from urllib.parse import quote

from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
    ReferenceQualifier,
    ReferenceRelation,
    default_reference_root,
)
from foundry.reference_resolution import VEHICLE_NS, reference_entity_iri
from foundry.reference_sources.raw import (
    RAW_REFERENCE_MANIFEST_VERSION,
    RawSnapshotError,
    RawSnapshotInfo,
    read_raw_snapshot,
    write_raw_snapshot,
)

FAA_SOURCE_ID = normalize_source_id("faa-aircraft-reference")
FAA_SOURCE_URL = (
    "https://www.faa.gov/licenses_certificates/aircraft_certification/"
    "aircraft_registry/releasable_aircraft_download/index.cfm"
)
FAA_LICENSE_ID = "NOASSERTION"
FAA_SOURCE_VERSION_PREFIX = "faa-acftref"
FAA_MAX_SOURCE_BYTES = 32 * 1024 * 1024
FAA_MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
FAA_MAX_MODELS_PER_SNAPSHOT = 5_000
AVIATION_NS = "https://damminhtien.github.io/ontology-research/ontology/domain/aviation#"
FAA_MAKE_MODEL_SERIES_SCHEME_ID = f"{AVIATION_NS}faaMakeModelSeriesCodes"
FAA_MANUFACTURER_SCHEME_ID = "urn:vehicle:scheme:faa:manufacturer-code"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"
XSD_DECIMAL = "http://www.w3.org/2001/XMLSchema#decimal"
MI_PER_HOUR = "http://qudt.org/vocab/unit/MI-PER-HR"

_REQUIRED_FIELDS = (
    "CODE",
    "MFR",
    "MODEL",
    "TYPE-ACFT",
    "TYPE-ENG",
    "AC-CAT",
    "BUILD-CERT-IND",
    "NO-ENG",
    "NO-SEATS",
    "AC-WEIGHT",
    "SPEED",
    "TC-DATA-SHEET",
    "TC-DATA-HOLDER",
)
_CLASSIFICATION_FIELDS = {
    "TYPE-ACFT": ("faaAircraftType", "faaAircraftTypeCodes"),
    "TYPE-ENG": ("faaEngineType", "faaEngineTypeCodes"),
    "AC-CAT": ("faaAircraftCategory", "faaAircraftCategoryCodes"),
    "BUILD-CERT-IND": (
        "faaBuilderCertificationIndicator",
        "faaBuilderCertificationCodes",
    ),
}
_CODE = re.compile(r"[A-Z0-9]{6,7}")
_XSD = "http://www.w3.org/2001/XMLSchema#"


class FaaAircraftReferenceError(ValueError):
    """Raised when FAA ACFTREF data cannot be normalized safely."""


def _source_row_value(row: dict[str, str | None], field: str, row_number: int) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise FaaAircraftReferenceError(
            f"ACFTREF row {row_number} has an empty required field {field}"
        )
    return value.strip()


def _source_version_from_date(year: int, month: int, day: int) -> str:
    try:
        release_date = datetime(year, month, day, tzinfo=UTC).date().isoformat()
    except ValueError as exc:
        raise FaaAircraftReferenceError("ACFTREF source has an invalid file date") from exc
    return f"{FAA_SOURCE_VERSION_PREFIX}-{release_date.replace('-', '')}"


def read_faa_acftref_file(path: Path, *, source_version: str | None = None) -> tuple[bytes, str]:
    """Read ACFTREF bytes from a TXT file or exactly one ZIP member.

    The archive itself is never copied into the raw lane. For ZIP input the
    only member whose bytes are read is the official ``ACFTREF.txt`` table.
    """
    resolved_path = path.expanduser().resolve()
    try:
        archive_size = resolved_path.stat().st_size
    except OSError as exc:
        raise FaaAircraftReferenceError(f"cannot read FAA source file: {exc}") from exc
    if archive_size > FAA_MAX_ARCHIVE_BYTES:
        raise FaaAircraftReferenceError("FAA source archive exceeds the 128 MiB input limit")

    if resolved_path.suffix.casefold() == ".zip":
        try:
            with zipfile.ZipFile(resolved_path) as archive:
                members = [item for item in archive.infolist() if item.filename == "ACFTREF.txt"]
                if len(members) != 1:
                    raise FaaAircraftReferenceError(
                        "FAA ZIP must contain exactly one ACFTREF.txt member"
                    )
                info = members[0]
                if info.is_dir() or info.file_size > FAA_MAX_SOURCE_BYTES:
                    raise FaaAircraftReferenceError(
                        "FAA ACFTREF.txt exceeds the 32 MiB uncompressed size limit"
                    )
                with archive.open(info) as member:
                    content = member.read(FAA_MAX_SOURCE_BYTES + 1)
                if len(content) != info.file_size:
                    raise FaaAircraftReferenceError(
                        "FAA ACFTREF.txt size does not match its ZIP header"
                    )
                version = source_version or _source_version_from_date(*info.date_time[:3])
        except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
            raise FaaAircraftReferenceError(f"cannot read FAA ACFTREF ZIP member: {exc}") from exc
    else:
        try:
            if archive_size > FAA_MAX_SOURCE_BYTES:
                raise FaaAircraftReferenceError("FAA ACFTREF.txt exceeds the 32 MiB size limit")
            content = resolved_path.read_bytes()
            modified = datetime.fromtimestamp(resolved_path.stat().st_mtime, tz=UTC)
            version = source_version or _source_version_from_date(
                modified.year, modified.month, modified.day
            )
        except OSError as exc:
            raise FaaAircraftReferenceError(f"cannot read FAA ACFTREF text file: {exc}") from exc

    if not content:
        raise FaaAircraftReferenceError("FAA ACFTREF source is empty")
    if source_version is not None:
        version = source_version.strip()
        if not version:
            raise FaaAircraftReferenceError("source_version must be a non-empty string")
    return content, version


def _concept_iri(field: str, code: str) -> str:
    _, scheme_local = _CLASSIFICATION_FIELDS[field]
    return f"{AVIATION_NS}{scheme_local}/{quote(code, safe='')}"


def _entity_from_fields(
    *,
    entity_kind: str,
    record_key: str,
    names: tuple[ReferenceLabel, ...],
    external_scheme: str,
    external_identifier: str,
    source_version: str,
    retrieved_at: str,
    relations: tuple[ReferenceRelation, ...] = (),
) -> ReferenceEntity:
    return ReferenceEntity(
        source_record_key=stable_source_record_key(FAA_SOURCE_ID, record_key),
        source_id=FAA_SOURCE_ID,
        source_version=source_version,
        license_id=FAA_LICENSE_ID,
        license_url=None,
        retrieved_at=retrieved_at,
        entity_kind=entity_kind,
        external_ids=(
            ReferenceIdentifier(scheme_id=external_scheme, identifier=external_identifier),
        ),
        names=names,
        relations=relations,
    )


def parse_faa_acftref_records(
    content: bytes,
    *,
    source_version: str,
    retrieved_at: str,
    max_models: int = 500,
) -> tuple[ReferenceConcept | ReferenceEntity | ReferenceAssertion, ...]:
    """Parse FAA make/model/series rows into concepts, entities, and assertions.

    The source code lists are collected across the complete table, even when
    ``max_models`` bounds the model and assertion sample. Numeric zero values
    in the FAA count and speed fields are treated as unavailable, not facts.
    """
    if not isinstance(content, bytes) or not content or len(content) > FAA_MAX_SOURCE_BYTES:
        raise FaaAircraftReferenceError("FAA ACFTREF content is empty or exceeds the input limit")
    if not isinstance(source_version, str) or not source_version.strip():
        raise FaaAircraftReferenceError("source_version must be supplied for FAA ACFTREF")
    if max_models < 1 or max_models > FAA_MAX_MODELS_PER_SNAPSHOT:
        raise FaaAircraftReferenceError(
            f"max_models must be between 1 and {FAA_MAX_MODELS_PER_SNAPSHOT}"
        )

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FaaAircraftReferenceError("FAA ACFTREF is not valid UTF-8") from exc

    sampled_rows: list[tuple[int, str, dict[str, str]]] = []
    seen_codes: set[str] = set()
    manufacturer_names: dict[str, set[str]] = defaultdict(set)
    concept_codes: dict[str, set[str]] = {field: set() for field in _CLASSIFICATION_FIELDS}
    try:
        reader = csv.DictReader(StringIO(text, newline=""))
        if reader.fieldnames is None:
            raise FaaAircraftReferenceError("FAA ACFTREF has no CSV header")
        reader.fieldnames = [field.strip().upper() for field in reader.fieldnames]
        missing_fields = sorted(set(_REQUIRED_FIELDS) - set(reader.fieldnames))
        if missing_fields:
            raise FaaAircraftReferenceError(
                f"FAA ACFTREF header is missing required fields: {', '.join(missing_fields)}"
            )

        for row_number, raw_row in enumerate(reader, start=2):
            if None in raw_row and any(str(value or "").strip() for value in raw_row[None] or []):
                raise FaaAircraftReferenceError(
                    f"FAA ACFTREF row {row_number} contains unexpected extra columns"
                )
            row = {str(field).strip().upper(): value for field, value in raw_row.items() if field}
            values = {
                field: _source_row_value(row, field, row_number) for field in _REQUIRED_FIELDS[:11]
            }
            code = values["CODE"]
            if not _CODE.fullmatch(code):
                raise FaaAircraftReferenceError(
                    f"FAA ACFTREF row {row_number} has an invalid make/model/series code"
                )
            if code in seen_codes:
                raise FaaAircraftReferenceError(f"FAA ACFTREF contains duplicate code {code}")
            seen_codes.add(code)

            manufacturer_names[code[:3]].add(values["MFR"])
            for field in concept_codes:
                concept_codes[field].add(values[field])
            for field in ("NO-ENG", "NO-SEATS", "SPEED"):
                if not values[field].isdigit():
                    raise FaaAircraftReferenceError(
                        f"FAA ACFTREF row {row_number} has a non-numeric {field} value"
                    )

            values["TC-DATA-SHEET"] = (row.get("TC-DATA-SHEET") or "").strip()
            sample_key = int.from_bytes(hashlib.sha256(code.encode("ascii")).digest(), "big")
            sample = (-sample_key, code, values)
            if len(sampled_rows) < max_models:
                heapq.heappush(sampled_rows, sample)
            elif sample_key < -sampled_rows[0][0]:
                heapq.heapreplace(sampled_rows, sample)
    except csv.Error as exc:
        raise FaaAircraftReferenceError("FAA ACFTREF CSV is malformed") from exc

    source_rows = [row for _, _, row in sorted(sampled_rows, key=lambda entry: entry[1])]
    if not source_rows:
        raise FaaAircraftReferenceError("FAA ACFTREF contains no model rows")

    version = source_version.strip()
    records: list[ReferenceConcept | ReferenceEntity | ReferenceAssertion] = []
    for field, codes in concept_codes.items():
        _, scheme_local = _CLASSIFICATION_FIELDS[field]
        scheme_id = f"{AVIATION_NS}{scheme_local}"
        for code in sorted(codes):
            records.append(
                ReferenceConcept(
                    source_record_key=stable_source_record_key(
                        FAA_SOURCE_ID, f"concept:{field}:{code}"
                    ),
                    source_id=FAA_SOURCE_ID,
                    source_version=version,
                    license_id=FAA_LICENSE_ID,
                    license_url=None,
                    retrieved_at=retrieved_at,
                    concept_id=_concept_iri(field, code),
                    scheme_id=scheme_id,
                    code=code,
                )
            )

    manufacturers: dict[str, ReferenceEntity] = {}
    for code, names in sorted(manufacturer_names.items()):
        manufacturer = _entity_from_fields(
            entity_kind="manufacturer",
            record_key=f"manufacturer:{code}",
            names=tuple(ReferenceLabel(language="en", value=name) for name in sorted(names)),
            external_scheme=FAA_MANUFACTURER_SCHEME_ID,
            external_identifier=f"manufacturer:{code}",
            source_version=version,
            retrieved_at=retrieved_at,
        )
        manufacturers[code] = manufacturer
        records.append(manufacturer)

    for row in source_rows:
        code = row["CODE"]
        maker = manufacturers[code[:3]]
        manufacturer_id = reference_entity_iri(maker)
        model = _entity_from_fields(
            entity_kind="vehicle_model",
            record_key=f"model:{code}",
            names=(ReferenceLabel(language="en", value=row["MODEL"]),),
            external_scheme=FAA_MAKE_MODEL_SERIES_SCHEME_ID,
            external_identifier=code,
            source_version=version,
            retrieved_at=retrieved_at,
            relations=(
                ReferenceRelation(
                    predicate_iri=f"{VEHICLE_NS}madeBy",
                    target_id=manufacturer_id,
                ),
            ),
        )
        model_id = reference_entity_iri(model)
        records.append(model)
        records.append(
            ReferenceConcept(
                source_record_key=stable_source_record_key(
                    FAA_SOURCE_ID, f"concept:make-model-series:{code}"
                ),
                source_id=FAA_SOURCE_ID,
                source_version=version,
                license_id=FAA_LICENSE_ID,
                license_url=None,
                retrieved_at=retrieved_at,
                concept_id=f"{FAA_MAKE_MODEL_SERIES_SCHEME_ID}/{quote(code, safe='')}",
                scheme_id=FAA_MAKE_MODEL_SERIES_SCHEME_ID,
                code=code,
                labels=(ReferenceLabel(language="en", value=row["MODEL"]),),
            )
        )

        for field, (predicate_local, _) in _CLASSIFICATION_FIELDS.items():
            code_value = row[field]
            records.append(
                ReferenceAssertion(
                    source_record_key=stable_source_record_key(
                        FAA_SOURCE_ID, f"assertion:{code}:{field}"
                    ),
                    source_id=FAA_SOURCE_ID,
                    source_version=version,
                    license_id=FAA_LICENSE_ID,
                    license_url=None,
                    retrieved_at=retrieved_at,
                    subject=model_id,
                    predicate=f"{AVIATION_NS}{predicate_local}",
                    object_kind="entity",
                    object_id=_concept_iri(field, code_value),
                    evidence_locator=f"ACFTREF.txt:CODE={code}:FIELD={field}",
                )
            )

        for field, predicate_local in (("NO-ENG", "faaEngineCount"), ("NO-SEATS", "faaSeatCount")):
            raw_value = row[field]
            numeric_value = int(raw_value)
            if numeric_value == 0:
                continue
            records.append(
                _literal_assertion(
                    code=code,
                    field=field,
                    subject=model_id,
                    predicate=f"{AVIATION_NS}{predicate_local}",
                    literal_value=str(numeric_value),
                    datatype_iri=f"{_XSD}integer",
                    source_code=raw_value,
                    source_version=version,
                    retrieved_at=retrieved_at,
                )
            )

        weight_class = row["AC-WEIGHT"]
        records.append(
            _literal_assertion(
                code=code,
                field="AC-WEIGHT",
                subject=model_id,
                predicate=f"{AVIATION_NS}faaWeightClass",
                literal_value=weight_class,
                datatype_iri=XSD_STRING,
                source_version=version,
                retrieved_at=retrieved_at,
            )
        )

        speed = int(row["SPEED"])
        if speed > 0:
            records.append(
                _literal_assertion(
                    code=code,
                    field="SPEED",
                    subject=model_id,
                    predicate=f"{AVIATION_NS}faaReportedSpeed",
                    literal_value=str(speed),
                    datatype_iri=XSD_DECIMAL,
                    unit_iri=MI_PER_HOUR,
                    source_code=row["SPEED"],
                    source_version=version,
                    retrieved_at=retrieved_at,
                )
            )

        tcds = row["TC-DATA-SHEET"]
        if tcds:
            records.append(
                _literal_assertion(
                    code=code,
                    field="TC-DATA-SHEET",
                    subject=model_id,
                    predicate=f"{AVIATION_NS}faaTypeCertificateDataSheet",
                    literal_value=tcds,
                    datatype_iri=XSD_STRING,
                    source_version=version,
                    retrieved_at=retrieved_at,
                )
            )

    return tuple(sorted(records, key=lambda record: record.source_record_key))


def _literal_assertion(
    *,
    code: str,
    field: str,
    subject: str,
    predicate: str,
    literal_value: str,
    datatype_iri: str,
    source_version: str,
    retrieved_at: str,
    unit_iri: str | None = None,
    source_code: str | None = None,
) -> ReferenceAssertion:
    qualifiers = (
        (ReferenceQualifier(name="sourceCode", value=source_code, datatype_iri=XSD_STRING),)
        if source_code is not None
        else ()
    )
    return ReferenceAssertion(
        source_record_key=stable_source_record_key(FAA_SOURCE_ID, f"assertion:{code}:{field}"),
        source_id=FAA_SOURCE_ID,
        source_version=source_version,
        license_id=FAA_LICENSE_ID,
        license_url=None,
        retrieved_at=retrieved_at,
        subject=subject,
        predicate=predicate,
        object_kind="literal",
        literal_value=literal_value,
        datatype_iri=datatype_iri,
        unit_iri=unit_iri,
        evidence_locator=f"ACFTREF.txt:CODE={code}:FIELD={field}",
        qualifiers=qualifiers,
    )


def import_faa_acftref_file(
    *,
    path: Path,
    root: Path | None = None,
    source_version: str | None = None,
    retrieved_at: str | None = None,
    max_models: int = 500,
) -> tuple[tuple[ReferenceConcept | ReferenceEntity | ReferenceAssertion, ...], RawSnapshotInfo]:
    """Archive only ACFTREF bytes and normalize them into reference records."""
    content, version = read_faa_acftref_file(path, source_version=source_version)
    retrieval_time = retrieved_at or datetime.now(UTC).isoformat()
    reference_root = (root or default_reference_root()).expanduser().resolve()
    raw_info = write_raw_snapshot(
        content,
        root=reference_root,
        source_id=FAA_SOURCE_ID,
        source_version=version,
        source_url=FAA_SOURCE_URL,
        license_id=FAA_LICENSE_ID,
        license_url=None,
        content_type="text/csv",
        retrieved_at=retrieval_time,
    )
    records = parse_faa_acftref_records(
        content,
        source_version=version,
        retrieved_at=retrieval_time,
        max_models=max_models,
    )
    return records, raw_info


def load_latest_faa_acftref_from_raw(
    *, root: Path, retrieved_at: str | None = None, max_models: int = 500
) -> tuple[ReferenceConcept | ReferenceEntity | ReferenceAssertion, ...]:
    """Replay the latest hash-verified ACFTREF table without reading a ZIP."""
    source_digest = hashlib.sha256(FAA_SOURCE_ID.encode("utf-8")).hexdigest()[:24]
    manifest_path = root / "raw" / "sources" / source_digest / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FaaAircraftReferenceError("cannot read the FAA ACFTREF raw manifest") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("source_id") != FAA_SOURCE_ID
        or manifest.get("schema_version") != RAW_REFERENCE_MANIFEST_VERSION
        or not isinstance(manifest.get("snapshots"), list)
    ):
        raise FaaAircraftReferenceError("FAA ACFTREF raw manifest is malformed or unsupported")
    entries = [entry for entry in manifest["snapshots"] if isinstance(entry, dict)]
    if not entries:
        raise FaaAircraftReferenceError("no archived FAA ACFTREF table is available")
    latest = max(entries, key=lambda entry: str(entry.get("retrieved_at", "")))
    snapshot_id = latest.get("id")
    source_version = latest.get("source_version")
    if not all(isinstance(value, str) and value for value in (snapshot_id, source_version)):
        raise FaaAircraftReferenceError("FAA ACFTREF raw manifest entry is incomplete")
    if (
        latest.get("content_type") != "text/csv"
        or latest.get("license_id") != FAA_LICENSE_ID
        or latest.get("source_url") != FAA_SOURCE_URL
    ):
        raise FaaAircraftReferenceError("FAA ACFTREF raw manifest metadata is unexpected")
    try:
        content = read_raw_snapshot(root, FAA_SOURCE_ID, snapshot_id)
    except RawSnapshotError as exc:
        raise FaaAircraftReferenceError(
            "archived FAA ACFTREF bytes failed hash validation"
        ) from exc
    return parse_faa_acftref_records(
        content,
        source_version=source_version,
        retrieved_at=retrieved_at or str(latest.get("retrieved_at", "")),
        max_models=max_models,
    )
