"""Offline mappers for the first global platform and equipment sources.

The functions in this module only parse bytes supplied by a caller. Network
fetching, raw archival, and snapshot publication stay in the CLI so mapping
can be replayed deterministically from an immutable payload.
"""

from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError

from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
    ReferenceRelation,
)
from foundry.reference_resolution import reference_entity_iri

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
XSD_BOOLEAN = "http://www.w3.org/2001/XMLSchema#boolean"
XSD_DECIMAL = "http://www.w3.org/2001/XMLSchema#decimal"
XSD_GYEAR = "http://www.w3.org/2001/XMLSchema#gYear"

EQUIPMENT_NS = "https://damminhtien.github.io/ontology-research/ontology/middle/equipment#"
EQUIPMENT_HAS_CLASSIFICATION = f"{EQUIPMENT_NS}hasClassification"
EQUIPMENT_HAS_SPECIFICATION = f"{EQUIPMENT_NS}hasSpecification"
EQUIPMENT_SPECIFICATION = f"{EQUIPMENT_NS}Specification"
EQUIPMENT_SPECIFICATION_KIND = f"{EQUIPMENT_NS}specificationKind"
EQUIPMENT_SPECIFICATION_VALUE = f"{EQUIPMENT_NS}specificationValue"
EQUIPMENT_SPECIFICATION_UNIT = f"{EQUIPMENT_NS}specificationUnit"
EQUIPMENT_MANUFACTURED_BY = f"{EQUIPMENT_NS}manufacturedBy"
EQUIPMENT_HAS_CAMERA = f"{EQUIPMENT_NS}hasCamera"
EQUIPMENT_IS_TOY = f"{EQUIPMENT_NS}isToy"
EQUIPMENT_MODEL_YEAR = f"{EQUIPMENT_NS}modelYear"
DCTERMS_RIGHTS = "http://purl.org/dc/terms/rights"

OPENDRONELIST_SOURCE_ID = normalize_source_id("opendronelist")
OPENDRONELIST_SOURCE_URL = "https://github.com/dronetag/opendronelist"
OPENDRONELIST_RAW_URL = (
    "https://raw.githubusercontent.com/dronetag/opendronelist/"
    "047e9965f978525b68f798d6d6be47586cec68be/list.csv"
)
OPENDRONELIST_SOURCE_VERSION = "git-047e9965f978525b68f798d6d6be47586cec68be"
OPENDRONELIST_LICENSE_ID = "MIT"
OPENDRONELIST_LICENSE_URL = "https://opensource.org/license/mit/"
OPENDRONELIST_MODEL_SCHEME = "urn:source:opendronelist:model"
OPENDRONELIST_CLASS_SCHEME = "urn:source:opendronelist:class"

NHTSA_VPIC_SOURCE_ID = normalize_source_id("nhtsa-vpic")
NHTSA_VPIC_SOURCE_URL = "https://vpic.nhtsa.dot.gov/api/"
NHTSA_VPIC_LICENSE_ID = "NOASSERTION"
NHTSA_MAKE_SCHEME = "urn:source:nhtsa-vpic:make"
NHTSA_MODEL_SCHEME = "urn:source:nhtsa-vpic:model"

SMITHSONIAN_SOURCE_ID = normalize_source_id("smithsonian-open-access")
SMITHSONIAN_SOURCE_URL = "https://api.si.edu/openaccess/"
SMITHSONIAN_LICENSE_ID = "CC0-1.0-eligible"
SMITHSONIAN_LICENSE_URL = "https://creativecommons.org/publicdomain/zero/1.0/"
SMITHSONIAN_RECORD_SCHEME = "urn:source:smithsonian:record"

EUROPEANA_SOURCE_ID = normalize_source_id("europeana")
EUROPEANA_SOURCE_URL = "https://api.europeana.eu/record/v2/"
EUROPEANA_SEARCH_URL = f"{EUROPEANA_SOURCE_URL}search.json"
EUROPEANA_LICENSE_ID = "CC0-1.0"
EUROPEANA_LICENSE_URL = "https://creativecommons.org/publicdomain/zero/1.0/"
EUROPEANA_RECORD_SCHEME = "urn:source:europeana:record"

GRAM_UNIT = "urn:unit:gram"
MINUTE_UNIT = "urn:unit:minute"

MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_RECORDS = 100_000
_QID_OR_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}$")

NormalizedRecord = ReferenceConcept | ReferenceEntity | ReferenceAssertion


class GlobalEquipmentSourceError(ValueError):
    """Raised when a global equipment source payload violates its contract."""


def _retrieval_time(value: str | None) -> str:
    """Return a timezone-aware ISO timestamp for source metadata."""
    normalized = value or datetime.now(UTC).isoformat()
    try:
        timestamp = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError as exc:
        raise GlobalEquipmentSourceError("retrieved_at must be an ISO 8601 timestamp") from exc
    if timestamp.tzinfo is None:
        raise GlobalEquipmentSourceError("retrieved_at must include a timezone")
    return normalized


def _bounded_input(content: bytes, *, label: str) -> bytes:
    """Validate a non-empty source payload before parsing it."""
    if not isinstance(content, bytes) or not content:
        raise GlobalEquipmentSourceError(f"{label} payload must be non-empty bytes")
    if len(content) > MAX_SOURCE_BYTES:
        raise GlobalEquipmentSourceError(
            f"{label} payload exceeds the {MAX_SOURCE_BYTES}-byte limit"
        )
    return content


def _max_records(value: int) -> int:
    """Validate a bounded parser row limit."""
    if isinstance(value, bool) or not 1 <= value <= MAX_RECORDS:
        raise GlobalEquipmentSourceError(f"max_records must be between 1 and {MAX_RECORDS}")
    return value


def _text(value: object, *, field: str, required: bool = True) -> str:
    """Normalize a source text field while rejecting unexpected values."""
    if value is None:
        if required:
            raise GlobalEquipmentSourceError(f"{field} must be a non-empty string")
        return ""
    if not isinstance(value, str):
        raise GlobalEquipmentSourceError(f"{field} must be a string")
    normalized = " ".join(value.split())
    if required and not normalized:
        raise GlobalEquipmentSourceError(f"{field} must be a non-empty string")
    return normalized


def _key(value: str) -> str:
    """Build a stable comparison key without changing the source label."""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "-".join("".join(char if char.isalnum() else " " for char in normalized).split())


def _source_kwargs(
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None,
    retrieved_at: str,
) -> dict[str, str | None]:
    """Return common immutable source metadata for normalized records."""
    return {
        "source_id": source_id,
        "source_version": _text(source_version, field="source_version"),
        "license_id": _text(license_id, field="license_id"),
        "license_url": license_url,
        "retrieved_at": retrieved_at,
    }


def _entity(
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None,
    retrieved_at: str,
    entity_kind: str,
    scheme_id: str,
    identifier: str,
    names: tuple[ReferenceLabel, ...],
    record_id: str,
    relations: tuple[ReferenceRelation, ...] = (),
) -> ReferenceEntity:
    """Construct one source-qualified reference entity."""
    if not _QID_OR_CODE.fullmatch(identifier):
        raise GlobalEquipmentSourceError(f"invalid source identifier {identifier!r}")
    return ReferenceEntity(
        **_source_kwargs(
            source_id=source_id,
            source_version=source_version,
            license_id=license_id,
            license_url=license_url,
            retrieved_at=retrieved_at,
        ),
        entity_kind=entity_kind,
        external_ids=(ReferenceIdentifier(scheme_id, identifier),),
        names=tuple(dict.fromkeys(names)),
        relations=tuple(dict.fromkeys(relations)),
        source_record_key=stable_source_record_key(source_id, record_id),
    )


def _concept(
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None,
    retrieved_at: str,
    scheme_id: str,
    code: str,
    label: str,
    record_id: str,
) -> ReferenceConcept:
    """Construct one source-qualified classification concept."""
    if not _QID_OR_CODE.fullmatch(code):
        raise GlobalEquipmentSourceError(f"invalid classification code {code!r}")
    return ReferenceConcept(
        **_source_kwargs(
            source_id=source_id,
            source_version=source_version,
            license_id=license_id,
            license_url=license_url,
            retrieved_at=retrieved_at,
        ),
        concept_id=f"{scheme_id}/{urllib.parse.quote(code, safe='')}",
        scheme_id=scheme_id,
        code=code,
        labels=(ReferenceLabel("en", label),),
        source_record_key=stable_source_record_key(source_id, record_id),
    )


