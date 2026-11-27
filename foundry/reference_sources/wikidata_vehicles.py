"""Bounded Wikidata extraction for maritime and aviation reference records."""

from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from foundry.provenance import stable_source_record_key
from foundry.reference import (
    WIKIDATA_LICENSE_ID,
    WIKIDATA_LICENSE_URL,
    WIKIDATA_SOURCE_ID,
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceError,
    ReferenceIdentifier,
    ReferenceLabel,
    ReferenceRelation,
    iter_reference_snapshot_records,
    read_reference_manifest,
)
from foundry.reference_sources.raw import (
    RAW_REFERENCE_MANIFEST_VERSION,
    RawSnapshotInfo,
    read_raw_snapshot,
    write_raw_snapshot,
)

WIKIDATA_ENDPOINT = "https://query.wikidata.org/sparql"
WIKIDATA_SOURCE_VERSION = "wikidata-sparql-live"
WIKIDATA_CONTENT_TYPE = "application/json"
# WDQS currently returns 429 to this client when queries are closer than a minute.
WIKIDATA_MIN_REQUEST_INTERVAL_SECONDS = 60.0
MAX_RETRY_AFTER_SECONDS = 300.0
MAX_WIKIDATA_PAGE_BYTES = 32 * 1024 * 1024
MAX_WIKIDATA_PAGE_SIZE = 500
MAX_WIKIDATA_RECORDS_PER_KIND = 10_000
SHIP_TYPE_QID = "Q2235308"
SHIP_CLASS_QID = "Q559026"
AIRCRAFT_FAMILY_QID = "Q15056993"
AIRCRAFT_MODEL_QID = "Q15056995"
WIKIDATA_ENTITY_SCHEME = "https://www.wikidata.org/"
WIKIDATA_P279 = "http://www.wikidata.org/prop/direct/P279"
WIKIDATA_P176 = "http://www.wikidata.org/prop/direct/P176"
_QID = re.compile(r"Q[1-9]\d*")


class WikidataVehicleError(RuntimeError):
    """Raised when a Wikidata vehicle query fails or returns invalid data."""

    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        """Store the error and optional server retry delay."""
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


@dataclass
class _VehicleRow:
    """Aggregated source values for one Wikidata QID."""

    qid: str
    labels: set[tuple[str, str]] = field(default_factory=set)
    parents: set[str] = field(default_factory=set)
    manufacturers: set[str] = field(default_factory=set)
    manufacturer_labels: set[tuple[str, str, str]] = field(default_factory=set)


@dataclass
class _RequestPacer:
    """Carry a server-imposed minimum interval across one collection run."""

    minimum_interval: float = WIKIDATA_MIN_REQUEST_INTERVAL_SECONDS
    next_allowed_at: float = 0.0

    def before_request(self) -> None:
        delay = self.next_allowed_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)

    def rate_limited(self, delay: float) -> None:
        self.minimum_interval = max(self.minimum_interval, delay)
        self.next_allowed_at = time.monotonic() + delay

    def request_succeeded(self) -> None:
        if self.minimum_interval:
            self.next_allowed_at = time.monotonic() + self.minimum_interval


def _request_pacer_for(fetcher: Callable[[str, float], bytes]) -> _RequestPacer:
    """Pace live WDQS calls while keeping deterministic injected fetchers fast."""
    return _RequestPacer(
        minimum_interval=(
            WIKIDATA_MIN_REQUEST_INTERVAL_SECONDS if fetcher is _http_get_bytes else 0.0
        )
    )


