"""Prepare reviewable crosswalk candidates for vehicle reference records."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

from foundry.identity import (
    IdentifierPolicy,
    IdentityDecision,
    IdentityService,
    Resolution,
    SourceRecordIdentity,
)
from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference_contracts import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceQualifier,
)

REFERENCE_RESOLUTION_SOURCE_ID = normalize_source_id("vehicle-reference-resolution")
REFERENCE_RESOLUTION_SOURCE_VERSION = "vehicle-model-crosswalk-v1"
REFERENCE_RESOLUTION_LICENSE_ID = "NOASSERTION"
WIKIDATA_ENTITY_SCHEME = "https://www.wikidata.org/"
WIKIDATA_ENTITY_BASE = "https://www.wikidata.org/entity/"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
XSD_DECIMAL = "http://www.w3.org/2001/XMLSchema#decimal"
XSD_BOOLEAN = "http://www.w3.org/2001/XMLSchema#boolean"
VEHICLE_NS = "https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#"
VEHICLE_CROSSWALK = f"{VEHICLE_NS}Crosswalk"
VEHICLE_SOURCE_IDENTIFIER = f"{VEHICLE_NS}sourceIdentifier"
VEHICLE_TARGET_ENTITY = f"{VEHICLE_NS}targetEntity"
VEHICLE_MATCH_STATUS = f"{VEHICLE_NS}matchStatus"
VEHICLE_MAPPING_BASIS = f"{VEHICLE_NS}mappingBasis"
VEHICLE_FROM_SOURCE = f"{VEHICLE_NS}fromSource"
VEHICLE_TO_SOURCE = f"{VEHICLE_NS}toSource"


@dataclass(frozen=True)
class ReferenceCrosswalkCandidate:
    """A proposed mapping that remains unaccepted until reviewed."""

    crosswalk_id: str
    source_identifier: ReferenceConcept
    target_model: ReferenceEntity
    resolution: Resolution
    mapping_basis: str
    retrieved_at: str

    @property
    def status(self) -> str:
        """Concept-to-model mappings are candidates, never identity matches."""
        return "candidate"

    @property
    def ranking_score(self) -> float:
        """Return the resolver's ranking score, not a match probability."""
        return self.resolution.confidence

    def to_assertions(self) -> tuple[ReferenceAssertion, ...]:
        """Serialize the candidate using the existing typed assertion contract."""
        source = self.source_identifier
        target = self.target_model
        evidence_locator = f"{source.source_record_key}|{target.source_record_key}"
        review_qualifiers = (
            ReferenceQualifier(
                "candidateScore", f"{self.ranking_score:.4f}", datatype_iri=XSD_DECIMAL
            ),
            ReferenceQualifier("candidateMethod", self.resolution.candidate_method),
            ReferenceQualifier("reviewRequired", "true", datatype_iri=XSD_BOOLEAN),
        )
        facts = (
            (RDF_TYPE, "entity", VEHICLE_CROSSWALK, ()),
            (VEHICLE_SOURCE_IDENTIFIER, "entity", source.concept_id, ()),
            (VEHICLE_TARGET_ENTITY, "entity", _reference_entity_iri(target), ()),
            (VEHICLE_MATCH_STATUS, "literal", self.status, review_qualifiers),
            (VEHICLE_MAPPING_BASIS, "literal", self.mapping_basis, ()),
            (VEHICLE_FROM_SOURCE, "entity", source.source_id, ()),
            (VEHICLE_TO_SOURCE, "entity", target.source_id, ()),
        )
        assertions: list[ReferenceAssertion] = []
        for predicate, object_kind, value, qualifiers in facts:
            field_name = predicate.rsplit("#", 1)[-1]
            object_id = value if object_kind == "entity" else None
            literal_value = value if object_kind == "literal" else None
            assertions.append(
                ReferenceAssertion(
                    source_record_key=stable_source_record_key(
                        REFERENCE_RESOLUTION_SOURCE_ID,
                        f"{self.crosswalk_id}:{field_name}",
                    ),
                    source_id=REFERENCE_RESOLUTION_SOURCE_ID,
                    source_version=REFERENCE_RESOLUTION_SOURCE_VERSION,
                    license_id=REFERENCE_RESOLUTION_LICENSE_ID,
                    license_url=None,
                    retrieved_at=self.retrieved_at,
                    subject=self.crosswalk_id,
                    predicate=predicate,
                    object_kind=object_kind,
                    object_id=object_id,
                    literal_value=literal_value,
                    datatype_iri=XSD_STRING if object_kind == "literal" else None,
                    evidence_locator=evidence_locator,
                    evidence_text=(
                        f"{self.mapping_basis}; "
                        "candidate ranking is not a match probability; review required"
                    ),
                    qualifiers=qualifiers,
                )
            )
        return tuple(assertions)


