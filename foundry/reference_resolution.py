"""Prepare reviewable crosswalk candidates for vehicle reference records."""

from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import combinations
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
REFERENCE_RESOLUTION_SOURCE_VERSION = "vehicle-reference-crosswalk-v3"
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
_COMMON_TOKEN_POSTING_LIMIT = 256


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
        return _crosswalk_assertions(
            crosswalk_id=self.crosswalk_id,
            source=self.source_identifier,
            target_id=reference_entity_iri(self.target_model),
            target_source_id=self.target_model.source_id,
            target_source_record_key=self.target_model.source_record_key,
            status=self.status,
            mapping_basis=self.mapping_basis,
            candidate_method=self.resolution.candidate_method,
            ranking_score=self.ranking_score,
            retrieved_at=self.retrieved_at,
        )


@dataclass(frozen=True)
class ReferenceConceptCrosswalkCandidate:
    """A review-only mapping candidate between concepts in separate schemes."""

    crosswalk_id: str
    source_identifier: ReferenceConcept
    target_concept: ReferenceConcept
    mapping_basis: str
    candidate_method: str
    ranking_score: float
    retrieved_at: str

    @property
    def status(self) -> str:
        """Concept mappings remain candidates until a reviewer accepts them."""
        return "candidate"

    def to_assertions(self) -> tuple[ReferenceAssertion, ...]:
        """Serialize the candidate with both source-record keys as evidence."""
        return _crosswalk_assertions(
            crosswalk_id=self.crosswalk_id,
            source=self.source_identifier,
            target_id=self.target_concept.concept_id,
            target_source_id=self.target_concept.source_id,
            target_source_record_key=self.target_concept.source_record_key,
            status=self.status,
            mapping_basis=self.mapping_basis,
            candidate_method=self.candidate_method,
            ranking_score=self.ranking_score,
            retrieved_at=self.retrieved_at,
        )


@dataclass(frozen=True)
class ReferenceEntityMatchCandidate:
    """A review-only label candidate between source-scoped entities."""

    source_entity: ReferenceEntity
    target_entity: ReferenceEntity
    candidate_method: str
    ranking_score: float
    mapping_basis: str
    retrieved_at: str

    @property
    def review_required(self) -> bool:
        """Entity labels never establish canonical identity by themselves."""
        return True

    @property
    def evidence_locator(self) -> str:
        """Return both source-record keys used to generate this candidate."""
        return f"{self.source_entity.source_record_key}|{self.target_entity.source_record_key}"


