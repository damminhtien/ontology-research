"""Normalized records for versioned vehicle reference snapshots.

The contracts keep vocabularies, reference entities, and source assertions in
separate typed records. Nested values use Parquet structs and lists rather
than opaque JSON payloads.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from urllib.parse import urlparse

from foundry.provenance import normalize_source_id

ENTITY_KINDS = frozenset(
    {
        "vehicle_model",
        "vehicle_family",
        "design_class",
        "manufacturer",
        "equipment_model",
        "physical_asset",
        "system",
    }
)


def _required_text(field: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _optional_iri(field: str, value: str | None) -> str | None:
    if value is None:
        return None
    value = _required_text(field, value)
    if not urlparse(value).scheme:
        raise ValueError(f"{field} must be an absolute IRI")
    return value


def _required_iri(field: str, value: str) -> str:
    iri = _optional_iri(field, value)
    if iri is None:
        raise ValueError(f"{field} must be an absolute IRI")
    return iri


def _validate_time(field: str, value: str | None) -> str | None:
    if value is None:
        return None
    normalized = _required_text(field, value)
    try:
        date.fromisoformat(normalized)
    except ValueError:
        try:
            datetime.fromisoformat(normalized.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{field} must be an ISO 8601 date or timestamp") from exc
        _time_order_key(normalized)
    return normalized


def _time_order_key(value: str) -> datetime:
    """Normalize date or timezone-aware timestamp bounds for comparison."""
    try:
        day = date.fromisoformat(value)
    except ValueError:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            raise ValueError("valid-time timestamps must include a timezone") from None
        return timestamp.astimezone(UTC)
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _retrieval_timestamp(value: str) -> str:
    """Require retrieval metadata to be an ISO timestamp with a timezone."""
    normalized = _required_text("retrieved_at", value)
    try:
        timestamp = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("retrieved_at must be an ISO 8601 timestamp") from exc
    if timestamp.tzinfo is None:
        raise ValueError("retrieved_at must include a timezone")
    return normalized


def _tupled(values: Iterable[object]) -> tuple[object, ...]:
    return tuple(values)


@dataclass(frozen=True)
class ReferenceLabel:
    """A language-tagged source label."""

    language: str
    value: str

    def __post_init__(self) -> None:
        """Validate a non-empty language-tagged label."""
        object.__setattr__(self, "language", _required_text("language", self.language))
        _required_text("label value", self.value)


@dataclass(frozen=True)
class ReferenceIdentifier:
    """An identifier scoped to one external scheme or registry."""

    scheme_id: str
    identifier: str

    def __post_init__(self) -> None:
        """Validate the scheme and source-local identifier."""
        object.__setattr__(self, "scheme_id", _required_text("scheme_id", self.scheme_id))
        object.__setattr__(self, "identifier", _required_text("identifier", self.identifier))


@dataclass(frozen=True)
class ReferenceRelation:
    """A source-reported relation from one reference entity to another."""

    predicate_iri: str
    target_id: str

    def __post_init__(self) -> None:
        """Require an absolute predicate IRI and a target identifier."""
        predicate = _required_iri("predicate_iri", self.predicate_iri)
        object.__setattr__(self, "predicate_iri", predicate)
        object.__setattr__(self, "target_id", _required_text("target_id", self.target_id))


@dataclass(frozen=True)
class ReferenceQualifier:
    """A typed qualifier attached to one source assertion."""

    name: str
    value: str
    datatype_iri: str | None = None
    language: str | None = None

    def __post_init__(self) -> None:
        """Validate qualifier value typing and language exclusivity."""
        object.__setattr__(self, "name", _required_text("qualifier name", self.name))
        _required_text("qualifier value", self.value)
        datatype = _optional_iri("datatype_iri", self.datatype_iri)
        object.__setattr__(self, "datatype_iri", datatype)
        if self.language is not None:
            object.__setattr__(self, "language", _required_text("language", self.language))
        if datatype is not None and self.language is not None:
            raise ValueError("qualifier datatype_iri and language are mutually exclusive")


@dataclass(frozen=True)
class _SourceRecord:
    """Shared source version and licensing fields for normalized records."""

    source_record_key: str
    source_id: str
    source_version: str
    license_id: str
    license_url: str | None
    retrieved_at: str

    def _validate_source(self) -> None:
        object.__setattr__(
            self, "source_record_key", _required_text("source_record_key", self.source_record_key)
        )
        object.__setattr__(self, "source_id", normalize_source_id(self.source_id))
        object.__setattr__(
            self, "source_version", _required_text("source_version", self.source_version)
        )
        object.__setattr__(self, "license_id", _required_text("license_id", self.license_id))
        object.__setattr__(self, "license_url", _optional_iri("license_url", self.license_url))
        object.__setattr__(self, "retrieved_at", _retrieval_timestamp(self.retrieved_at))


@dataclass(frozen=True)
class ReferenceConcept(_SourceRecord):
    """One code or term in a source-scoped controlled vocabulary."""

    concept_id: str
    scheme_id: str
    code: str
    labels: tuple[ReferenceLabel, ...] = ()
    broader_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Validate vocabulary identifiers and normalize nested collections."""
        self._validate_source()
        for field in ("concept_id", "scheme_id", "code"):
            object.__setattr__(self, field, _required_text(field, getattr(self, field)))
        labels = _tupled(self.labels)
        broader_ids = tuple(_required_text("broader_id", value) for value in self.broader_ids)
        if any(not isinstance(label, ReferenceLabel) for label in labels):
            raise ValueError("labels must contain ReferenceLabel records")
        object.__setattr__(self, "labels", labels)
        object.__setattr__(self, "broader_ids", broader_ids)


