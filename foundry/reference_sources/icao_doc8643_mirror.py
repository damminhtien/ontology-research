"""Import a public GitHub mirror of ICAO DOC 8643 as a distinct source.

The mirror claims to fetch ICAO's public designator endpoint, but it is not an
ICAO-issued export. Keep that distinction in source identity and provenance.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request, urlopen

from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceLabel,
    default_reference_root,
)
from foundry.reference_sources.icao_doc8643 import (
    AVIATION_NS,
    ICAO_SCHEME_ID,
    XSD_INTEGER,
    XSD_STRING,
)
from foundry.reference_sources.raw import (
    RAW_REFERENCE_MANIFEST_VERSION,
    RawSnapshotError,
    RawSnapshotInfo,
    read_raw_snapshot,
    write_raw_snapshot,
)

MIRROR_SOURCE_ID = normalize_source_id("icao-doc8643-mirror-github")
MIRROR_REPOSITORY_URL = "https://github.com/tedtop/icao-aircraft-types"
MIRROR_API_URL = "https://api.github.com/repos/tedtop/icao-aircraft-types/commits/master"
MIRROR_RAW_URL = (
    "https://raw.githubusercontent.com/tedtop/icao-aircraft-types/{revision}/data/types.json"
)
MIRROR_UPSTREAM_URL = "https://doc8643.icao.int/external/aircrafttypes"
MIRROR_LICENSE_ID = "NOASSERTION"
MAX_COMMIT_RESPONSE_BYTES = 64 * 1024
MAX_DATASET_BYTES = 8 * 1024 * 1024
_COMMIT_SHA = re.compile(r"[0-9a-f]{40}")
_DESIGNATOR = re.compile(r"[A-Z0-9]{2,4}")
_FIELD_MAP = {
    "manufacturer": ("icaoManufacturerCode", XSD_STRING),
    "model": ("icaoModelName", XSD_STRING),
    "classCode": ("icaoDescription", XSD_STRING),
    "wakeCategory": ("icaoWakeTurbulenceCategory", XSD_STRING),
    "engineCount": ("icaoEngineCount", XSD_INTEGER),
    "engineType": ("icaoEngineType", XSD_STRING),
    "aircraftKind": ("icaoAircraftDescription", XSD_STRING),
}
_REQUIRED_COLUMNS = frozenset({"designator", *_FIELD_MAP})


class IcaoDoc8643MirrorError(ValueError):
    """Raised when the public mirror cannot be validated safely."""


def _source_payload(content: bytes) -> tuple[list[str], list[list[object]], str]:
    try:
        payload = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IcaoDoc8643MirrorError("mirror payload is not valid UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise IcaoDoc8643MirrorError("mirror payload must be a JSON object")
    if payload.get("source") != MIRROR_UPSTREAM_URL:
        raise IcaoDoc8643MirrorError("mirror payload does not identify the expected upstream")
    fetched_at = payload.get("fetchedAt")
    if not isinstance(fetched_at, str) or not fetched_at.strip():
        raise IcaoDoc8643MirrorError("mirror payload has no upstream fetchedAt timestamp")
    try:
        timestamp = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise IcaoDoc8643MirrorError("mirror payload fetchedAt is not an ISO timestamp") from exc
    if timestamp.tzinfo is None:
        raise IcaoDoc8643MirrorError("mirror payload fetchedAt must include a timezone")
    columns = payload.get("columns")
    rows = payload.get("rows")
    if (
        not isinstance(columns, list)
        or any(not isinstance(column, str) for column in columns)
        or len(set(columns)) != len(columns)
        or frozenset(columns) != _REQUIRED_COLUMNS
    ):
        raise IcaoDoc8643MirrorError("mirror payload has an unsupported column schema")
    if not isinstance(rows, list) or not rows:
        raise IcaoDoc8643MirrorError("mirror payload has no data rows")
    if any(not isinstance(row, list) or len(row) != len(columns) for row in rows):
        raise IcaoDoc8643MirrorError("mirror payload contains a malformed row")
    return columns, rows, fetched_at


def _source_version_parts(source_version: str) -> tuple[str, str | None]:
    revision, separator, fetched_at = source_version.partition("|")
    if not _COMMIT_SHA.fullmatch(revision):
        raise IcaoDoc8643MirrorError("source_version must contain a pinned 40-character Git commit")
    if separator:
        try:
            timestamp = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise IcaoDoc8643MirrorError(
                "source_version has an invalid upstream fetchedAt timestamp"
            ) from exc
        if timestamp.tzinfo is None:
            raise IcaoDoc8643MirrorError(
                "source_version upstream fetchedAt must include a timezone"
            )
        return revision, fetched_at
    return revision, None


def parse_icao_doc8643_mirror_records(
    content: bytes,
    *,
    source_version: str,
    retrieved_at: str,
) -> tuple[ReferenceConcept | ReferenceAssertion, ...]:
    """Normalize mirror rows without asserting direct ICAO provenance."""
    revision, source_fetched_at = _source_version_parts(source_version)
    columns, rows, payload_fetched_at = _source_payload(content)
    if source_fetched_at is not None and source_fetched_at != payload_fetched_at:
        raise IcaoDoc8643MirrorError("source_version fetchedAt does not match mirror payload")
    by_designator: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for row_number, raw_row in enumerate(rows, start=1):
        row = dict(zip(columns, raw_row, strict=True))
        code = row["designator"]
        if not isinstance(code, str) or not _DESIGNATOR.fullmatch(code.upper()):
            raise IcaoDoc8643MirrorError(
                f"mirror row {row_number} has an invalid or missing designator"
            )
        code = code.upper()
        for field in _FIELD_MAP:
            value = row[field]
            if value is None or value == "":
                continue
            if field == "engineCount":
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise IcaoDoc8643MirrorError(
                        f"mirror row {row_number} has an invalid engineCount"
                    )
                normalized = str(value)
            elif isinstance(value, str):
                normalized = value.strip()
            else:
                raise IcaoDoc8643MirrorError(
                    f"mirror row {row_number} has a non-string {field} value"
                )
            if normalized:
                by_designator[code][field].add(normalized)
    if not by_designator:
        raise IcaoDoc8643MirrorError("mirror payload contains no usable designators")

    records: list[ReferenceConcept | ReferenceAssertion] = []
    for code, field_values in sorted(by_designator.items()):
        concept_id = f"urn:icao:doc8643:{code}"
        records.append(
            ReferenceConcept(
                source_record_key=stable_source_record_key(MIRROR_SOURCE_ID, f"concept:{code}"),
                source_id=MIRROR_SOURCE_ID,
                source_version=source_version,
                license_id=MIRROR_LICENSE_ID,
                license_url=None,
                retrieved_at=retrieved_at,
                concept_id=concept_id,
                scheme_id=ICAO_SCHEME_ID,
                code=code,
                labels=tuple(
                    ReferenceLabel(language="en", value=value)
                    for value in sorted(field_values.get("model", set()))
                ),
            )
        )
        for field, values in sorted(field_values.items()):
            predicate_name, datatype = _FIELD_MAP[field]
            for value in sorted(values):
                records.append(
                    ReferenceAssertion(
                        source_record_key=stable_source_record_key(
                            MIRROR_SOURCE_ID, f"assertion:{code}:{field}:{value}"
                        ),
                        source_id=MIRROR_SOURCE_ID,
                        source_version=source_version,
                        license_id=MIRROR_LICENSE_ID,
                        license_url=None,
                        retrieved_at=retrieved_at,
                        subject=concept_id,
                        predicate=f"{AVIATION_NS}{predicate_name}",
                        object_kind="literal",
                        literal_value=value,
                        datatype_iri=datatype,
                        evidence_locator=(
                            f"{MIRROR_REPOSITORY_URL}/blob/{revision}/data/types.json"
                            f"#designator={code}"
                        ),
                    )
                )
    return tuple(records)


def _fetch_public_bytes(url: str, timeout: float, max_bytes: int) -> bytes:
    request = Request(url, headers={"User-Agent": "SemanticFoundry-VehicleReference/1.0"})
    with urlopen(request, timeout=timeout) as response:
        content = response.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise IcaoDoc8643MirrorError(f"public mirror response exceeds {max_bytes} bytes")
    if not content:
        raise IcaoDoc8643MirrorError("public mirror response is empty")
    return content


def fetch_latest_icao_doc8643_mirror_records(
    *,
    root: Path | None = None,
    timeout: float = 30.0,
    retrieved_at: str | None = None,
    fetcher: Callable[[str, float, int], bytes] = _fetch_public_bytes,
) -> tuple[tuple[ReferenceConcept | ReferenceAssertion, ...], RawSnapshotInfo]:
    """Fetch one immutable GitHub revision and archive the exact JSON bytes."""
    if timeout <= 0:
        raise IcaoDoc8643MirrorError("timeout must be positive")
    try:
        commit_payload = json.loads(
            fetcher(MIRROR_API_URL, timeout, MAX_COMMIT_RESPONSE_BYTES).decode("utf-8")
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IcaoDoc8643MirrorError("GitHub commit response is invalid JSON") from exc
    revision = commit_payload.get("sha") if isinstance(commit_payload, dict) else None
    if not isinstance(revision, str) or not _COMMIT_SHA.fullmatch(revision):
        raise IcaoDoc8643MirrorError("GitHub response does not contain a valid commit SHA")

    source_url = MIRROR_RAW_URL.format(revision=revision)
    content = fetcher(source_url, timeout, MAX_DATASET_BYTES)
    _, _, upstream_fetched_at = _source_payload(content)
    source_version = f"{revision}|{upstream_fetched_at}"
    retrieved_time = retrieved_at or datetime.now(UTC).isoformat()
    records = parse_icao_doc8643_mirror_records(
        content,
        source_version=source_version,
        retrieved_at=retrieved_time,
    )
    raw_info = write_raw_snapshot(
        content,
        root=(root or default_reference_root()).expanduser().resolve(),
        source_id=MIRROR_SOURCE_ID,
        source_version=source_version,
        source_url=source_url,
        license_id=MIRROR_LICENSE_ID,
        license_url=None,
        content_type="application/json",
        retrieved_at=retrieved_time,
    )
    return records, raw_info


def load_latest_icao_doc8643_mirror_from_raw(
    *, root: Path, retrieved_at: str | None = None
) -> tuple[ReferenceConcept | ReferenceAssertion, ...]:
    """Replay the newest hash-verified mirror payload without network access."""
    source_digest = hashlib.sha256(MIRROR_SOURCE_ID.encode("utf-8")).hexdigest()[:24]
    manifest_path = root / "raw" / "sources" / source_digest / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IcaoDoc8643MirrorError("cannot read the mirror raw manifest") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("source_id") != MIRROR_SOURCE_ID
        or manifest.get("schema_version") != RAW_REFERENCE_MANIFEST_VERSION
        or not isinstance(manifest.get("snapshots"), list)
    ):
        raise IcaoDoc8643MirrorError("mirror raw manifest is malformed or unsupported")
    entries = [entry for entry in manifest["snapshots"] if isinstance(entry, dict)]
    if not entries:
        raise IcaoDoc8643MirrorError("no archived mirror payload is available")
    latest = max(entries, key=lambda entry: str(entry.get("retrieved_at", "")))
    source_version = latest.get("source_version")
    snapshot_id = latest.get("id")
    if not isinstance(source_version, str):
        raise IcaoDoc8643MirrorError("mirror manifest entry has no source version")
    _source_version_parts(source_version)
    if latest.get("license_id") != MIRROR_LICENSE_ID:
        raise IcaoDoc8643MirrorError("mirror manifest license metadata is unexpected")
    if latest.get("content_type") != "application/json":
        raise IcaoDoc8643MirrorError("mirror manifest content type is unsupported")
    try:
        content = read_raw_snapshot(root, MIRROR_SOURCE_ID, str(snapshot_id))
    except RawSnapshotError as exc:
        raise IcaoDoc8643MirrorError("archived mirror bytes failed hash validation") from exc
    return parse_icao_doc8643_mirror_records(
        content,
        source_version=source_version,
        retrieved_at=retrieved_at or str(latest.get("retrieved_at", "")),
    )