def propose_reference_entity_candidates(
    source_entities: tuple[ReferenceEntity, ...] | list[ReferenceEntity],
    target_entities: tuple[ReferenceEntity, ...] | list[ReferenceEntity],
    *,
    source_kinds: frozenset[str] | set[str] | None = None,
    target_kinds: frozenset[str] | set[str] | None = None,
    minimum_similarity: float = 0.5,
    retrieved_at: str | None = None,
) -> tuple[ReferenceEntityMatchCandidate, ...]:
    """Suggest cross-source entity matches from same-language names.

    Exact labels and token-Jaccard matches are candidates only. The function
    intentionally does not call the canonical identity writer, create merge
    events, or select one target when several source records share a label.
    """
    if not 0.0 <= minimum_similarity <= 1.0:
        raise ValueError("minimum_similarity must be between zero and one")
    sources = tuple(
        entity
        for entity in source_entities
        if source_kinds is None or entity.entity_kind in source_kinds
    )
    targets = tuple(
        entity
        for entity in target_entities
        if target_kinds is None or entity.entity_kind in target_kinds
    )
    target_labels: list[tuple[ReferenceEntity, str, str, frozenset[str]]] = []
    exact_index: dict[tuple[str, str], set[int]] = {}
    token_index: dict[tuple[str, str], set[int]] = {}
    for target in targets:
        for label in target.names:
            normalized = _normalized_label(label.value)
            if not normalized:
                continue
            index = len(target_labels)
            tokens = frozenset(normalized.split())
            target_labels.append((target, label.language, normalized, tokens))
            exact_index.setdefault((label.language, normalized), set()).add(index)
            for token in tokens:
                token_index.setdefault((label.language, token), set()).add(index)
    common_tokens = {
        key for key, posting in token_index.items() if len(posting) > _COMMON_TOKEN_POSTING_LIMIT
    }
    retrieval_time = retrieved_at or _latest_retrieval_time((*sources, *targets))
    candidates: dict[tuple[str, str], ReferenceEntityMatchCandidate] = {}
    for source in sources:
        matching_by_target: dict[int, list[tuple[float, str, str]]] = {}
        for label in source.names:
            normalized_source = _normalized_label(label.value)
            if not normalized_source:
                continue
            source_tokens = frozenset(normalized_source.split())
            possible_targets = _concept_candidate_target_indexes(
                label.language,
                normalized_source,
                source_tokens,
                exact_index,
                token_index,
                common_tokens,
            )
            for target_index in possible_targets:
                target, _, normalized_target, target_tokens = target_labels[target_index]
                if source.source_id == target.source_id:
                    continue
                if normalized_source == normalized_target:
                    matching_by_target.setdefault(target_index, []).append(
                        (
                            1.0,
                            "exact_normalized_label",
                            "same normalized language-tagged entity label; candidate only",
                        )
                    )
                    continue
                shared_tokens = source_tokens & target_tokens
                union_tokens = source_tokens | target_tokens
                similarity = len(shared_tokens) / len(union_tokens) if union_tokens else 0.0
                if len(shared_tokens) >= 2 and similarity >= minimum_similarity:
                    matching_by_target.setdefault(target_index, []).append(
                        (
                            similarity,
                            "token_jaccard",
                            "shared normalized language-tagged entity-name tokens; candidate only",
                        )
                    )
        for target_index, matching_scores in matching_by_target.items():
            target = target_labels[target_index][0]
            score, method, basis = max(matching_scores, key=lambda item: (item[0], item[1]))
            key = (source.source_record_key, target.source_record_key)
            current = candidates.get(key)
            if current is None or score > current.ranking_score:
                candidates[key] = ReferenceEntityMatchCandidate(
                    source_entity=source,
                    target_entity=target,
                    candidate_method=method,
                    ranking_score=score,
                    mapping_basis=basis,
                    retrieved_at=retrieval_time,
                )
    return tuple(
        sorted(
            candidates.values(),
            key=lambda candidate: (
                candidate.source_entity.source_record_key,
                candidate.target_entity.source_record_key,
            ),
        )
    )