def _assertion(
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None,
    retrieved_at: str,
    subject: str,
    predicate: str,
    record_id: str,
    evidence_locator: str,
    object_kind: str,
    object_id: str | None = None,
    literal_value: str | None = None,
    datatype_iri: str | None = None,
    unit_iri: str | None = None,
) -> ReferenceAssertion:
    """Construct one provenance-bearing normalized assertion."""
    return ReferenceAssertion(
        **_source_kwargs(
            source_id=source_id,
            source_version=source_version,
            license_id=license_id,
            license_url=license_url,
            retrieved_at=retrieved_at,
        ),
        subject=subject,
        predicate=predicate,
        object_kind=object_kind,
        object_id=object_id,
        literal_value=literal_value,
        datatype_iri=datatype_iri,
        unit_iri=unit_iri,
        evidence_locator=evidence_locator,
        source_record_key=stable_source_record_key(source_id, record_id),
    )


def _decimal(value: object, *, field: str) -> str | None:
    """Normalize an optional finite decimal source value."""
    text = _text(value, field=field, required=False)
    if not text:
        return None
    try:
        parsed = Decimal(text)
    except InvalidOperation as exc:
        raise GlobalEquipmentSourceError(f"{field} must be numeric, got {text!r}") from exc
    if not parsed.is_finite() or parsed < 0:
        raise GlobalEquipmentSourceError(f"{field} must be a finite non-negative number")
    return format(parsed, "f")


def _boolean(value: object, *, field: str) -> str | None:
    """Normalize the small boolean vocabulary used by CSV/API sources."""
    text = _text(value, field=field, required=False).casefold()
    if not text:
        return None
    if text in {"1", "true", "yes", "y"}:
        return "true"
    if text in {"0", "false", "no", "n"}:
        return "false"
    raise GlobalEquipmentSourceError(f"{field} must be a boolean, got {text!r}")


def _specification_records(
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None,
    retrieved_at: str,
    subject: str,
    source_record_id: str,
    evidence_locator: str,
    kind: str,
    value: str,
    unit_iri: str,
) -> tuple[ReferenceAssertion, ...]:
    """Represent a numeric value as a typed specification and linked assertion."""
    specification_id = (
        "urn:equipment:specification:"
        + stable_source_record_key(source_id, f"{source_record_id}:{kind}").rsplit(":", 1)[-1]
    )
    shared = {
        "source_id": source_id,
        "source_version": source_version,
        "license_id": license_id,
        "license_url": license_url,
        "retrieved_at": retrieved_at,
    }
    return (
        _assertion(
            **shared,
            subject=subject,
            predicate=EQUIPMENT_HAS_SPECIFICATION,
            record_id=f"{source_record_id}:link:{kind}",
            object_kind="entity",
            object_id=specification_id,
            evidence_locator=evidence_locator,
        ),
        _assertion(
            **shared,
            subject=specification_id,
            predicate=RDF_TYPE,
            record_id=f"{source_record_id}:type:{kind}",
            object_kind="entity",
            object_id=EQUIPMENT_SPECIFICATION,
            evidence_locator=evidence_locator,
        ),
        _assertion(
            **shared,
            subject=specification_id,
            predicate=EQUIPMENT_SPECIFICATION_KIND,
            record_id=f"{source_record_id}:kind:{kind}",
            object_kind="literal",
            literal_value=kind,
            datatype_iri="http://www.w3.org/2001/XMLSchema#string",
            evidence_locator=evidence_locator,
        ),
        _assertion(
            **shared,
            subject=specification_id,
            predicate=EQUIPMENT_SPECIFICATION_VALUE,
            record_id=f"{source_record_id}:value:{kind}",
            object_kind="literal",
            literal_value=value,
            datatype_iri=XSD_DECIMAL,
            evidence_locator=evidence_locator,
        ),
        _assertion(
            **shared,
            subject=specification_id,
            predicate=EQUIPMENT_SPECIFICATION_UNIT,
            record_id=f"{source_record_id}:unit:{kind}",
            object_kind="entity",
            object_id=unit_iri,
            evidence_locator=evidence_locator,
        ),
    )