@dataclass(frozen=True)
class ReferenceEntity(_SourceRecord):
    """A typed source reference entity used before canonical identity binding."""

    entity_kind: str
    external_ids: tuple[ReferenceIdentifier, ...] = ()
    names: tuple[ReferenceLabel, ...] = ()
    relations: tuple[ReferenceRelation, ...] = ()

    def __post_init__(self) -> None:
        """Validate entity kind and typed identifiers, names, and relations."""
        self._validate_source()
        kind = _required_text("entity_kind", self.entity_kind)
        if kind not in ENTITY_KINDS:
            raise ValueError(f"unsupported entity_kind {kind!r}")
        object.__setattr__(self, "entity_kind", kind)
        for field, expected in (
            ("external_ids", ReferenceIdentifier),
            ("names", ReferenceLabel),
            ("relations", ReferenceRelation),
        ):
            values = _tupled(getattr(self, field))
            if any(not isinstance(value, expected) for value in values):
                raise ValueError(f"{field} must contain {expected.__name__} records")
            object.__setattr__(self, field, values)


@dataclass(frozen=True)
class ReferenceAssertion(_SourceRecord):
    """One source assertion with an entity or typed literal object."""

    subject: str
    predicate: str
    object_kind: str
    object_id: str | None = None
    literal_value: str | None = None
    datatype_iri: str | None = None
    language: str | None = None
    unit_iri: str | None = None
    valid_from: str | None = None
    valid_until: str | None = None
    evidence_locator: str | None = None
    evidence_text: str | None = None
    qualifiers: tuple[ReferenceQualifier, ...] = ()

    def __post_init__(self) -> None:
        """Validate source assertion structure, object form, and valid time."""
        self._validate_source()
        object.__setattr__(self, "subject", _required_text("subject", self.subject))
        predicate = _required_iri("predicate", self.predicate)
        object.__setattr__(self, "predicate", predicate)
        if self.object_kind == "entity":
            object.__setattr__(self, "object_id", _required_text("object_id", self.object_id or ""))
            if (
                self.literal_value is not None
                or self.datatype_iri is not None
                or self.language is not None
            ):
                raise ValueError("entity objects cannot carry literal fields")
        elif self.object_kind == "literal":
            if self.object_id is not None:
                raise ValueError("literal objects cannot carry object_id")
            _required_text("literal_value", self.literal_value or "")
            datatype = _optional_iri("datatype_iri", self.datatype_iri)
            if datatype is not None and self.language is not None:
                raise ValueError("datatype_iri and language are mutually exclusive")
            if self.language is not None:
                object.__setattr__(self, "language", _required_text("language", self.language))
            if datatype is None and self.language is None:
                raise ValueError("literal objects require datatype_iri or language")
            object.__setattr__(self, "datatype_iri", datatype)
        else:
            raise ValueError("object_kind must be 'entity' or 'literal'")
        object.__setattr__(self, "unit_iri", _optional_iri("unit_iri", self.unit_iri))
        valid_from = _validate_time("valid_from", self.valid_from)
        valid_until = _validate_time("valid_until", self.valid_until)
        if valid_from is not None and valid_until is not None:
            start = _time_order_key(valid_from)
            end = _time_order_key(valid_until)
            if start > end:
                raise ValueError("valid_from must be less than or equal to valid_until")
        object.__setattr__(self, "valid_from", valid_from)
        object.__setattr__(self, "valid_until", valid_until)
        if self.evidence_locator is not None:
            object.__setattr__(
                self, "evidence_locator", _required_text("evidence_locator", self.evidence_locator)
            )
        if self.evidence_text is not None and not isinstance(self.evidence_text, str):
            raise ValueError("evidence_text must be a string")
        qualifiers = _tupled(self.qualifiers)
        if any(not isinstance(item, ReferenceQualifier) for item in qualifiers):
            raise ValueError("qualifiers must contain ReferenceQualifier records")
        object.__setattr__(self, "qualifiers", qualifiers)


