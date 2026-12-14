"""Bounded adapters for linked-data vocabularies and SPARQL results.

The parsers in this module are deliberately offline.  Callers provide the
exact bytes returned by an RDF, XML Schema, or SPARQL endpoint and the
parsers return the same typed reference records used by the other equipment
adapters.  Network fetching and raw snapshot publication remain CLI concerns.
"""

from __future__ import annotations

import io
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import RDF, SKOS

from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
)

XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
RDF_TYPE = str(RDF.type)
SKOS_CONCEPT = str(SKOS.Concept)
SKOS_IN_SCHEME = str(SKOS.inScheme)
SKOS_NOTATION = str(SKOS.notation)
SKOS_PREF_LABEL = str(SKOS.prefLabel)
SKOS_ALT_LABEL = str(SKOS.altLabel)
SKOS_BROADER = str(SKOS.broader)

EMSA_CISE_SOURCE_ID = normalize_source_id("emsa-cise")
EMSA_CISE_SOURCE_URL = "https://emsa.europa.eu/technical-specifications.html"
EMSA_CISE_SOURCE_VERSION = "cise-data-model-1.5.3"
EMSA_CISE_LICENSE_ID = "NOASSERTION"

ICST_COM_SOURCE_ID = normalize_source_id("icst-com")
ICST_COM_SOURCE_URL = "http://publications.europa.eu/resource/dataset/icst-com"
ICST_COM_SOURCE_VERSION = "eu-vocabularies-2009"
ICST_COM_LICENSE_ID = "NOASSERTION"

DBPEDIA_SOURCE_ID = normalize_source_id("dbpedia")
DBPEDIA_SOURCE_URL = "https://dbpedia.org/sparql"
DBPEDIA_SOURCE_VERSION = "dbpedia-sparql-v1"
DBPEDIA_LICENSE_ID = "CC-BY-SA-3.0"
DBPEDIA_LICENSE_URL = "https://creativecommons.org/licenses/by-sa/3.0/"
DBPEDIA_RESOURCE_SCHEME = "urn:source:dbpedia:resource"

MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_RDF_TRIPLES = 250_000
MAX_VOCABULARY_CONCEPTS = 100_000
MAX_SPARQL_ROWS = 100_000
_ABSOLUTE_HTTP_IRI = re.compile(r"^https?://[^\s]+$")


class LinkedDataSourceError(ValueError):
    """Raised when a linked-data payload violates its bounded contract."""


def _bounded(content: bytes, *, label: str) -> bytes:
    """Validate a non-empty bounded payload."""
    if not isinstance(content, bytes) or not content:
        raise LinkedDataSourceError(f"{label} payload must be non-empty bytes")
    if len(content) > MAX_SOURCE_BYTES:
        raise LinkedDataSourceError(f"{label} payload exceeds the {MAX_SOURCE_BYTES}-byte limit")
    return content


def _retrieval_time(value: str | None) -> str:
    """Return or validate a timezone-aware retrieval timestamp."""
    normalized = value or datetime.now(UTC).isoformat()
    try:
        timestamp = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError as exc:
        raise LinkedDataSourceError("retrieved_at must be an ISO 8601 timestamp") from exc
    if timestamp.tzinfo is None:
        raise LinkedDataSourceError("retrieved_at must include a timezone")
    return normalized


def _limit(value: int, *, maximum: int, field: str) -> int:
    """Validate a positive parser limit."""
    if isinstance(value, bool) or not 1 <= value <= maximum:
        raise LinkedDataSourceError(f"{field} must be between 1 and {maximum}")
    return value


def _required_text(value: object, *, field: str) -> str:
    """Normalize one required source text field."""
    if not isinstance(value, str) or not value.strip():
        raise LinkedDataSourceError(f"{field} must be a non-empty string")
    return " ".join(value.split())


def _http_iri(value: object, *, field: str) -> str:
    """Require an HTTP(S) IRI for source identifiers and evidence."""
    text = _required_text(value, field=field)
    if not _ABSOLUTE_HTTP_IRI.fullmatch(text):
        raise LinkedDataSourceError(f"{field} must be an absolute HTTP(S) IRI")
    return text