def parse_opendronelist_csv(
    content: bytes,
    *,
    source_version: str,
    retrieved_at: str | None = None,
    max_records: int = 10_000,
    source_uri: str = OPENDRONELIST_SOURCE_URL,
) -> tuple[NormalizedRecord, ...]:
    """Parse OpenDroneList's CSV into typed entities, classifications, and assertions."""
    payload = _bounded_input(content, label="OpenDroneList")
    limit = _max_records(max_records)
    retrieved = _retrieval_time(retrieved_at)
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise GlobalEquipmentSourceError("OpenDroneList CSV is not valid UTF-8") from exc
    reader = csv.DictReader(io.StringIO(text, newline=""))
    fields = set(reader.fieldnames or ())
    required = {"manufacturer", "name"}
    if not required <= fields:
        raise GlobalEquipmentSourceError(
            f"OpenDroneList CSV is missing required fields: {', '.join(sorted(required - fields))}"
        )

    manufacturers: dict[str, ReferenceEntity] = {}
    models: dict[str, ReferenceEntity] = {}
    concepts: dict[str, ReferenceConcept] = {}
    assertions: list[ReferenceAssertion] = []
    seen_rows: dict[str, tuple[str, ...]] = {}
    row_count = 0
    for row_number, row in enumerate(reader, start=2):
        if not isinstance(row, dict):
            raise GlobalEquipmentSourceError(f"OpenDroneList row {row_number} is malformed")
        manufacturer = _text(row.get("manufacturer"), field=f"row {row_number} manufacturer")
        name = _text(row.get("name"), field=f"row {row_number} name")
        model_key = f"{_key(manufacturer)}/{_key(name)}"
        source_row = tuple(
            _text(row.get(field), field=field, required=False) for field in sorted(fields)
        )
        previous = seen_rows.get(model_key)
        if previous is not None and previous != source_row:
            raise GlobalEquipmentSourceError(f"OpenDroneList has conflicting duplicate {model_key}")
        if previous is not None:
            continue
        if row_count >= limit:
            break
        seen_rows[model_key] = source_row
        row_count += 1
        manufacturer_key = _key(manufacturer)
        manufacturer_record_id = f"manufacturer:{manufacturer_key}"
        maker = manufacturers.get(manufacturer_key)
        if maker is None:
            maker = _entity(
                source_id=OPENDRONELIST_SOURCE_ID,
                source_version=source_version,
                license_id=OPENDRONELIST_LICENSE_ID,
                license_url=OPENDRONELIST_LICENSE_URL,
                retrieved_at=retrieved,
                entity_kind="manufacturer",
                scheme_id="urn:source:opendronelist:manufacturer",
                identifier=manufacturer_key,
                names=(ReferenceLabel("en", manufacturer),),
                record_id=manufacturer_record_id,
            )
            manufacturers[manufacturer_key] = maker
        model = _entity(
            source_id=OPENDRONELIST_SOURCE_ID,
            source_version=source_version,
            license_id=OPENDRONELIST_LICENSE_ID,
            license_url=OPENDRONELIST_LICENSE_URL,
            retrieved_at=retrieved,
            entity_kind="equipment_model",
            scheme_id=OPENDRONELIST_MODEL_SCHEME,
            identifier=model_key,
            names=(ReferenceLabel("en", name),),
            relations=(ReferenceRelation(EQUIPMENT_MANUFACTURED_BY, reference_entity_iri(maker)),),
            record_id=f"model:{model_key}",
        )
        models[model_key] = model
        subject = reference_entity_iri(model)
        evidence = f"{source_uri}#row-{row_number}"
        class_name = _text(row.get("class"), field=f"row {row_number} class", required=False)
        if class_name and class_name.casefold() != "none":
            concept = _concept(
                source_id=OPENDRONELIST_SOURCE_ID,
                source_version=source_version,
                license_id=OPENDRONELIST_LICENSE_ID,
                license_url=OPENDRONELIST_LICENSE_URL,
                retrieved_at=retrieved,
                scheme_id=OPENDRONELIST_CLASS_SCHEME,
                code=class_name,
                label=class_name,
                record_id=f"class:{class_name}",
            )
            concepts[concept.concept_id] = concept
            assertions.append(
                _assertion(
                    source_id=OPENDRONELIST_SOURCE_ID,
                    source_version=source_version,
                    license_id=OPENDRONELIST_LICENSE_ID,
                    license_url=OPENDRONELIST_LICENSE_URL,
                    retrieved_at=retrieved,
                    subject=subject,
                    predicate=EQUIPMENT_HAS_CLASSIFICATION,
                    record_id=f"model:{model_key}:class",
                    evidence_locator=evidence,
                    object_kind="entity",
                    object_id=concept.concept_id,
                )
            )
        for field, kind, unit in (
            ("weight", "weight", GRAM_UNIT),
            ("max_takeoff", "max_takeoff_weight", GRAM_UNIT),
            ("endurance", "endurance", MINUTE_UNIT),
        ):
            value = _decimal(row.get(field), field=f"row {row_number} {field}")
            if value is not None:
                assertions.extend(
                    _specification_records(
                        source_id=OPENDRONELIST_SOURCE_ID,
                        source_version=source_version,
                        license_id=OPENDRONELIST_LICENSE_ID,
                        license_url=OPENDRONELIST_LICENSE_URL,
                        retrieved_at=retrieved,
                        subject=subject,
                        source_record_id=f"model:{model_key}",
                        evidence_locator=evidence,
                        kind=kind,
                        value=value,
                        unit_iri=unit,
                    )
                )
        for field, predicate in (
            ("has_camera", EQUIPMENT_HAS_CAMERA),
            ("is_toy", EQUIPMENT_IS_TOY),
        ):
            value = _boolean(row.get(field), field=f"row {row_number} {field}")
            if value is not None:
                assertions.append(
                    _assertion(
                        source_id=OPENDRONELIST_SOURCE_ID,
                        source_version=source_version,
                        license_id=OPENDRONELIST_LICENSE_ID,
                        license_url=OPENDRONELIST_LICENSE_URL,
                        retrieved_at=retrieved,
                        subject=subject,
                        predicate=predicate,
                        record_id=f"model:{model_key}:{field}",
                        evidence_locator=evidence,
                        object_kind="literal",
                        literal_value=value,
                        datatype_iri=XSD_BOOLEAN,
                    )
                )

    if not models:
        raise GlobalEquipmentSourceError("OpenDroneList contains no usable model rows")
    return tuple(
        sorted(
            (*manufacturers.values(), *models.values(), *concepts.values(), *assertions),
            key=lambda record: record.source_record_key,
        )
    )


