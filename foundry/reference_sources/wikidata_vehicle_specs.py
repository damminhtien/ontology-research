"""Fetch and replay source-reported Wikidata vehicle reference quantities."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse

from foundry.provenance import stable_source_record_key
from foundry.reference import (
    WIKIDATA_LICENSE_ID,
    WIKIDATA_LICENSE_URL,
    WIKIDATA_SOURCE_ID,
    ReferenceAssertion,
    ReferenceEntity,
    ReferenceQualifier,
    ReferenceSnapshot,
    default_reference_root,
    read_reference_snapshot,
    write_reference_snapshot,
)
from foundry.reference_contracts import ReferenceConcept
from foundry.reference_sources.raw import (
    RAW_REFERENCE_MANIFEST_VERSION,
    RawSnapshotError,
    RawSnapshotInfo,
    read_raw_snapshot,
    write_raw_snapshot,
)
from foundry.reference_sources.wikidata_vehicles import (
    WIKIDATA_ENTITY_SCHEME,
    WIKIDATA_SOURCE_VERSION,
    WikidataVehicleError,
    _get_with_retry,
    _http_get_bytes,
    _request_pacer_for,
)

VEHICLE_NS = "https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#"
WIKIDATA_ENTITY_BASE = "https://www.wikidata.org/entity/"
WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
XSD_DECIMAL = "http://www.w3.org/2001/XMLSchema#decimal"
VEHICLE_HAS_SPECIFICATION = f"{VEHICLE_NS}hasSpecification"
VEHICLE_SPECIFICATION_KIND = f"{VEHICLE_NS}specificationKind"
VEHICLE_SPECIFICATION_VALUE = f"{VEHICLE_NS}specificationValue"
VEHICLE_SPECIFICATION_UNIT = f"{VEHICLE_NS}specificationUnit"
DEFAULT_MAX_ENTITIES = 25
MAX_ENTITIES_PER_QUERY = 50
DEFAULT_MAX_MODELS = DEFAULT_MAX_ENTITIES
MAX_MODELS_PER_QUERY = MAX_ENTITIES_PER_QUERY
_QID = re.compile(r"Q[1-9]\d*")
_ENTITY_ID = re.compile(r"[QPL][1-9]\d*(?:-[FS][1-9]\d*)?")
_SPECIFICATIONS = {
    "P2043": "length",
    "P2048": "height",
    "P2049": "width",
    "P2050": "wingspan",
    "P2052": "speed",
    "P2067": "mass",
}


@dataclass(frozen=True, init=False)
class VehicleSpecificationBatch:
    """One source response, including entities that returned no quantities."""

    entity_qids: tuple[str, ...]
    assertions: tuple[ReferenceAssertion, ...]
    raw_snapshot_ids: tuple[str, ...] = ()

    def __init__(
        self,
        entity_qids: tuple[str, ...] | None = None,
        assertions: tuple[ReferenceAssertion, ...] = (),
        raw_snapshot_ids: tuple[str, ...] = (),
        *,
        model_qids: tuple[str, ...] | None = None,
    ) -> None:
        """Build a batch and accept the former model-only keyword as an alias."""
        if entity_qids is not None and model_qids is not None:
            raise ValueError("provide entity_qids or model_qids, not both")
        qids = entity_qids if entity_qids is not None else model_qids
        object.__setattr__(self, "entity_qids", tuple(qids or ()))
        object.__setattr__(self, "assertions", tuple(assertions))
        object.__setattr__(self, "raw_snapshot_ids", tuple(raw_snapshot_ids))

    @property
    def model_qids(self) -> tuple[str, ...]:
        """Backward-compatible alias for older model-only callers."""
        return self.entity_qids


@dataclass
class _QuantityRow:
    """Aggregated values for one Wikidata statement GUID."""

    entity_qid: str
    property_id: str
    kind: str
    statement_iri: str
    amount: str
    unit_iri: str | None
    lower_bound: str | None
    upper_bound: str | None
    rank_iri: str
    qualifiers: set[ReferenceQualifier]


def build_vehicle_specification_url(entity_qids: tuple[str, ...] | list[str]) -> str:
    """Build one bounded MediaWiki API request for selected reference claims."""
    qids = _validated_entity_qids(entity_qids)
    if len(qids) > MAX_ENTITIES_PER_QUERY:
        raise ValueError(f"a request may contain at most {MAX_ENTITIES_PER_QUERY} entity QIDs")
    params = urlencode(
        {
            "action": "wbgetentities",
            "ids": "|".join(qids),
            "props": "claims",
            "format": "json",
            "formatversion": "2",
        }
    )
    return f"{WIKIDATA_API_URL}?{params}"


def select_vehicle_reference_qids(
    snapshot: ReferenceSnapshot,
    *,
    entity_kind: str = "vehicle_model",
    max_entities: int = DEFAULT_MAX_ENTITIES,
    requested_qids: tuple[str, ...] | list[str] = (),
) -> tuple[str, ...]:
    """Choose a bounded model or design-class batch from a source snapshot."""
    if entity_kind not in {"vehicle_model", "design_class"}:
        raise ValueError("entity_kind must be 'vehicle_model' or 'design_class'")
    if isinstance(max_entities, bool) or not 1 <= max_entities <= MAX_ENTITIES_PER_QUERY:
        raise ValueError(f"max_entities must be between 1 and {MAX_ENTITIES_PER_QUERY}")
    available = {
        qid
        for entity in snapshot.entities
        if entity.entity_kind == entity_kind
        if (qid := _wikidata_qid(entity)) is not None
    }
    if requested_qids:
        qids = _validated_entity_qids(requested_qids)
        if len(qids) > max_entities:
            raise WikidataVehicleError(
                f"requested entity count exceeds max_entities={max_entities}"
            )
        missing = sorted(set(qids) - available)
        if missing:
            raise WikidataVehicleError(
                f"requested QIDs are not {entity_kind} entities in the current Wikidata snapshot: "
                + ", ".join(missing)
            )
        return qids
    ordered = sorted(available, key=lambda value: int(value[1:]))
    if not ordered:
        raise WikidataVehicleError(
            f"the latest Wikidata snapshot contains no {entity_kind} entities"
        )
    return tuple(ordered[:max_entities])


def select_vehicle_model_qids(
    snapshot: ReferenceSnapshot,
    *,
    max_models: int = DEFAULT_MAX_MODELS,
    requested_qids: tuple[str, ...] | list[str] = (),
) -> tuple[str, ...]:
    """Backward-compatible model-only selector."""
    return select_vehicle_reference_qids(
        snapshot,
        entity_kind="vehicle_model",
        max_entities=max_models,
        requested_qids=requested_qids,
    )


def parse_vehicle_specification_page(
    content: bytes, *, retrieved_at: str
) -> VehicleSpecificationBatch:
    """Parse raw quantity claims while preserving statement and qualifier data."""
    try:
        payload = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WikidataVehicleError("Wikidata specification response is not valid JSON") from exc
    if not isinstance(payload, dict) or "error" in payload:
        raise WikidataVehicleError("Wikidata specification API returned an error response")
    entities = payload.get("entities")
    if not isinstance(entities, dict):
        raise WikidataVehicleError("Wikidata specification response has no entities object")

    entity_qids: set[str] = set()
    rows: dict[tuple[str, str, str], _QuantityRow] = {}
    for entity_qid, entity in entities.items():
        if not isinstance(entity_qid, str) or not _QID.fullmatch(entity_qid):
            raise WikidataVehicleError("Wikidata specification response has an invalid entity QID")
        if not isinstance(entity, dict) or "missing" in entity:
            raise WikidataVehicleError(f"Wikidata API did not return entity {entity_qid}")
        entity_qids.add(entity_qid)
        claims = entity.get("claims", {})
        if not isinstance(claims, dict):
            raise WikidataVehicleError(f"Wikidata entity {entity_qid} has malformed claims")
        for property_id, kind in _SPECIFICATIONS.items():
            statements = claims.get(property_id, [])
            if not isinstance(statements, list):
                raise WikidataVehicleError(f"Wikidata property {property_id} claims are malformed")
            for statement in statements:
                row = _quantity_row_from_statement(entity_qid, property_id, kind, statement)
                if row is not None:
                    rows[(entity_qid, property_id, row.statement_iri)] = row

    assertions = tuple(
        assertion
        for key in sorted(rows)
        for assertion in _quantity_assertions(rows[key], retrieved_at=retrieved_at)
    )
    if not entity_qids:
        raise WikidataVehicleError("Wikidata specification response returned no entities")
    return VehicleSpecificationBatch(tuple(sorted(entity_qids)), assertions)


def collect_wikidata_vehicle_specifications(
    *,
    root: Path,
    entity_qids: tuple[str, ...] | list[str] = (),
    model_qids: tuple[str, ...] | list[str] | None = None,
    timeout: float = 60.0,
    retries: int = 2,
    backoff: float = 5.0,
    fetcher=_http_get_bytes,
    retrieved_at: str | None = None,
) -> tuple[VehicleSpecificationBatch, RawSnapshotInfo]:
    """Fetch one bounded API response and archive the exact bytes for replay."""
    if model_qids is not None:
        if entity_qids:
            raise ValueError("provide entity_qids or the legacy model_qids, not both")
        entity_qids = model_qids
    qids = _validated_entity_qids(entity_qids)
    if len(qids) > MAX_ENTITIES_PER_QUERY:
        raise ValueError(f"a request may contain at most {MAX_ENTITIES_PER_QUERY} entity QIDs")
    retrieval_time = retrieved_at or datetime.now(UTC).isoformat()
    source_url = build_vehicle_specification_url(qids)
    content = _get_with_retry(
        source_url,
        timeout=timeout,
        retries=retries,
        backoff=backoff,
        fetcher=fetcher,
        pacer=_request_pacer_for(fetcher),
    )
    raw_info = write_raw_snapshot(
        content,
        root=root,
        source_id=WIKIDATA_SOURCE_ID,
        source_version=WIKIDATA_SOURCE_VERSION,
        source_url=source_url,
        license_id=WIKIDATA_LICENSE_ID,
        license_url=WIKIDATA_LICENSE_URL,
        content_type="application/json",
        retrieved_at=retrieval_time,
    )
    batch = parse_vehicle_specification_page(content, retrieved_at=retrieval_time)
    if set(batch.entity_qids) != set(qids):
        missing = sorted(set(qids) - set(batch.entity_qids))
        unexpected = sorted(set(batch.entity_qids) - set(qids))
        raise WikidataVehicleError(
            f"Wikidata specification response selection mismatch: missing={missing}, "
            f"unexpected={unexpected}"
        )
    return VehicleSpecificationBatch(batch.entity_qids, batch.assertions, (raw_info.id,)), raw_info


def load_latest_wikidata_vehicle_specifications_from_raw(
    *,
    root: Path,
) -> VehicleSpecificationBatch:
    """Replay the latest archived specification response without network access."""
    source_digest = hashlib.sha256(WIKIDATA_SOURCE_ID.encode("utf-8")).hexdigest()[:24]
    manifest_path = root / "raw" / "sources" / source_digest / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WikidataVehicleError("cannot read the Wikidata raw source manifest") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("source_id") != WIKIDATA_SOURCE_ID
        or manifest.get("schema_version") != RAW_REFERENCE_MANIFEST_VERSION
        or not isinstance(manifest.get("snapshots"), list)
    ):
        raise WikidataVehicleError("Wikidata raw source manifest is malformed or unsupported")
    entries = []
    for entry in manifest["snapshots"]:
        if not isinstance(entry, dict) or entry.get("source_version") != WIKIDATA_SOURCE_VERSION:
            continue
        source_url = entry.get("source_url")
        if not isinstance(source_url, str):
            continue
        params = parse_qs(urlparse(source_url).query)
        if (
            params.get("action") == ["wbgetentities"]
            and params.get("props") == ["claims"]
            and params.get("formatversion") == ["2"]
        ):
            entries.append(entry)
    if not entries:
        raise WikidataVehicleError(
            "no archived Wikidata vehicle specification response is available"
        )
    latest = max(entries, key=lambda entry: str(entry.get("retrieved_at", "")))
    snapshot_id = latest.get("id")
    retrieved_at = latest.get("retrieved_at")
    source_url = latest.get("source_url")
    if (
        not isinstance(snapshot_id, str)
        or not isinstance(retrieved_at, str)
        or not isinstance(source_url, str)
    ):
        raise WikidataVehicleError("archived Wikidata specification entry is incomplete")
    if (
        latest.get("content_type") != "application/json"
        or latest.get("license_id") != WIKIDATA_LICENSE_ID
    ):
        raise WikidataVehicleError("archived Wikidata specification metadata is unexpected")
    try:
        content = read_raw_snapshot(root, WIKIDATA_SOURCE_ID, snapshot_id)
    except RawSnapshotError as exc:
        raise WikidataVehicleError(
            "archived Wikidata specification bytes failed hash validation"
        ) from exc
    batch = parse_vehicle_specification_page(content, retrieved_at=retrieved_at)
    requested_qids = _validated_entity_qids(
        parse_qs(urlparse(source_url).query).get("ids", [""])[0].split("|")
    )
    if set(batch.entity_qids) != set(requested_qids):
        raise WikidataVehicleError("archived Wikidata response does not match its request QIDs")
    return VehicleSpecificationBatch(batch.entity_qids, batch.assertions, (snapshot_id,))


def merge_vehicle_specification_batch(
    snapshot: ReferenceSnapshot, batch: VehicleSpecificationBatch
) -> tuple[ReferenceConcept | ReferenceEntity | ReferenceAssertion, ...]:
    """Replace specifications for selected reference entities, preserving other records."""
    selected_qids = set(_validated_entity_qids(batch.entity_qids))
    available_qids = {
        qid
        for entity in snapshot.entities
        if entity.entity_kind in {"vehicle_model", "design_class"}
        if (qid := _wikidata_qid(entity)) is not None
    }
    missing = sorted(selected_qids - available_qids)
    if missing:
        raise WikidataVehicleError(
            "specification batch refers to entities absent from the reference snapshot: "
            + ", ".join(missing)
        )

    model_iris = {f"{WIKIDATA_ENTITY_BASE}{qid}" for qid in selected_qids}
    specification_iris = {
        assertion.object_id
        for assertion in snapshot.assertions
        if assertion.subject in model_iris
        and assertion.predicate == VEHICLE_HAS_SPECIFICATION
        and assertion.object_kind == "entity"
        and assertion.object_id is not None
    }
    kept_assertions = tuple(
        assertion
        for assertion in snapshot.assertions
        if not (
            assertion.subject in model_iris and assertion.predicate == VEHICLE_HAS_SPECIFICATION
        )
        and assertion.subject not in specification_iris
    )
    records = (*snapshot.concepts, *snapshot.entities, *kept_assertions, *batch.assertions)
    return tuple(sorted(records, key=lambda record: record.source_record_key))


def build_vehicle_specification_snapshot(
    *,
    root: Path | None = None,
    batch: VehicleSpecificationBatch,
) -> tuple[str, int, int]:
    """Merge one verified quantity batch into the current Wikidata snapshot."""
    reference_root = (root or default_reference_root()).expanduser().resolve()
    snapshot = read_reference_snapshot(reference_root, WIKIDATA_SOURCE_ID)
    records = merge_vehicle_specification_batch(snapshot, batch)
    info = write_reference_snapshot(records, root=reference_root)
    return info.id, len(batch.entity_qids), len(batch.assertions)


def _quantity_assertions(row: _QuantityRow, *, retrieved_at: str) -> tuple[ReferenceAssertion, ...]:
    statement_id = row.statement_iri.rsplit("/", 1)[-1]
    specification_id = "urn:vehicle:specification:" + quote(
        f"{row.entity_qid}:{row.property_id}:{statement_id}", safe="-._~"
    )
    entity_id = f"{WIKIDATA_ENTITY_BASE}{row.entity_qid}"
    qualifiers = set(row.qualifiers)
    qualifiers.add(ReferenceQualifier("wikibaseRank", row.rank_iri))
    if row.lower_bound is not None:
        qualifiers.add(ReferenceQualifier("quantityLowerBound", row.lower_bound, XSD_DECIMAL))
    if row.upper_bound is not None:
        qualifiers.add(ReferenceQualifier("quantityUpperBound", row.upper_bound, XSD_DECIMAL))
    spec_qualifiers = tuple(sorted(qualifiers, key=lambda item: (item.name, item.value)))

    def assertion(field: str, subject: str, predicate: str, object_kind: str, value: str):
        return ReferenceAssertion(
            source_record_key=stable_source_record_key(
                WIKIDATA_SOURCE_ID,
                f"vehicle-specification:{row.entity_qid}:{row.property_id}:{statement_id}:{field}",
            ),
            source_id=WIKIDATA_SOURCE_ID,
            source_version=WIKIDATA_SOURCE_VERSION,
            license_id=WIKIDATA_LICENSE_ID,
            license_url=WIKIDATA_LICENSE_URL,
            retrieved_at=retrieved_at,
            subject=subject,
            predicate=predicate,
            object_kind=object_kind,
            object_id=value if object_kind == "entity" else None,
            literal_value=value if object_kind == "literal" else None,
            datatype_iri=(XSD_DECIMAL if field == "value" else XSD_STRING)
            if object_kind == "literal"
            else None,
            unit_iri=row.unit_iri if field == "value" else None,
            evidence_locator=row.statement_iri,
            evidence_text=(
                f"Wikidata {row.property_id} {row.kind} quantity on {row.entity_qid}; "
                "raw amount and source unit preserved"
            ),
            qualifiers=spec_qualifiers if field == "value" else (),
        )

    assertions = (
        assertion("link", entity_id, VEHICLE_HAS_SPECIFICATION, "entity", specification_id),
        assertion("kind", specification_id, VEHICLE_SPECIFICATION_KIND, "literal", row.kind),
        assertion("value", specification_id, VEHICLE_SPECIFICATION_VALUE, "literal", row.amount),
    )
    if row.unit_iri is not None:
        assertions += (
            assertion("unit", specification_id, VEHICLE_SPECIFICATION_UNIT, "entity", row.unit_iri),
        )
    return assertions


def _quantity_row_from_statement(
    entity_qid: str, property_id: str, kind: str, statement: object
) -> _QuantityRow | None:
    if not isinstance(statement, dict):
        raise WikidataVehicleError(f"Wikidata property {property_id} has a malformed statement")
    if statement.get("rank") == "deprecated":
        return None
    statement_id = statement.get("id")
    mainsnak = statement.get("mainsnak")
    if not isinstance(statement_id, str) or not statement_id.startswith(f"{entity_qid}$"):
        raise WikidataVehicleError(f"Wikidata property {property_id} has an invalid statement ID")
    if not isinstance(mainsnak, dict):
        raise WikidataVehicleError(f"Wikidata statement {statement_id} has no main snak")
    data_value = mainsnak.get("datavalue")
    if mainsnak.get("snaktype") != "value" or not isinstance(data_value, dict):
        return None
    value = data_value.get("value")
    if data_value.get("type") != "quantity" or not isinstance(value, dict):
        raise WikidataVehicleError(f"Wikidata statement {statement_id} is not a quantity")
    amount = value.get("amount")
    raw_unit = value.get("unit")
    if not isinstance(amount, str) or not amount or not isinstance(raw_unit, str):
        raise WikidataVehicleError(f"Wikidata statement {statement_id} has an incomplete quantity")
    try:
        decimal_amount = Decimal(amount)
    except InvalidOperation as exc:
        raise WikidataVehicleError("Wikidata quantity amount is not a decimal") from exc
    if not decimal_amount.is_finite():
        raise WikidataVehicleError("Wikidata quantity amount must be finite")
    unit_iri = None if raw_unit == "1" else raw_unit
    if unit_iri is not None and not urlparse(unit_iri).scheme:
        raise WikidataVehicleError(f"Wikidata statement {statement_id} has an invalid unit IRI")
    rank = statement.get("rank")
    if rank not in {"normal", "preferred"}:
        raise WikidataVehicleError(f"Wikidata statement {statement_id} has an invalid rank")

    qualifiers: set[ReferenceQualifier] = set()
    raw_qualifiers = statement.get("qualifiers", {})
    if not isinstance(raw_qualifiers, dict):
        raise WikidataVehicleError(f"Wikidata statement {statement_id} has malformed qualifiers")
    for qualifier_id, snaks in raw_qualifiers.items():
        if not isinstance(qualifier_id, str) or not isinstance(snaks, list):
            raise WikidataVehicleError(
                f"Wikidata statement {statement_id} has malformed qualifiers"
            )
        for snak in snaks:
            qualifier = _qualifier_from_snak(qualifier_id, snak)
            if qualifier is not None:
                qualifiers.add(qualifier)

    lower_bound = _optional_quantity_bound(value.get("lowerBound"))
    upper_bound = _optional_quantity_bound(value.get("upperBound"))
    return _QuantityRow(
        entity_qid=entity_qid,
        property_id=property_id,
        kind=kind,
        statement_iri=f"{WIKIDATA_ENTITY_BASE}statement/{quote(statement_id, safe='$')}",
        amount=amount,
        unit_iri=unit_iri,
        lower_bound=lower_bound if isinstance(lower_bound, str) else None,
        upper_bound=upper_bound if isinstance(upper_bound, str) else None,
        rank_iri=f"http://wikiba.se/ontology#{rank.title()}Rank",
        qualifiers=qualifiers,
    )


def _optional_quantity_bound(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise WikidataVehicleError("Wikidata quantity bound is not a decimal string")
    try:
        bound = Decimal(value)
    except InvalidOperation as exc:
        raise WikidataVehicleError("Wikidata quantity bound is not a decimal") from exc
    if not bound.is_finite():
        raise WikidataVehicleError("Wikidata quantity bound must be finite")
    return value


def _qualifier_from_snak(qualifier_id: str, snak: object) -> ReferenceQualifier | None:
    if not isinstance(snak, dict) or snak.get("snaktype") != "value":
        return None
    data_value = snak.get("datavalue")
    if not isinstance(data_value, dict) or "value" not in data_value:
        return None
    value = data_value["value"]
    data_type = data_value.get("type")
    language = None
    if data_type == "wikibase-entityid" and isinstance(value, dict):
        entity_id = value.get("id")
        if not isinstance(entity_id, str) or not _ENTITY_ID.fullmatch(entity_id):
            return None
        text_value = f"{WIKIDATA_ENTITY_BASE}{entity_id}"
    elif data_type == "monolingualtext" and isinstance(value, dict):
        text_value = value.get("text")
        language = value.get("language")
    elif isinstance(value, (dict, list)):
        text_value = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    elif isinstance(value, (str, int, float, bool)):
        text_value = str(value)
    else:
        return None
    if not isinstance(text_value, str) or not text_value:
        return None
    datatype_iri = XSD_STRING if data_type == "string" else None
    if language is not None and not isinstance(language, str):
        language = None
    return ReferenceQualifier(
        name=qualifier_id,
        value=text_value,
        datatype_iri=datatype_iri,
        language=language,
    )


def _validated_entity_qids(entity_qids: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    if isinstance(entity_qids, (str, bytes)) or not entity_qids:
        raise ValueError("entity_qids must be a non-empty collection of QIDs")
    if any(not isinstance(value, str) or not _QID.fullmatch(value) for value in entity_qids):
        raise ValueError("entity_qids must contain only Wikidata QIDs")
    return tuple(sorted(set(entity_qids), key=lambda value: int(value[1:])))


def _validated_model_qids(model_qids: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Backward-compatible validator for model-only callers."""
    return _validated_entity_qids(model_qids)


def _wikidata_qid(entity: ReferenceEntity) -> str | None:
    for identifier in entity.external_ids:
        if identifier.scheme_id == WIKIDATA_ENTITY_SCHEME and _QID.fullmatch(identifier.identifier):
            return identifier.identifier
    return None