def _source_metadata(
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None,
    retrieved_at: str,
) -> dict[str, str | None]:
    """Return shared source metadata for a normalized record."""
    return {
        "source_id": normalize_source_id(source_id),
        "source_version": _required_text(source_version, field="source_version"),
        "license_id": _required_text(license_id, field="license_id"),
        "license_url": license_url,
        "retrieved_at": retrieved_at,
    }


def _language(term: Literal) -> str:
    """Return a usable language tag for a RDF literal."""
    return str(term.language or "und")


def _iri_tail(value: str) -> str:
    """Derive a stable source code from a vocabulary IRI."""
    parsed = urllib.parse.urlsplit(value)
    tail = parsed.fragment or parsed.path.rstrip("/").rsplit("/", 1)[-1]
    return urllib.parse.unquote(tail) or value


def _concept_id(scheme_id: str, code: str, source_iri: str) -> str:
    """Build an absolute concept IRI while preserving source identity."""
    if _ABSOLUTE_HTTP_IRI.fullmatch(source_iri):
        return source_iri
    return f"{scheme_id.rstrip('/')}/{urllib.parse.quote(code, safe='')}"


def parse_skos_rdf(
    content: bytes,
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None = None,
    retrieved_at: str | None = None,
    source_uri: str = "https://example.invalid/source",
    rdf_format: str | None = None,
    fallback_scheme_id: str | None = None,
    max_concepts: int = 10_000,
    max_triples: int = MAX_RDF_TRIPLES,
) -> tuple[ReferenceConcept, ...]:
    """Parse a bounded SKOS/RDF vocabulary into source-scoped concepts.

    A resource is considered a concept when it is explicitly typed as
    ``skos:Concept`` or carries a SKOS label, notation, or broader relation.
    The original resource IRI remains the source identity; labels and broader
    links are never interpreted as canonical entity identity.
    """
    payload = _bounded(content, label="RDF vocabulary")
    concept_limit = _limit(max_concepts, maximum=MAX_VOCABULARY_CONCEPTS, field="max_concepts")
    triple_limit = _limit(max_triples, maximum=MAX_RDF_TRIPLES, field="max_triples")
    retrieved = _retrieval_time(retrieved_at)
    try:
        graph = Graph()
        graph.parse(data=payload, format=rdf_format)
    except Exception as exc:  # RDFLib exposes parser-specific exception types.
        raise LinkedDataSourceError(f"RDF vocabulary cannot be parsed: {exc}") from exc
    if len(graph) > triple_limit:
        raise LinkedDataSourceError(f"RDF vocabulary exceeds the {triple_limit}-triple limit")

    candidates: set[URIRef] = set()
    for predicate in (
        RDF.type,
        SKOS.prefLabel,
        SKOS.altLabel,
        SKOS.notation,
        SKOS.broader,
    ):
        candidates.update(
            subject
            for subject in graph.subjects(predicate=predicate)
            if isinstance(subject, URIRef)
        )
    concepts = sorted(candidates, key=str)
    if not concepts:
        raise LinkedDataSourceError("RDF vocabulary contains no SKOS concepts")
    if len(concepts) > concept_limit:
        raise LinkedDataSourceError(f"RDF vocabulary contains more than {concept_limit} concepts")

    metadata = _source_metadata(
        source_id=source_id,
        source_version=source_version,
        license_id=license_id,
        license_url=license_url,
        retrieved_at=retrieved,
    )
    result: list[ReferenceConcept] = []
    for subject in concepts:
        subject_iri = _http_iri(str(subject), field="concept IRI")
        notations = sorted(
            str(value).strip()
            for value in graph.objects(subject, SKOS.notation)
            if str(value).strip()
        )
        code = notations[0] if notations else _iri_tail(subject_iri)
        schemes = sorted(
            str(value)
            for value in graph.objects(subject, SKOS.inScheme)
            if isinstance(value, URIRef)
        )
        scheme_id = schemes[0] if schemes else fallback_scheme_id or source_id
        scheme_id = _required_text(scheme_id, field="scheme_id")
        labels_by_value: dict[tuple[str, str], ReferenceLabel] = {}
        for predicate in (SKOS.prefLabel, SKOS.altLabel):
            for value in graph.objects(subject, predicate):
                if not isinstance(value, Literal) or not str(value).strip():
                    continue
                label = ReferenceLabel(_language(value), " ".join(str(value).split()))
                labels_by_value[(label.language, label.value)] = label
        broader_ids = tuple(
            sorted(
                _http_iri(str(value), field="broader IRI")
                for value in graph.objects(subject, SKOS.broader)
                if isinstance(value, URIRef)
            )
        )
        result.append(
            ReferenceConcept(
                **metadata,
                concept_id=_concept_id(scheme_id, code, subject_iri),
                scheme_id=scheme_id,
                code=_required_text(code, field="concept code"),
                labels=tuple(labels_by_value.values()),
                broader_ids=broader_ids,
                source_record_key=stable_source_record_key(source_id, subject_iri),
            )
        )
    return tuple(result)