def propose_vehicle_model_crosswalks(
    source_concepts: tuple[ReferenceConcept, ...] | list[ReferenceConcept],
    target_models: tuple[ReferenceEntity, ...] | list[ReferenceEntity],
    *,
    retrieved_at: str | None = None,
) -> tuple[ReferenceCrosswalkCandidate, ...]:
    """Use read-only identity resolution to queue identifier-to-model candidates.

    Every source concept scheme is configured candidate-only for this operation:
    a classification code or designator can suggest a model but cannot establish
    that a concept and a model are the same thing.
    """
    concepts = tuple(source_concepts)
    models = tuple(model for model in target_models if model.entity_kind == "vehicle_model")
    schemes = {
        concept.scheme_id: IdentifierPolicy(unique_authoritative=False, confidence=0.40)
        for concept in concepts
    }
    identity = IdentityService(identifier_policies=schemes)
    indexed_models: dict[str, ReferenceEntity] = {}
    registrations: list[dict[str, object]] = []
    for model in models:
        entity_id = _index_entity_id(model)
        indexed_models[entity_id] = model
        registrations.append(
            {
                "entity_id": entity_id,
                "entity_type": model.entity_kind,
                "aliases": [name.value for name in model.names],
                "external_ids": [
                    (identifier.scheme_id, identifier.identifier)
                    for identifier in model.external_ids
                ],
                "source_record": (model.source_id, model.source_record_key),
            }
        )
    identity.register_batch(registrations)

    retrieval_time = retrieved_at or _latest_retrieval_time((*concepts, *models))
    candidates: dict[tuple[str, str], ReferenceCrosswalkCandidate] = {}
    for concept in concepts:
        if not concept.code.strip():
            continue
        for search_name in _search_names(concept):
            resolution = identity.resolve(
                name=search_name,
                external_source=concept.scheme_id,
                external_id=concept.code,
                entity_type="vehicle_model",
                source_record=SourceRecordIdentity(concept.source_id, concept.source_record_key),
                prepare_only=True,
            )
            if resolution.decision is not IdentityDecision.REVIEW:
                continue
            for internal_id in resolution.candidates:
                target = indexed_models.get(internal_id)
                if target is None or target.source_id == concept.source_id:
                    continue
                key = (concept.source_record_key, target.source_record_key)
                current = candidates.get(key)
                if current is None or _candidate_rank(resolution) > _candidate_rank(
                    current.resolution
                ):
                    candidates[key] = ReferenceCrosswalkCandidate(
                        crosswalk_id=_crosswalk_id(concept, target),
                        source_identifier=concept,
                        target_model=target,
                        resolution=resolution,
                        mapping_basis=_mapping_basis(resolution),
                        retrieved_at=retrieval_time,
                    )
    return tuple(candidates[key] for key in sorted(candidates))


def _search_names(concept: ReferenceConcept) -> tuple[str, ...]:
    """Search the source code and its labels, removing duplicates stably."""
    return tuple(dict.fromkeys((concept.code, *(label.value for label in concept.labels))))


def _latest_retrieval_time(records: tuple[ReferenceConcept | ReferenceEntity, ...]) -> str:
    """Derive deterministic output time from the source snapshots."""
    if not records:
        return datetime.now(UTC).isoformat()
    return max(
        (record.retrieved_at for record in records),
        key=lambda value: datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC),
    )


def _mapping_basis(resolution: Resolution) -> str:
    """Describe which candidate path produced the review item."""
    return {
        "identifier_candidate": "same namespace identifier; candidate only",
        "alias_candidate": "same normalized label; candidate only",
        "fuzzy_candidate": "shared model-name tokens; candidate only",
    }.get(resolution.candidate_method, "identity candidate; manual review required")


def _candidate_rank(resolution: Resolution) -> tuple[int, float]:
    """Prefer a direct identifier or exact-label signal over token overlap."""
    method_priority = {
        "identifier_candidate": 3,
        "alias_candidate": 2,
        "fuzzy_candidate": 1,
    }
    return method_priority.get(resolution.candidate_method, 0), resolution.confidence


def _index_entity_id(entity: ReferenceEntity) -> str:
    """Create a stable temporary index ID independent of world entity IDs."""
    digest = hashlib.sha256(f"{entity.source_id}\0{entity.source_record_key}".encode()).hexdigest()
    return f"urn:vehicle-reference-index:{digest}"


def _crosswalk_id(concept: ReferenceConcept, entity: ReferenceEntity) -> str:
    """Create a deterministic crosswalk subject for one source-record pair."""
    key = "\0".join(
        (
            concept.source_id,
            concept.source_record_key,
            entity.source_id,
            entity.source_record_key,
        )
    )
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return f"urn:vehicle:crosswalk:{digest}"


def _reference_entity_iri(entity: ReferenceEntity) -> str:
    """Return a stable source entity IRI, preferring its Wikidata identifier."""
    for identifier in entity.external_ids:
        if identifier.scheme_id == WIKIDATA_ENTITY_SCHEME:
            return f"{WIKIDATA_ENTITY_BASE}{quote(identifier.identifier, safe='')}"
    digest = hashlib.sha256(f"{entity.source_id}\0{entity.source_record_key}".encode()).hexdigest()
    return f"urn:vehicle:reference-entity:{digest}"