def _crosswalk_assertions(
    *,
    crosswalk_id: str,
    source: ReferenceConcept,
    target_id: str,
    target_source_id: str,
    target_source_record_key: str,
    status: str,
    mapping_basis: str,
    candidate_method: str,
    ranking_score: float,
    retrieved_at: str,
) -> tuple[ReferenceAssertion, ...]:
    """Serialize a typed crosswalk candidate without asserting equivalence."""
    evidence_locator = f"{source.source_record_key}|{target_source_record_key}"
    review_qualifiers = (
        ReferenceQualifier("candidateScore", f"{ranking_score:.4f}", datatype_iri=XSD_DECIMAL),
        ReferenceQualifier("candidateMethod", candidate_method),
        ReferenceQualifier("reviewRequired", "true", datatype_iri=XSD_BOOLEAN),
    )
    facts = (
        (RDF_TYPE, "entity", VEHICLE_CROSSWALK, ()),
        (VEHICLE_SOURCE_IDENTIFIER, "entity", source.concept_id, ()),
        (VEHICLE_TARGET_ENTITY, "entity", target_id, ()),
        (VEHICLE_MATCH_STATUS, "literal", status, review_qualifiers),
        (VEHICLE_MAPPING_BASIS, "literal", mapping_basis, ()),
        (VEHICLE_FROM_SOURCE, "entity", source.source_id, ()),
        (VEHICLE_TO_SOURCE, "entity", target_source_id, ()),
    )
    return tuple(
        ReferenceAssertion(
            source_record_key=stable_source_record_key(
                REFERENCE_RESOLUTION_SOURCE_ID,
                f"{crosswalk_id}:{predicate.rsplit('#', 1)[-1]}",
            ),
            source_id=REFERENCE_RESOLUTION_SOURCE_ID,
            source_version=REFERENCE_RESOLUTION_SOURCE_VERSION,
            license_id=REFERENCE_RESOLUTION_LICENSE_ID,
            license_url=None,
            retrieved_at=retrieved_at,
            subject=crosswalk_id,
            predicate=predicate,
            object_kind=object_kind,
            object_id=value if object_kind == "entity" else None,
            literal_value=value if object_kind == "literal" else None,
            datatype_iri=XSD_STRING if object_kind == "literal" else None,
            evidence_locator=evidence_locator,
            evidence_text=(
                f"{mapping_basis}; candidate ranking is not a match probability; review required"
            ),
            qualifiers=qualifiers,
        )
        for predicate, object_kind, value, qualifiers in facts
    )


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


def propose_reference_concept_crosswalks(
    source_concepts: tuple[ReferenceConcept, ...] | list[ReferenceConcept],
    target_concepts: tuple[ReferenceConcept, ...] | list[ReferenceConcept],
    *,
    minimum_similarity: float = 0.5,
    retrieved_at: str | None = None,
) -> tuple[ReferenceConceptCrosswalkCandidate, ...]:
    """Suggest cross-scheme concept links from same-language labels only.

    Exact normalized labels and token Jaccard matches are review candidates, not
    accepted mappings. Fuzzy matches require at least two shared tokens so a
    generic single word cannot generate a candidate by itself.
    """
    if not 0.0 <= minimum_similarity <= 1.0:
        raise ValueError("minimum_similarity must be between zero and one")

    sources = tuple(source_concepts)
    targets = tuple(target_concepts)
    target_labels: list[tuple[ReferenceConcept, str, str, frozenset[str]]] = []
    exact_index: dict[tuple[str, str], set[int]] = {}
    token_index: dict[tuple[str, str], set[int]] = {}
    for target in targets:
        for label in target.labels:
            normalized = _normalized_label(label.value)
            if not normalized:
                continue
            index = len(target_labels)
            tokens = frozenset(normalized.split())
            target_labels.append((target, label.language, normalized, tokens))
            exact_index.setdefault((label.language, normalized), set()).add(index)
            for token in tokens:
                token_index.setdefault((label.language, token), set()).add(index)
    common_tokens = {
        key for key, posting in token_index.items() if len(posting) > _COMMON_TOKEN_POSTING_LIMIT
    }
    retrieval_time = retrieved_at or _latest_retrieval_time((*sources, *targets))
    candidates: dict[tuple[str, str], ReferenceConceptCrosswalkCandidate] = {}
    for source in sources:
        source_labels = {
            (label.language, _normalized_label(label.value))
            for label in source.labels
            if _normalized_label(label.value)
        }
        matching_by_target: dict[int, list[tuple[float, str, str]]] = {}
        for source_language, normalized_source in source_labels:
            source_tokens = frozenset(normalized_source.split())
            possible_targets = _concept_candidate_target_indexes(
                source_language,
                normalized_source,
                source_tokens,
                exact_index,
                token_index,
                common_tokens,
            )
            for target_index in possible_targets:
                target, _, normalized_target, target_tokens = target_labels[target_index]
                if source.source_id == target.source_id:
                    continue
                if normalized_source == normalized_target:
                    matching_by_target.setdefault(target_index, []).append(
                        (
                            1.0,
                            "exact_normalized_label",
                            "same normalized language-tagged label; candidate only",
                        )
                    )
                    continue
                shared_tokens = source_tokens & target_tokens
                union_tokens = source_tokens | target_tokens
                similarity = len(shared_tokens) / len(union_tokens) if union_tokens else 0.0
                if len(shared_tokens) >= 2 and similarity >= minimum_similarity:
                    matching_by_target.setdefault(target_index, []).append(
                        (
                            similarity,
                            "token_jaccard",
                            "shared normalized language-tagged label tokens; candidate only",
                        )
                    )
        for target_index, matching_scores in matching_by_target.items():
            target = target_labels[target_index][0]
            score, method, basis = max(matching_scores, key=lambda item: (item[0], item[1]))
            key = (source.source_record_key, target.source_record_key)
            current = candidates.get(key)
            if current is None or score > current.ranking_score:
                candidates[key] = ReferenceConceptCrosswalkCandidate(
                    crosswalk_id=_crosswalk_id(source, target),
                    source_identifier=source,
                    target_concept=target,
                    mapping_basis=basis,
                    candidate_method=method,
                    ranking_score=score,
                    retrieved_at=retrieval_time,
                )
    return tuple(candidates[key] for key in sorted(candidates))