def _http_get_bytes(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "ontology-research/0.1 (vehicle reference adapter)",
            "Accept": "application/sparql-results+json, application/json;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            content = response.read(MAX_WIKIDATA_PAGE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        retry_after = None
        header = exc.headers.get("Retry-After") if exc.headers else None
        if header:
            try:
                retry_after = max(0.0, float(header))
                if not math.isfinite(retry_after):
                    retry_after = None
            except ValueError:
                try:
                    retry_after = max(
                        0.0,
                        (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds(),
                    )
                    if not math.isfinite(retry_after):
                        retry_after = None
                except (TypeError, ValueError):
                    retry_after = None
        if retry_after is not None and retry_after > MAX_RETRY_AFTER_SECONDS:
            raise WikidataVehicleError(
                "Wikidata Retry-After exceeds the 300-second refresh limit",
                retry_after_seconds=retry_after,
            ) from exc
        if exc.code == 429 and retry_after is None:
            retry_after = 60.0
        raise WikidataVehicleError(
            f"Wikidata endpoint returned HTTP {exc.code}: {exc.reason}",
            retry_after_seconds=retry_after,
        ) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise WikidataVehicleError(f"Wikidata endpoint is unreachable: {exc}") from exc
    if not content:
        raise WikidataVehicleError("Wikidata endpoint returned an empty payload")
    if len(content) > MAX_WIKIDATA_PAGE_BYTES:
        raise WikidataVehicleError(
            f"Wikidata page exceeds the {MAX_WIKIDATA_PAGE_BYTES}-byte limit"
        )
    return content


def _get_with_retry(
    url: str,
    *,
    timeout: float,
    retries: int,
    backoff: float,
    fetcher: Callable[[str, float], bytes],
    pacer: _RequestPacer | None = None,
) -> bytes:
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            if pacer is not None:
                pacer.before_request()
            content = fetcher(url, timeout)
            if pacer is not None:
                pacer.request_succeeded()
            return content
        except WikidataVehicleError as exc:
            last_error = exc
            if (
                exc.retry_after_seconds is not None
                and exc.retry_after_seconds > MAX_RETRY_AFTER_SECONDS
            ):
                raise WikidataVehicleError(
                    "refresh stopped because Retry-After exceeds the 300-second limit"
                ) from exc
            if pacer is not None and exc.retry_after_seconds:
                pacer.rate_limited(exc.retry_after_seconds)
            if attempt < retries:
                wait_seconds = max(backoff * (attempt + 1), exc.retry_after_seconds or 0.0)
                if wait_seconds:
                    time.sleep(wait_seconds)
    raise WikidataVehicleError(f"query failed after {retries + 1} attempts: {last_error}")


def build_vehicle_query(kind: str, *, cursor: str, limit: int) -> str:
    """Build one lexical keyset page over distinct vehicle taxonomy items."""
    class_qids = {
        "ship_type": SHIP_TYPE_QID,
        "ship_class": SHIP_CLASS_QID,
        "aircraft_family": AIRCRAFT_FAMILY_QID,
        "aircraft_model": AIRCRAFT_MODEL_QID,
    }
    if kind not in class_qids:
        raise ValueError(f"unsupported vehicle taxonomy kind {kind!r}")
    if cursor and not _QID.fullmatch(cursor):
        raise ValueError("cursor must be a Wikidata QID or empty")
    if isinstance(limit, bool) or not 1 <= limit <= MAX_WIKIDATA_PAGE_SIZE:
        raise ValueError(f"limit must be between 1 and {MAX_WIKIDATA_PAGE_SIZE} records")
    class_qid = class_qids[kind]
    cursor_filter = f'FILTER(?qid > "{cursor}")' if cursor else ""
    return f"""
SELECT ?item ?qid ?labelVi ?labelEn ?parent ?manufacturer
       ?manufacturerLabelVi ?manufacturerLabelEn WHERE {{
  {{
    SELECT DISTINCT ?item ?qid WHERE {{
      ?item wdt:P31 wd:{class_qid} .
      BIND(REPLACE(STR(?item), "^.*/", "") AS ?qid)
      FILTER(REGEX(?qid, "^Q[1-9][0-9]*$"))
      {cursor_filter}
    }}
    ORDER BY ?qid
    LIMIT {limit}
  }}
  OPTIONAL {{ ?item rdfs:label ?labelVi . FILTER(LANG(?labelVi) = "vi") }}
  OPTIONAL {{ ?item rdfs:label ?labelEn . FILTER(LANG(?labelEn) = "en") }}
  OPTIONAL {{ ?item wdt:P279 ?parent . }}
  OPTIONAL {{
    ?item wdt:P176 ?manufacturer .
    OPTIONAL {{
      ?manufacturer rdfs:label ?manufacturerLabelVi .
      FILTER(LANG(?manufacturerLabelVi) = "vi")
    }}
    OPTIONAL {{
      ?manufacturer rdfs:label ?manufacturerLabelEn .
      FILTER(LANG(?manufacturerLabelEn) = "en")
    }}
  }}
}}
ORDER BY ?qid
""".strip()


def _qid_from_binding(binding: object, key: str) -> str | None:
    if not isinstance(binding, dict):
        return None
    value = binding.get(key)
    if not isinstance(value, dict):
        return None
    raw = value.get("value")
    if not isinstance(raw, str):
        return None
    qid = raw.rsplit("/", 1)[-1]
    return qid if _QID.fullmatch(qid) else None


def parse_vehicle_page(content: bytes) -> tuple[_VehicleRow, ...]:
    """Parse and aggregate one SPARQL JSON page by item QID."""
    if len(content) > MAX_WIKIDATA_PAGE_BYTES:
        raise WikidataVehicleError(
            f"Wikidata page exceeds the {MAX_WIKIDATA_PAGE_BYTES}-byte limit"
        )
    try:
        data = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WikidataVehicleError("Wikidata source returned invalid UTF-8 SPARQL JSON") from exc
    results = data.get("results") if isinstance(data, dict) else None
    bindings = results.get("bindings") if isinstance(results, dict) else None
    if not isinstance(bindings, list):
        raise WikidataVehicleError("Wikidata SPARQL JSON has no results.bindings list")
    rows: dict[str, _VehicleRow] = {}
    for binding in bindings:
        if not isinstance(binding, dict):
            raise WikidataVehicleError("Wikidata SPARQL page contains a malformed binding")
        qid = _qid_from_binding(binding, "item") or _qid_from_binding(binding, "qid")
        if qid is None:
            continue
        row = rows.setdefault(qid, _VehicleRow(qid=qid))
        for field_name, language in (("labelVi", "vi"), ("labelEn", "en")):
            label = binding.get(field_name)
            value = label.get("value") if isinstance(label, dict) else None
            if isinstance(value, str) and value.strip():
                row.labels.add((language, " ".join(value.split())))
        for field_name, destination in (
            ("parent", row.parents),
            ("manufacturer", row.manufacturers),
        ):
            target_qid = _qid_from_binding(binding, field_name)
            if target_qid:
                destination.add(target_qid)
                if field_name == "manufacturer":
                    for label_field, language in (
                        ("manufacturerLabelVi", "vi"),
                        ("manufacturerLabelEn", "en"),
                    ):
                        label = binding.get(label_field)
                        value = label.get("value") if isinstance(label, dict) else None
                        if isinstance(value, str) and value.strip():
                            row.manufacturer_labels.add(
                                (target_qid, language, " ".join(value.split()))
                            )
    return tuple(rows[qid] for qid in sorted(rows))


def _sparql_url(query: str) -> str:
    return f"{WIKIDATA_ENDPOINT}?{urllib.parse.urlencode({'query': query, 'format': 'json'})}"


def collect_wikidata_maritime_records(
    *,
    root: Path,
    page_size: int = 100,
    max_records: int = 500,
    timeout: float = 60.0,
    retries: int = 2,
    backoff: float = 5.0,
    fetcher: Callable[[str, float], bytes] = _http_get_bytes,
    retrieved_at: str | None = None,
) -> tuple[tuple[ReferenceConcept | ReferenceEntity, ...], tuple[RawSnapshotInfo, ...]]:
    """Fetch bounded ship types/classes and archive every raw response page."""
    if isinstance(page_size, bool) or not 1 <= page_size <= MAX_WIKIDATA_PAGE_SIZE:
        raise ValueError(f"page_size must be between 1 and {MAX_WIKIDATA_PAGE_SIZE}")
    if isinstance(max_records, bool) or not 1 <= max_records <= MAX_WIKIDATA_RECORDS_PER_KIND:
        raise ValueError(
            f"max_records must be between 1 and {MAX_WIKIDATA_RECORDS_PER_KIND} per kind"
        )
    retrieval_time = retrieved_at or datetime.now(UTC).isoformat()
    all_rows: dict[str, dict[str, _VehicleRow]] = {"ship_type": {}, "ship_class": {}}
    raw_infos: list[RawSnapshotInfo] = []
    pacer = _request_pacer_for(fetcher)

    for kind in ("ship_type", "ship_class"):
        cursor = ""
        while len(all_rows[kind]) < max_records:
            limit = min(page_size, max_records - len(all_rows[kind]))
            url = _sparql_url(build_vehicle_query(kind, cursor=cursor, limit=limit))
            content = _get_with_retry(
                url,
                timeout=timeout,
                retries=retries,
                backoff=backoff,
                fetcher=fetcher,
                pacer=pacer,
            )
            raw_infos.append(
                write_raw_snapshot(
                    content,
                    root=root,
                    source_id=WIKIDATA_SOURCE_ID,
                    source_version=WIKIDATA_SOURCE_VERSION,
                    source_url=url,
                    license_id=WIKIDATA_LICENSE_ID,
                    license_url=WIKIDATA_LICENSE_URL,
                    content_type=WIKIDATA_CONTENT_TYPE,
                    retrieved_at=retrieval_time,
                )
            )
            page = parse_vehicle_page(content)
            if not page:
                break
            if cursor and any(row.qid <= cursor for row in page):
                raise WikidataVehicleError("Wikidata cursor page did not advance")
            for row in page:
                if len(all_rows[kind]) < max_records:
                    all_rows[kind][row.qid] = row
            cursor = page[-1].qid
            if len(page) < limit:
                break

    records = _records_from_rows(all_rows, retrieved_at=retrieval_time)
    return tuple(records), tuple(raw_infos)


def collect_wikidata_aviation_records(
    *,
    root: Path,
    page_size: int = 100,
    max_records: int = 500,
    timeout: float = 60.0,
    retries: int = 2,
    backoff: float = 5.0,
    fetcher: Callable[[str, float], bytes] = _http_get_bytes,
    retrieved_at: str | None = None,
) -> tuple[tuple[ReferenceEntity, ...], tuple[RawSnapshotInfo, ...]]:
    """Fetch bounded aircraft families/models and archive raw SPARQL pages."""
    if isinstance(page_size, bool) or not 1 <= page_size <= MAX_WIKIDATA_PAGE_SIZE:
        raise ValueError(f"page_size must be between 1 and {MAX_WIKIDATA_PAGE_SIZE}")
    if isinstance(max_records, bool) or not 1 <= max_records <= MAX_WIKIDATA_RECORDS_PER_KIND:
        raise ValueError(
            f"max_records must be between 1 and {MAX_WIKIDATA_RECORDS_PER_KIND} per kind"
        )
    retrieval_time = retrieved_at or datetime.now(UTC).isoformat()
    all_rows: dict[str, dict[str, _VehicleRow]] = {
        "aircraft_family": {},
        "aircraft_model": {},
    }
    raw_infos: list[RawSnapshotInfo] = []
    pacer = _request_pacer_for(fetcher)

    for kind in ("aircraft_family", "aircraft_model"):
        cursor = ""
        while len(all_rows[kind]) < max_records:
            limit = min(page_size, max_records - len(all_rows[kind]))
            url = _sparql_url(build_vehicle_query(kind, cursor=cursor, limit=limit))
            content = _get_with_retry(
                url,
                timeout=timeout,
                retries=retries,
                backoff=backoff,
                fetcher=fetcher,
                pacer=pacer,
            )
            raw_infos.append(
                write_raw_snapshot(
                    content,
                    root=root,
                    source_id=WIKIDATA_SOURCE_ID,
                    source_version=WIKIDATA_SOURCE_VERSION,
                    source_url=url,
                    license_id=WIKIDATA_LICENSE_ID,
                    license_url=WIKIDATA_LICENSE_URL,
                    content_type=WIKIDATA_CONTENT_TYPE,
                    retrieved_at=retrieval_time,
                )
            )
            page = parse_vehicle_page(content)
            if not page:
                break
            if cursor and any(row.qid <= cursor for row in page):
                raise WikidataVehicleError("Wikidata cursor page did not advance")
            for row in page:
                if len(all_rows[kind]) < max_records:
                    all_rows[kind][row.qid] = row
            cursor = page[-1].qid
            if len(page) < limit:
                break

    records = _records_from_aviation_rows(all_rows, retrieved_at=retrieval_time)
    return tuple(records), tuple(raw_infos)


def _records_from_rows(
    all_rows: dict[str, dict[str, _VehicleRow]], *, retrieved_at: str
) -> list[ReferenceConcept | ReferenceEntity]:
    """Normalize aggregated Wikidata rows under the shared reference contracts."""
    records: list[ReferenceConcept | ReferenceEntity] = []
    for row in all_rows["ship_type"].values():
        records.append(
            ReferenceConcept(
                source_record_key=stable_source_record_key(
                    WIKIDATA_SOURCE_ID, f"ship-type:{row.qid}"
                ),
                source_id=WIKIDATA_SOURCE_ID,
                source_version=WIKIDATA_SOURCE_VERSION,
                license_id=WIKIDATA_LICENSE_ID,
                license_url=WIKIDATA_LICENSE_URL,
                retrieved_at=retrieved_at,
                concept_id=f"https://www.wikidata.org/entity/{row.qid}",
                scheme_id="urn:vehicle:scheme:wikidata:ship-type",
                code=row.qid,
                labels=tuple(
                    ReferenceLabel(language=language, value=value)
                    for language, value in sorted(row.labels)
                ),
                broader_ids=tuple(
                    f"https://www.wikidata.org/entity/{qid}" for qid in sorted(row.parents)
                ),
            )
        )

    for row in all_rows["ship_class"].values():
        relations = [
            *(ReferenceRelation(WIKIDATA_P279, qid) for qid in sorted(row.parents)),
            *(ReferenceRelation(WIKIDATA_P176, qid) for qid in sorted(row.manufacturers)),
        ]
        records.append(
            ReferenceEntity(
                source_record_key=stable_source_record_key(
                    WIKIDATA_SOURCE_ID, f"ship-class:{row.qid}"
                ),
                source_id=WIKIDATA_SOURCE_ID,
                source_version=WIKIDATA_SOURCE_VERSION,
                license_id=WIKIDATA_LICENSE_ID,
                license_url=WIKIDATA_LICENSE_URL,
                retrieved_at=retrieved_at,
                entity_kind="design_class",
                external_ids=(ReferenceIdentifier(WIKIDATA_ENTITY_SCHEME, row.qid),),
                names=tuple(
                    ReferenceLabel(language=language, value=value)
                    for language, value in sorted(row.labels)
                ),
                relations=tuple(relations),
            )
        )

    manufacturer_labels: dict[str, set[tuple[str, str]]] = {}
    for row in all_rows["ship_class"].values():
        for qid, language, value in row.manufacturer_labels:
            manufacturer_labels.setdefault(qid, set()).add((language, value))
    referenced_manufacturers = {
        qid for row in all_rows["ship_class"].values() for qid in row.manufacturers
    }
    for qid in sorted(referenced_manufacturers):
        records.append(
            ReferenceEntity(
                source_record_key=stable_source_record_key(
                    WIKIDATA_SOURCE_ID, f"manufacturer:{qid}"
                ),
                source_id=WIKIDATA_SOURCE_ID,
                source_version=WIKIDATA_SOURCE_VERSION,
                license_id=WIKIDATA_LICENSE_ID,
                license_url=WIKIDATA_LICENSE_URL,
                retrieved_at=retrieved_at,
                entity_kind="manufacturer",
                external_ids=(ReferenceIdentifier(WIKIDATA_ENTITY_SCHEME, qid),),
                names=tuple(
                    ReferenceLabel(language=language, value=value)
                    for language, value in sorted(manufacturer_labels.get(qid, set()))
                ),
            )
        )
    return records


def _records_from_aviation_rows(
    all_rows: dict[str, dict[str, _VehicleRow]], *, retrieved_at: str
) -> list[ReferenceEntity]:
    """Normalize aircraft family/model records without treating them as instances."""
    records: list[ReferenceEntity] = []
    manufacturer_labels: dict[str, set[tuple[str, str]]] = {}
    referenced_manufacturers: set[str] = set()

    for kind, entity_kind in (
        ("aircraft_family", "vehicle_family"),
        ("aircraft_model", "vehicle_model"),
    ):
        for row in all_rows[kind].values():
            for qid, language, value in row.manufacturer_labels:
                manufacturer_labels.setdefault(qid, set()).add((language, value))
            referenced_manufacturers.update(row.manufacturers)
            relations = [
                *(ReferenceRelation(WIKIDATA_P279, qid) for qid in sorted(row.parents)),
                *(ReferenceRelation(WIKIDATA_P176, qid) for qid in sorted(row.manufacturers)),
            ]
            records.append(
                ReferenceEntity(
                    source_record_key=stable_source_record_key(
                        WIKIDATA_SOURCE_ID, f"{kind.replace('_', '-')}:{row.qid}"
                    ),
                    source_id=WIKIDATA_SOURCE_ID,
                    source_version=WIKIDATA_SOURCE_VERSION,
                    license_id=WIKIDATA_LICENSE_ID,
                    license_url=WIKIDATA_LICENSE_URL,
                    retrieved_at=retrieved_at,
                    entity_kind=entity_kind,
                    external_ids=(ReferenceIdentifier(WIKIDATA_ENTITY_SCHEME, row.qid),),
                    names=tuple(
                        ReferenceLabel(language=language, value=value)
                        for language, value in sorted(row.labels)
                    ),
                    relations=tuple(relations),
                )
            )

    for qid in sorted(referenced_manufacturers):
        records.append(
            ReferenceEntity(
                source_record_key=stable_source_record_key(
                    WIKIDATA_SOURCE_ID, f"manufacturer:{qid}"
                ),
                source_id=WIKIDATA_SOURCE_ID,
                source_version=WIKIDATA_SOURCE_VERSION,
                license_id=WIKIDATA_LICENSE_ID,
                license_url=WIKIDATA_LICENSE_URL,
                retrieved_at=retrieved_at,
                entity_kind="manufacturer",
                external_ids=(ReferenceIdentifier(WIKIDATA_ENTITY_SCHEME, qid),),
                names=tuple(
                    ReferenceLabel(language=language, value=value)
                    for language, value in sorted(manufacturer_labels.get(qid, set()))
                ),
            )
        )
    return records


def load_wikidata_maritime_records_from_raw(
    *, root: Path, retrieved_at: str | None = None, allow_partial: bool = False
) -> tuple[ReferenceConcept | ReferenceEntity, ...]:
    """Replay archived ship taxonomy pages, requiring a paired batch by default."""
    manifest_paths = sorted((root / "raw" / "sources").glob("*/manifest.json"))
    batches: dict[str, dict[str, list[tuple[str, dict[str, object]]]]] = {
        "ship_type": {},
        "ship_class": {},
    }
    for manifest_path in manifest_paths:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise WikidataVehicleError(f"cannot read raw manifest {manifest_path}") from exc
        if not isinstance(manifest, dict) or manifest.get("source_id") != WIKIDATA_SOURCE_ID:
            continue
        if manifest.get("schema_version") != RAW_REFERENCE_MANIFEST_VERSION:
            raise WikidataVehicleError(f"unsupported raw manifest version at {manifest_path}")
        entries = manifest.get("snapshots")
        if not isinstance(entries, list):
            raise WikidataVehicleError(f"malformed Wikidata raw manifest {manifest_path}")
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            source_url = entry.get("source_url")
            retrieved = entry.get("retrieved_at")
            snapshot_id = entry.get("id")
            if not all(isinstance(value, str) for value in (source_url, retrieved, snapshot_id)):
                continue
            query_values = parse_qs(urlparse(source_url).query).get("query", [])
            if not query_values:
                continue
            query = query_values[0]
            kind = None
            if f"?item wdt:P31 wd:{SHIP_TYPE_QID}" in query:
                kind = "ship_type"
            elif f"?item wdt:P31 wd:{SHIP_CLASS_QID}" in query:
                kind = "ship_class"
            if kind is not None:
                batches[kind].setdefault(retrieved, []).append((snapshot_id, entry))

    if allow_partial:
        return _replay_latest_taxonomy_pages(
            root=root,
            batches=batches,
            kinds=("ship_type", "ship_class"),
            record_builder=_records_from_rows,
            retrieved_at=retrieved_at,
            error_message="no archived ship-type or ship-class query pages",
        )

    all_rows: dict[str, dict[str, _VehicleRow]] = {"ship_type": {}, "ship_class": {}}
    common_times = set(batches["ship_type"]) & set(batches["ship_class"])
    if not common_times:
        raise WikidataVehicleError("no complete archived ship-type and ship-class query batch")
    latest_time = max(
        common_times,
        key=lambda value: datetime.fromisoformat(value.replace("Z", "+00:00")),
    )
    for kind, runs in batches.items():
        pages = runs[latest_time]
        ordered_pages = sorted(pages, key=lambda pair: _query_cursor(pair[1]))
        previous_cursor = ""
        for snapshot_id, entry in ordered_pages:
            if _query_cursor(entry) != previous_cursor:
                raise WikidataVehicleError(f"archived {kind} pages have a cursor gap")
            if entry.get("source_version") != WIKIDATA_SOURCE_VERSION:
                raise WikidataVehicleError("raw Wikidata source version is unsupported")
            if entry.get("license_id") != WIKIDATA_LICENSE_ID:
                raise WikidataVehicleError("raw Wikidata license metadata is unexpected")
            content = read_raw_snapshot(root, WIKIDATA_SOURCE_ID, snapshot_id)
            page = parse_vehicle_page(content)
            if page and previous_cursor and any(row.qid <= previous_cursor for row in page):
                raise WikidataVehicleError(f"archived {kind} pages overlap or regress by cursor")
            for row in page:
                all_rows[kind][row.qid] = row
            if page:
                previous_cursor = page[-1].qid

    retrieval_time = retrieved_at or latest_time
    return tuple(_records_from_rows(all_rows, retrieved_at=retrieval_time))


def load_wikidata_aviation_records_from_raw(
    *, root: Path, retrieved_at: str | None = None, allow_partial: bool = False
) -> tuple[ReferenceEntity, ...]:
    """Replay archived aircraft pages, requiring a paired batch by default."""
    manifest_paths = sorted((root / "raw" / "sources").glob("*/manifest.json"))
    batches: dict[str, dict[str, list[tuple[str, dict[str, object]]]]] = {
        "aircraft_family": {},
        "aircraft_model": {},
    }
    for manifest_path in manifest_paths:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise WikidataVehicleError(f"cannot read raw manifest {manifest_path}") from exc
        if not isinstance(manifest, dict) or manifest.get("source_id") != WIKIDATA_SOURCE_ID:
            continue
        if manifest.get("schema_version") != RAW_REFERENCE_MANIFEST_VERSION:
            raise WikidataVehicleError(f"unsupported raw manifest version at {manifest_path}")
        entries = manifest.get("snapshots")
        if not isinstance(entries, list):
            raise WikidataVehicleError(f"malformed Wikidata raw manifest {manifest_path}")
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            source_url = entry.get("source_url")
            retrieved = entry.get("retrieved_at")
            snapshot_id = entry.get("id")
            if not all(isinstance(value, str) for value in (source_url, retrieved, snapshot_id)):
                continue
            query = parse_qs(urlparse(source_url).query).get("query", [""])[0]
            kind = None
            if f"?item wdt:P31 wd:{AIRCRAFT_FAMILY_QID}" in query:
                kind = "aircraft_family"
            elif f"?item wdt:P31 wd:{AIRCRAFT_MODEL_QID}" in query:
                kind = "aircraft_model"
            if kind is not None:
                batches[kind].setdefault(retrieved, []).append((snapshot_id, entry))

    if allow_partial:
        return _replay_latest_taxonomy_pages(
            root=root,
            batches=batches,
            kinds=("aircraft_family", "aircraft_model"),
            record_builder=_records_from_aviation_rows,
            retrieved_at=retrieved_at,
            error_message="no archived aircraft-family or aircraft-model query pages",
        )

    common_times = set(batches["aircraft_family"]) & set(batches["aircraft_model"])
    if not common_times:
        raise WikidataVehicleError(
            "no complete archived aircraft-family and aircraft-model query batch"
        )
    latest_time = max(
        common_times,
        key=lambda value: datetime.fromisoformat(value.replace("Z", "+00:00")),
    )
    all_rows: dict[str, dict[str, _VehicleRow]] = {
        "aircraft_family": {},
        "aircraft_model": {},
    }
    for kind, runs in batches.items():
        ordered_pages = sorted(runs[latest_time], key=lambda pair: _query_cursor(pair[1]))
        previous_cursor = ""
        for snapshot_id, entry in ordered_pages:
            if _query_cursor(entry) != previous_cursor:
                raise WikidataVehicleError(f"archived {kind} pages have a cursor gap")
            if entry.get("source_version") != WIKIDATA_SOURCE_VERSION:
                raise WikidataVehicleError("raw Wikidata source version is unsupported")
            if entry.get("license_id") != WIKIDATA_LICENSE_ID:
                raise WikidataVehicleError("raw Wikidata license metadata is unexpected")
            content = read_raw_snapshot(root, WIKIDATA_SOURCE_ID, snapshot_id)
            page = parse_vehicle_page(content)
            if page and previous_cursor and any(row.qid <= previous_cursor for row in page):
                raise WikidataVehicleError(f"archived {kind} pages overlap or regress by cursor")
            for row in page:
                all_rows[kind][row.qid] = row
            if page:
                previous_cursor = page[-1].qid

    return tuple(_records_from_aviation_rows(all_rows, retrieved_at=retrieved_at or latest_time))


def _query_cursor(entry: dict[str, object]) -> str:
    """Extract a QID cursor from a raw SPARQL request URL."""
    source_url = entry.get("source_url")
    if not isinstance(source_url, str):
        return ""
    query = parse_qs(urlparse(source_url).query).get("query", [""])[0]
    match = re.search(r'FILTER\(\?qid > "(Q[1-9]\d*)"\)', query)
    return match.group(1) if match else ""


def _replay_latest_taxonomy_pages(
    *,
    root: Path,
    batches: dict[str, dict[str, list[tuple[str, dict[str, object]]]]],
    kinds: tuple[str, ...],
    record_builder: Callable[..., list[ReferenceConcept | ReferenceEntity]],
    retrieved_at: str | None,
    error_message: str,
) -> tuple[ReferenceConcept | ReferenceEntity, ...]:
    """Normalize the newest archived prefix for each taxonomy independently."""
    records: list[ReferenceConcept | ReferenceEntity] = []
    for kind in kinds:
        runs = batches[kind]
        if not runs:
            continue
        latest_time = max(
            runs,
            key=lambda value: datetime.fromisoformat(value.replace("Z", "+00:00")),
        )
        pages = sorted(runs[latest_time], key=lambda pair: _query_cursor(pair[1]))
        rows = _read_wikidata_page_batch(root=root, kind=kind, pages=pages)
        if not rows:
            continue
        all_rows = {name: {} for name in kinds}
        all_rows[kind] = rows
        records.extend(
            record_builder(
                all_rows,
                retrieved_at=retrieved_at or latest_time,
            )
        )
    if not records:
        raise WikidataVehicleError(error_message)
    return tuple(sorted(records, key=lambda record: record.source_record_key))


def _read_wikidata_page_batch(
    *, root: Path, kind: str, pages: list[tuple[str, dict[str, object]]]
) -> dict[str, _VehicleRow]:
    """Read a cursor-contiguous archived prefix for one taxonomy query run."""
    rows: dict[str, _VehicleRow] = {}
    previous_cursor = ""
    for snapshot_id, entry in pages:
        if _query_cursor(entry) != previous_cursor:
            raise WikidataVehicleError(f"archived {kind} pages have a cursor gap")
        if entry.get("source_version") != WIKIDATA_SOURCE_VERSION:
            raise WikidataVehicleError("raw Wikidata source version is unsupported")
        if entry.get("license_id") != WIKIDATA_LICENSE_ID:
            raise WikidataVehicleError("raw Wikidata license metadata is unexpected")
        content = read_raw_snapshot(root, WIKIDATA_SOURCE_ID, snapshot_id)
        page = parse_vehicle_page(content)
        if page and previous_cursor and any(row.qid <= previous_cursor for row in page):
            raise WikidataVehicleError(f"archived {kind} pages overlap or regress by cursor")
        for row in page:
            if row.qid in rows:
                raise WikidataVehicleError(f"archived {kind} pages contain duplicate QIDs")
            rows[row.qid] = row
        if len(rows) > MAX_WIKIDATA_RECORDS_PER_KIND:
            raise WikidataVehicleError(
                f"archived {kind} batch exceeds the {MAX_WIKIDATA_RECORDS_PER_KIND}-record limit"
            )
        if page:
            previous_cursor = page[-1].qid
    return rows


def merge_wikidata_records_with_latest_snapshot(
    *, root: Path, records: Iterable[ReferenceConcept | ReferenceEntity]
) -> Iterator[ReferenceConcept | ReferenceEntity | ReferenceAssertion]:
    """Stream a partial refresh over the latest snapshot without loading it all."""
    updates: dict[tuple[type, str], ReferenceConcept | ReferenceEntity] = {}
    for record in records:
        key = (type(record), record.source_record_key)
        previous_update = updates.get(key)
        if previous_update is not None and previous_update != record:
            raise WikidataVehicleError(
                "Wikidata update has conflicting rows for source_record_key "
                f"{record.source_record_key!r}"
            )
        updates[key] = record
    if not updates:
        raise WikidataVehicleError("cannot merge an empty Wikidata reference update")
    metadata = {
        (record.source_id, record.source_version, record.license_id, record.license_url)
        for record in updates.values()
    }
    if len(metadata) != 1:
        raise WikidataVehicleError("Wikidata update contains mixed source metadata")
    source_id, source_version, license_id, license_url = next(iter(metadata))
    try:
        manifest = read_reference_manifest(root, source_id)
    except ReferenceError as exc:
        if "no reference manifest for source" not in str(exc):
            raise
        return iter(
            sorted(
                updates.values(),
                key=lambda record: (type(record).__name__, record.source_record_key),
            )
        )

    wanted = manifest.get("latest")
    entry = next(
        (
            snapshot
            for snapshot in manifest["snapshots"]
            if isinstance(snapshot, dict) and snapshot.get("id") == wanted
        ),
        None,
    )
    if entry is None:
        raise WikidataVehicleError("latest Wikidata snapshot is not registered in its manifest")
    if (
        entry.get("source_version"),
        entry.get("license_id"),
        entry.get("license_url"),
    ) != (source_version, license_id, license_url):
        raise WikidataVehicleError(
            "partial Wikidata refresh cannot merge across source version or license changes"
        )

    def merged_records() -> Iterator[ReferenceConcept | ReferenceEntity | ReferenceAssertion]:
        for previous in iter_reference_snapshot_records(root, source_id, str(wanted)):
            replacement = updates.pop((type(previous), previous.source_record_key), None)
            yield replacement if replacement is not None else previous
        yield from sorted(
            updates.values(),
            key=lambda record: (type(record).__name__, record.source_record_key),
        )

    return merged_records()