def _local_name(tag: str) -> str:
    """Return the local part of an XML qualified name."""
    return tag.rsplit("}", 1)[-1]


def _documentation(element: ET.Element) -> str:
    """Extract a compact XSD annotation/documentation string."""
    values = [
        " ".join((node.text or "").split())
        for node in element.iter()
        if _local_name(node.tag) == "documentation" and (node.text or "").strip()
    ]
    return " ".join(dict.fromkeys(values))


def parse_xml_schema_vocabulary(
    content: bytes,
    *,
    source_id: str,
    source_version: str,
    license_id: str,
    license_url: str | None = None,
    retrieved_at: str | None = None,
    source_uri: str = "https://example.invalid/source",
    scheme_id: str | None = None,
    max_concepts: int = 10_000,
) -> tuple[ReferenceConcept, ...]:
    """Parse named XSD declarations as a bounded source vocabulary.

    CISE publishes an XML Schema rather than a standalone SKOS taxonomy. The
    adapter records schema element/type and enumeration names as source-scoped
    concepts so downstream mappings can reuse the vocabulary without treating
    an XML type name as a canonical equipment identity.
    """
    payload = _bounded(content, label="XML Schema vocabulary")
    if b"<!DOCTYPE" in payload.upper():
        raise LinkedDataSourceError("XML Schema DOCTYPE declarations are not allowed")
    concept_limit = _limit(max_concepts, maximum=MAX_VOCABULARY_CONCEPTS, field="max_concepts")
    retrieved = _retrieval_time(retrieved_at)
    scheme = _required_text(scheme_id or source_id, field="scheme_id")
    metadata = _source_metadata(
        source_id=source_id,
        source_version=source_version,
        license_id=license_id,
        license_url=license_url,
        retrieved_at=retrieved,
    )
    concepts: dict[str, tuple[str, str]] = {}
    try:
        for _, element in ET.iterparse(io.BytesIO(payload), events=("end",)):
            name = element.attrib.get("name")
            local = _local_name(element.tag)
            if (
                isinstance(name, str)
                and name.strip()
                and local
                in {
                    "element",
                    "complexType",
                    "simpleType",
                }
            ):
                code = name.strip()
                concepts.setdefault(code, (code, _documentation(element)))
            if local == "enumeration":
                value = element.attrib.get("value")
                parent = element
                parent_name = "value"
                if isinstance(value, str) and value.strip():
                    code = f"{parent_name}:{value.strip()}"
                    concepts.setdefault(code, (value.strip(), _documentation(parent)))
            element.clear()
    except ET.ParseError as exc:
        raise LinkedDataSourceError(f"XML Schema vocabulary cannot be parsed: {exc}") from exc
    if not concepts:
        raise LinkedDataSourceError("XML Schema contains no named vocabulary declarations")
    if len(concepts) > concept_limit:
        raise LinkedDataSourceError(f"XML Schema contains more than {concept_limit} concepts")
    result = []
    for code, (label, description) in sorted(concepts.items()):
        labels = (ReferenceLabel("en", label),)
        if description and description != label:
            labels += (ReferenceLabel("en", description),)
        result.append(
            ReferenceConcept(
                **metadata,
                concept_id=f"{scheme.rstrip('/')}/{urllib.parse.quote(code, safe='')}",
                scheme_id=scheme,
                code=_required_text(code, field="schema concept code"),
                labels=labels,
                source_record_key=stable_source_record_key(source_id, f"schema:{code}"),
            )
        )
    return tuple(result)