def _concept_candidate_target_indexes(
    language: str,
    normalized_source: str,
    source_tokens: frozenset[str],
    exact_index: dict[tuple[str, str], set[int]],
    token_index: dict[tuple[str, str], set[int]],
    common_tokens: set[tuple[str, str]],
) -> set[int]:
    """Retrieve exact and two-token candidates without expanding hot postings.

    Rare-token postings are bounded by a fixed fanout. Hot-token candidates
    enter only through a pair posting, which is necessary for the existing
    two-shared-token fuzzy-match rule. Exact labels are always retained.
    """
    candidates = set(exact_index.get((language, normalized_source), ()))
    ordered_tokens = sorted(source_tokens)
    for token in ordered_tokens:
        token_key = (language, token)
        if token_key not in common_tokens:
            candidates.update(token_index.get(token_key, ()))
    for left, right in combinations(ordered_tokens, 2):
        left_posting = token_index.get((language, left), set())
        right_posting = token_index.get((language, right), set())
        if (
            ((language, left) in common_tokens or (language, right) in common_tokens)
            and left_posting
            and right_posting
        ):
            smaller, larger = sorted((left_posting, right_posting), key=len)
            candidates.update(index for index in smaller if index in larger)
    return candidates


def _search_names(concept: ReferenceConcept) -> tuple[str, ...]:
    """Search the source code and its labels, removing duplicates stably."""
    return tuple(dict.fromkeys((concept.code, *(label.value for label in concept.labels))))


def _normalized_label(value: str) -> str:
    """Normalize punctuation and case without removing language-specific words."""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join("".join(char if char.isalnum() else " " for char in normalized).split())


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


def _crosswalk_id(concept: ReferenceConcept, target: ReferenceConcept | ReferenceEntity) -> str:
    """Create a deterministic crosswalk subject for one source-record pair."""
    key = "\0".join(
        (
            concept.source_id,
            concept.source_record_key,
            target.source_id,
            target.source_record_key,
        )
    )
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return f"urn:vehicle:crosswalk:{digest}"


def reference_entity_iri(entity: ReferenceEntity) -> str:
    """Return a stable source entity IRI, preferring its Wikidata identifier."""
    for identifier in entity.external_ids:
        if identifier.scheme_id == WIKIDATA_ENTITY_SCHEME:
            return f"{WIKIDATA_ENTITY_BASE}{quote(identifier.identifier, safe='')}"
    digest = hashlib.sha256(f"{entity.source_id}\0{entity.source_record_key}".encode()).hexdigest()
    return f"urn:vehicle:reference-entity:{digest}"