def _json_payload(content: bytes, *, label: str) -> Mapping[str, object]:
    """Decode one JSON object at a source boundary."""
    try:
        payload = json.loads(_bounded_input(content, label=label).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GlobalEquipmentSourceError(f"{label} payload is not valid JSON") from exc
    if not isinstance(payload, Mapping):
        raise GlobalEquipmentSourceError(f"{label} payload must be a JSON object")
    return payload


def _row_text(row: Mapping[str, object], *names: str) -> str:
    """Read the first non-empty text value from case-preserving API keys."""
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip():
            return _text(str(value), field=name)
    return ""


def parse_nhtsa_vpic_json(
    content: bytes,
    *,
    source_version: str,
    endpoint_kind: str,
    retrieved_at: str | None = None,
    max_records: int = 10_000,
    source_uri: str = NHTSA_VPIC_SOURCE_URL,
) -> tuple[NormalizedRecord, ...]:
    """Parse bounded vPIC makes or models returned by the official JSON API."""
    if endpoint_kind not in {"makes", "models"}:
        raise GlobalEquipmentSourceError("endpoint_kind must be 'makes' or 'models'")
    payload = _json_payload(content, label="NHTSA vPIC")
    results = payload.get("Results")
    if not isinstance(results, list):
        raise GlobalEquipmentSourceError("NHTSA vPIC response must contain a Results list")
    retrieved = _retrieval_time(retrieved_at)
    limit = _max_records(max_records)
    makers: dict[str, ReferenceEntity] = {}
    models: dict[str, ReferenceEntity] = {}
    assertions: list[ReferenceAssertion] = []
    for index, raw_row in enumerate(results[:limit], start=1):
        if not isinstance(raw_row, Mapping):
            raise GlobalEquipmentSourceError(f"NHTSA vPIC result {index} is not an object")
        make_id = _row_text(raw_row, "Make_ID", "MakeId", "MakeID")
        make_name = _row_text(raw_row, "Make_Name", "MakeName")
        if not make_id or not make_name:
            raise GlobalEquipmentSourceError(f"NHTSA vPIC result {index} lacks make identity")
        maker = makers.get(make_id)
        if maker is None:
            maker = _entity(
                source_id=NHTSA_VPIC_SOURCE_ID,
                source_version=source_version,
                license_id=NHTSA_VPIC_LICENSE_ID,
                license_url=None,
                retrieved_at=retrieved,
                entity_kind="manufacturer",
                scheme_id=NHTSA_MAKE_SCHEME,
                identifier=make_id,
                names=(ReferenceLabel("en", make_name),),
                record_id=f"make:{make_id}",
            )
            makers[make_id] = maker
        if endpoint_kind == "makes":
            continue
        model_name = _row_text(raw_row, "Model_Name", "ModelName")
        if not model_name:
            raise GlobalEquipmentSourceError(f"NHTSA vPIC result {index} lacks model name")
        model_id = _row_text(raw_row, "Model_ID", "ModelId", "ModelID") or _key(model_name)
        identifier = f"{make_id}:{model_id}"
        if identifier in models:
            continue
        model = _entity(
            source_id=NHTSA_VPIC_SOURCE_ID,
            source_version=source_version,
            license_id=NHTSA_VPIC_LICENSE_ID,
            license_url=None,
            retrieved_at=retrieved,
            entity_kind="vehicle_model",
            scheme_id=NHTSA_MODEL_SCHEME,
            identifier=identifier,
            names=(ReferenceLabel("en", model_name),),
            relations=(ReferenceRelation(EQUIPMENT_MANUFACTURED_BY, reference_entity_iri(maker)),),
            record_id=f"model:{identifier}",
        )
        models[identifier] = model
        model_year = _row_text(raw_row, "ModelYear", "Model_Year")
        if model_year:
            if not re.fullmatch(r"\d{4}", model_year):
                raise GlobalEquipmentSourceError(f"NHTSA model year is invalid: {model_year!r}")
            assertions.append(
                _assertion(
                    source_id=NHTSA_VPIC_SOURCE_ID,
                    source_version=source_version,
                    license_id=NHTSA_VPIC_LICENSE_ID,
                    license_url=None,
                    retrieved_at=retrieved,
                    subject=reference_entity_iri(model),
                    predicate=EQUIPMENT_MODEL_YEAR,
                    record_id=f"model:{identifier}:year",
                    evidence_locator=f"{source_uri}#result-{index}",
                    object_kind="literal",
                    literal_value=model_year,
                    datatype_iri=XSD_GYEAR,
                )
            )
    if endpoint_kind == "models" and not models:
        raise GlobalEquipmentSourceError("NHTSA vPIC response contains no usable model rows")
    if endpoint_kind == "makes" and not makers:
        raise GlobalEquipmentSourceError("NHTSA vPIC response contains no usable make rows")
    return tuple(
        sorted(
            (*makers.values(), *models.values(), *assertions),
            key=lambda record: record.source_record_key,
        )
    )


def _smithsonian_rows(payload: Mapping[str, object]) -> list[Mapping[str, object]]:
    """Extract EDAN search rows from the documented response envelope."""
    response = payload.get("response")
    if isinstance(response, Mapping) and isinstance(response.get("rows"), list):
        rows = response["rows"]
    elif isinstance(payload.get("rows"), list):
        rows = payload["rows"]
    else:
        raise GlobalEquipmentSourceError("Smithsonian response must contain response.rows")
    return [row for row in rows if isinstance(row, Mapping)]


def _contains_open_access(value: object) -> bool:
    """Return whether a rights fragment explicitly indicates CC0/public domain."""
    if value is None:
        return False
    if isinstance(value, Mapping):
        return any(_contains_open_access(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_open_access(item) for item in value)
    text = str(value).casefold()
    return "cc0" in text or "public domain" in text


def _smithsonian_content(row: Mapping[str, object]) -> Mapping[str, object]:
    """Normalize the optional nested EDAN content object."""
    content = row.get("content")
    if isinstance(content, Mapping):
        return content
    if isinstance(content, str) and content.strip():
        try:
            decoded = json.loads(content)
        except json.JSONDecodeError:
            return {}
        return decoded if isinstance(decoded, Mapping) else {}
    return {}


def parse_smithsonian_search_json(
    content: bytes,
    *,
    source_version: str,
    retrieved_at: str | None = None,
    max_records: int = 100,
    require_open_access: bool = True,
) -> tuple[NormalizedRecord, ...]:
    """Parse Smithsonian EDAN search rows, retaining only eligible rights records."""
    payload = _json_payload(content, label="Smithsonian Open Access")
    retrieved = _retrieval_time(retrieved_at)
    limit = _max_records(max_records)
    records: list[ReferenceEntity] = []
    for index, row in enumerate(_smithsonian_rows(payload), start=1):
        nested = _smithsonian_content(row)
        rights = (
            row.get("rights"),
            row.get("license"),
            nested.get("rights"),
            nested.get("usage_rights"),
            nested.get("online_media"),
        )
        if require_open_access and not any(_contains_open_access(value) for value in rights):
            continue
        identifier = _row_text(row, "id", "record_id", "recordLink")
        title = _row_text(row, "title") or _row_text(nested, "title", "descriptive_non_restricted")
        if not identifier or not title:
            raise GlobalEquipmentSourceError(f"Smithsonian row {index} lacks id or title")
        if identifier in {item.external_ids[0].identifier for item in records}:
            continue
        records.append(
            _entity(
                source_id=SMITHSONIAN_SOURCE_ID,
                source_version=source_version,
                license_id=SMITHSONIAN_LICENSE_ID,
                license_url=SMITHSONIAN_LICENSE_URL,
                retrieved_at=retrieved,
                entity_kind="physical_asset",
                scheme_id=SMITHSONIAN_RECORD_SCHEME,
                identifier=identifier,
                names=(ReferenceLabel("en", title),),
                record_id=f"record:{identifier}",
            )
        )
        if len(records) >= limit:
            break
    if not records:
        raise GlobalEquipmentSourceError(
            "Smithsonian response contains no eligible open-access rows"
        )
    return tuple(sorted(records, key=lambda record: record.source_record_key))


def _europeana_items(payload: Mapping[str, object]) -> list[Mapping[str, object]]:
    """Extract search result items from the Europeana response envelope."""
    items = payload.get("items")
    if not isinstance(items, list):
        raise GlobalEquipmentSourceError("Europeana response must contain an items list")
    return [item for item in items if isinstance(item, Mapping)]


def _europeana_text(row: Mapping[str, object], *names: str) -> str:
    """Read a scalar or language-map Europeana field."""
    for name in names:
        value = row.get(name)
        if isinstance(value, Mapping):
            values = value.values()
        elif isinstance(value, (list, tuple)):
            values = value
        else:
            values = (value,)
        for candidate in values:
            if isinstance(candidate, str) and candidate.strip():
                return _text(candidate, field=name)
    return ""


def parse_europeana_search_json(
    content: bytes,
    *,
    source_version: str,
    retrieved_at: str | None = None,
    max_records: int = 100,
    source_uri: str = EUROPEANA_SOURCE_URL,
) -> tuple[NormalizedRecord, ...]:
    """Parse Europeana metadata into physical-asset references.

    Europeana metadata is CC0, while the rights of a referenced digital object
    remain item-specific. This adapter stores metadata only and keeps an
    ``edmRights`` assertion when the search result reports one.
    """
    payload = _json_payload(content, label="Europeana")
    retrieved = _retrieval_time(retrieved_at)
    limit = _max_records(max_records)
    records: list[ReferenceEntity] = []
    assertions: list[ReferenceAssertion] = []
    seen: set[str] = set()
    for index, row in enumerate(_europeana_items(payload), start=1):
        raw_identifier = _europeana_text(row, "id")
        title = _europeana_text(row, "title", "dcTitleLangAware", "dcTitle")
        if not raw_identifier or not title:
            raise GlobalEquipmentSourceError(f"Europeana row {index} lacks id or title")
        identifier = raw_identifier.lstrip("/")
        if not _QID_OR_CODE.fullmatch(identifier):
            raise GlobalEquipmentSourceError(
                f"Europeana row {index} has an invalid source identifier"
            )
        if identifier in seen:
            continue
        seen.add(identifier)
        record_url = _europeana_text(row, "guid", "link", "edmIsShownAt")
        evidence = record_url or (f"{source_uri}#record-{urllib.parse.quote(identifier, safe='')}")
        record = _entity(
            source_id=EUROPEANA_SOURCE_ID,
            source_version=source_version,
            license_id=EUROPEANA_LICENSE_ID,
            license_url=EUROPEANA_LICENSE_URL,
            retrieved_at=retrieved,
            entity_kind="physical_asset",
            scheme_id=EUROPEANA_RECORD_SCHEME,
            identifier=identifier,
            names=(ReferenceLabel("en", title),),
            record_id=f"record:{identifier}",
        )
        records.append(record)
        rights = _europeana_text(row, "edmRights", "rights")
        if rights:
            rights_is_iri = bool(urllib.parse.urlparse(rights).scheme)
            assertions.append(
                _assertion(
                    source_id=EUROPEANA_SOURCE_ID,
                    source_version=source_version,
                    license_id=EUROPEANA_LICENSE_ID,
                    license_url=EUROPEANA_LICENSE_URL,
                    retrieved_at=retrieved,
                    subject=reference_entity_iri(record),
                    predicate=DCTERMS_RIGHTS,
                    record_id=f"record:{identifier}:rights",
                    evidence_locator=evidence,
                    object_kind="entity" if rights_is_iri else "literal",
                    object_id=rights if rights_is_iri else None,
                    literal_value=None if rights_is_iri else rights,
                    datatype_iri=(
                        None if rights_is_iri else "http://www.w3.org/2001/XMLSchema#string"
                    ),
                )
            )
        if len(records) >= limit:
            break
    if not records:
        raise GlobalEquipmentSourceError("Europeana response contains no usable records")
    return tuple(sorted((*records, *assertions), key=lambda record: record.source_record_key))


def build_nhtsa_vpic_url(*, endpoint_kind: str, make_id: str | None = None) -> str:
    """Build a bounded vPIC JSON endpoint URL."""
    if endpoint_kind == "makes":
        return f"{NHTSA_VPIC_SOURCE_URL}vehicles/GetAllMakes?format=json"
    if endpoint_kind == "models" and make_id:
        return (
            f"{NHTSA_VPIC_SOURCE_URL}vehicles/GetModelsForMakeId/"
            f"{urllib.parse.quote(make_id, safe='')}?format=json"
        )
    raise GlobalEquipmentSourceError("models endpoint requires make_id")


def build_smithsonian_search_url(*, query: str, api_key: str, rows: int = 100) -> str:
    """Build a Smithsonian EDAN search URL without logging the API key."""
    query_text = _text(query, field="query")
    _text(api_key, field="api_key")
    if isinstance(rows, bool) or not 1 <= rows <= 100:
        raise GlobalEquipmentSourceError("rows must be between 1 and 100")
    params = urllib.parse.urlencode({"q": query_text, "api_key": api_key, "rows": rows})
    return f"{SMITHSONIAN_SOURCE_URL}api/v1.0/search?{params}"


def build_europeana_search_url(*, query: str, api_key: str, rows: int = 100) -> str:
    """Build a bounded Europeana Search API URL."""
    query_text = _text(query, field="query")
    _text(api_key, field="api_key")
    if isinstance(rows, bool) or not 1 <= rows <= 100:
        raise GlobalEquipmentSourceError("rows must be between 1 and 100")
    params = urllib.parse.urlencode(
        {"query": query_text, "wskey": api_key, "rows": rows, "profile": "standard"}
    )
    return f"{EUROPEANA_SEARCH_URL}?{params}"


def fetch_source_bytes(url: str, *, timeout: float = 60.0) -> bytes:
    """Fetch one bounded source payload for the CLI; callers archive it first."""
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "ontology-research/global-equipment/1.0",
            "Accept": "application/json,text/csv;q=0.9,*/*;q=0.1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read(MAX_SOURCE_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise GlobalEquipmentSourceError(f"source fetch failed for {url}: {exc}") from exc
    if len(payload) > MAX_SOURCE_BYTES:
        raise GlobalEquipmentSourceError(
            f"source response exceeds the {MAX_SOURCE_BYTES}-byte limit"
        )
    return payload