def _binding_value(binding: object, *, field: str) -> tuple[str, str | None, str]:
    """Read one SPARQL JSON binding and return value, language, and type."""
    if not isinstance(binding, Mapping):
        raise LinkedDataSourceError(f"SPARQL binding {field} must be an object")
    value = _required_text(binding.get("value"), field=f"binding {field}.value")
    kind = binding.get("type")
    if kind not in {"uri", "literal", "typed-literal", "bnode"}:
        raise LinkedDataSourceError(f"SPARQL binding {field} has an unsupported type")
    language = binding.get("xml:lang") or binding.get("lang")
    if language is not None and not isinstance(language, str):
        raise LinkedDataSourceError(f"SPARQL binding {field} language must be text")
    return value, language, str(kind)


def parse_dbpedia_sparql_json(
    content: bytes,
    *,
    source_version: str = DBPEDIA_SOURCE_VERSION,
    license_id: str = DBPEDIA_LICENSE_ID,
    license_url: str | None = DBPEDIA_LICENSE_URL,
    retrieved_at: str | None = None,
    source_uri: str = DBPEDIA_SOURCE_URL,
    entity_kind: str = "equipment_model",
    entity_var: str = "entity",
    label_vars: tuple[str, ...] = ("label", "name"),
    alias_vars: tuple[str, ...] = ("alias",),
    abstract_vars: tuple[str, ...] = ("abstract",),
    same_as_vars: tuple[str, ...] = ("sameAs", "sameas"),
    max_records: int = 10_000,
) -> tuple[ReferenceEntity | ReferenceAssertion, ...]:
    """Parse bounded DBpedia/SPARQL JSON bindings as entities and assertions."""
    payload = _bounded(content, label="SPARQL JSON")
    limit = _limit(max_records, maximum=MAX_SPARQL_ROWS, field="max_records")
    retrieved = _retrieval_time(retrieved_at)
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LinkedDataSourceError("SPARQL response is not valid UTF-8 JSON") from exc
    if not isinstance(document, Mapping):
        raise LinkedDataSourceError("SPARQL response must be a JSON object")
    results = document.get("results")
    bindings = results.get("bindings") if isinstance(results, Mapping) else None
    if not isinstance(bindings, list):
        raise LinkedDataSourceError("SPARQL response must contain results.bindings")
    if not bindings:
        raise LinkedDataSourceError("SPARQL response contains no bindings")
    if len(bindings) > limit:
        raise LinkedDataSourceError(f"SPARQL response exceeds the {limit}-row limit")
    metadata = _source_metadata(
        source_id=DBPEDIA_SOURCE_ID,
        source_version=source_version,
        license_id=license_id,
        license_url=license_url,
        retrieved_at=retrieved,
    )
    labels_by_entity: dict[str, dict[tuple[str, str], ReferenceLabel]] = defaultdict(dict)
    aliases_by_entity: dict[str, dict[tuple[str, str], ReferenceLabel]] = defaultdict(dict)
    bindings_by_entity: dict[str, list[tuple[int, Mapping[str, object]]]] = defaultdict(list)
    for index, raw_binding in enumerate(bindings):
        if not isinstance(raw_binding, Mapping):
            raise LinkedDataSourceError(f"SPARQL binding row {index} must be an object")
        entity_binding = raw_binding.get(entity_var)
        entity_value, _, entity_type = _binding_value(entity_binding, field=entity_var)
        if entity_type != "uri":
            raise LinkedDataSourceError(f"SPARQL {entity_var} must be a URI binding")
        entity_iri = _http_iri(entity_value, field=f"SPARQL {entity_var}")
        bindings_by_entity[entity_iri].append((index, raw_binding))
        for variable in label_vars:
            if variable not in raw_binding:
                continue
            value, language, kind = _binding_value(raw_binding[variable], field=variable)
            if kind not in {"literal", "typed-literal"}:
                continue
            label = ReferenceLabel(language or "und", " ".join(value.split()))
            labels_by_entity[entity_iri][(label.language, label.value)] = label
        for variable in alias_vars:
            if variable not in raw_binding:
                continue
            value, language, kind = _binding_value(raw_binding[variable], field=variable)
            if kind not in {"literal", "typed-literal"}:
                continue
            alias = ReferenceLabel(language or "und", " ".join(value.split()))
            aliases_by_entity[entity_iri][(alias.language, alias.value)] = alias

    result: list[ReferenceEntity | ReferenceAssertion] = []
    for entity_iri in sorted(bindings_by_entity):
        labels = labels_by_entity[entity_iri]
        aliases = aliases_by_entity[entity_iri]
        if not labels:
            labels["und", _iri_tail(entity_iri)] = ReferenceLabel("und", _iri_tail(entity_iri))
        names = tuple(dict.fromkeys((*labels.values(), *aliases.values())))
        entity = ReferenceEntity(
            **metadata,
            entity_kind=entity_kind,
            external_ids=(ReferenceIdentifier(DBPEDIA_RESOURCE_SCHEME, entity_iri),),
            names=names,
            source_record_key=stable_source_record_key(DBPEDIA_SOURCE_ID, entity_iri),
        )
        result.append(entity)
        for row_index, binding in bindings_by_entity[entity_iri]:
            evidence = f"{source_uri}#binding-{row_index}"
            for variable in abstract_vars:
                if variable not in binding:
                    continue
                value, language, kind = _binding_value(binding[variable], field=variable)
                if kind not in {"literal", "typed-literal"}:
                    continue
                result.append(
                    ReferenceAssertion(
                        **metadata,
                        subject=entity_iri,
                        predicate="http://dbpedia.org/ontology/abstract",
                        object_kind="literal",
                        literal_value=value,
                        language=language or None,
                        datatype_iri=None if language else XSD_STRING,
                        evidence_locator=evidence,
                        source_record_key=stable_source_record_key(
                            DBPEDIA_SOURCE_ID, f"{entity_iri}:abstract:{row_index}"
                        ),
                    )
                )
            for variable in same_as_vars:
                if variable not in binding:
                    continue
                value, _, kind = _binding_value(binding[variable], field=variable)
                if kind != "uri":
                    continue
                target = _http_iri(value, field=f"SPARQL {variable}")
                result.append(
                    ReferenceAssertion(
                        **metadata,
                        subject=entity_iri,
                        predicate="http://www.w3.org/2002/07/owl#sameAs",
                        object_kind="entity",
                        object_id=target,
                        evidence_locator=evidence,
                        source_record_key=stable_source_record_key(
                            DBPEDIA_SOURCE_ID, f"{entity_iri}:same-as:{variable}:{row_index}"
                        ),
                    )
                )
    return tuple(result)


def build_dbpedia_sparql_url(
    *, endpoint: str = DBPEDIA_SOURCE_URL, query: str, max_rows: int = 100
) -> str:
    """Build a bounded DBpedia SPARQL JSON request URL."""
    limit = _limit(max_rows, maximum=MAX_SPARQL_ROWS, field="max_rows")
    query_text = _required_text(query, field="query")
    if not re.search(r"\blimit\s+\d+\b", query_text, flags=re.IGNORECASE):
        query_text = f"{query_text.rstrip()}\nLIMIT {limit}"
    return (
        endpoint
        + ("&" if "?" in endpoint else "?")
        + urllib.parse.urlencode({"query": query_text, "format": "json"})
    )