def arrow_schemas(schema_version: int) -> dict[str, object]:
    """Return the normalized v2 Parquet schemas (pyarrow imported lazily)."""
    import pyarrow as pa

    metadata = {b"reference_lane_version": str(schema_version).encode("ascii")}
    labels = pa.list_(pa.struct([("language", pa.string()), ("value", pa.string())]))
    schemas = {
        "concepts": pa.schema(
            [
                ("concept_id", pa.string()),
                ("scheme_id", pa.string()),
                ("code", pa.string()),
                ("labels", labels),
                ("broader_ids", pa.list_(pa.string())),
                ("source_record_key", pa.string()),
                ("source_id", pa.string()),
                ("source_version", pa.string()),
                ("license_id", pa.string()),
                ("license_url", pa.string()),
                ("retrieved_at", pa.string()),
            ],
            metadata=metadata | {b"record_type": b"concept"},
        ),
        "entities": pa.schema(
            [
                ("entity_kind", pa.string()),
                (
                    "external_ids",
                    pa.list_(pa.struct([("scheme_id", pa.string()), ("identifier", pa.string())])),
                ),
                ("names", labels),
                (
                    "relations",
                    pa.list_(
                        pa.struct([("predicate_iri", pa.string()), ("target_id", pa.string())])
                    ),
                ),
                ("source_record_key", pa.string()),
                ("source_id", pa.string()),
                ("source_version", pa.string()),
                ("license_id", pa.string()),
                ("license_url", pa.string()),
                ("retrieved_at", pa.string()),
            ],
            metadata=metadata | {b"record_type": b"entity"},
        ),
        "assertions": pa.schema(
            [
                ("subject", pa.string()),
                ("predicate", pa.string()),
                ("object_kind", pa.string()),
                ("object_id", pa.string()),
                ("literal_value", pa.string()),
                ("datatype_iri", pa.string()),
                ("language", pa.string()),
                ("unit_iri", pa.string()),
                ("valid_from", pa.string()),
                ("valid_until", pa.string()),
                ("evidence_locator", pa.string()),
                ("evidence_text", pa.string()),
                (
                    "qualifiers",
                    pa.list_(
                        pa.struct(
                            [
                                ("name", pa.string()),
                                ("value", pa.string()),
                                ("datatype_iri", pa.string()),
                                ("language", pa.string()),
                            ]
                        )
                    ),
                ),
                ("source_record_key", pa.string()),
                ("source_id", pa.string()),
                ("source_version", pa.string()),
                ("license_id", pa.string()),
                ("license_url", pa.string()),
                ("retrieved_at", pa.string()),
            ],
            metadata=metadata | {b"record_type": b"assertion"},
        ),
    }
    return schemas


def snapshot_fingerprint(groups: dict[str, list[object]]) -> str:
    """Hash canonical normalized records independent of input ordering."""
    payload = {
        name: sorted(
            (asdict(record) for record in records), key=lambda item: item["source_record_key"]
        )
        for name, records in sorted(groups.items())
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
