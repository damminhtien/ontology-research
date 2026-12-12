"""Open-world ontology features used by the controlled ablation track."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from foundry.evaluation.entity_resolution.protocols import EntityRecord


class AblationLevel(StrEnum):
    """Cumulative ontology configuration from O0 through O7."""

    O0 = "O0"
    O1 = "O1"
    O2 = "O2"
    O3 = "O3"
    O4 = "O4"
    O5 = "O5"
    O6 = "O6"
    O7 = "O7"


@dataclass(frozen=True)
class OntologyContext:
    """A frozen, experiment-local semantic context.

    The context contains only mappings and assertions declared for the
    experiment. Absence of a mapping is represented by a neutral score rather
    than a hard negative, preserving the open-world assumption.
    """

    subclass_of: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    concept_alignments: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    predicate_alignments: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    disjoint_types: frozenset[frozenset[str]] = frozenset()
    property_domains: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    property_ranges: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    record_index: Mapping[str, EntityRecord] = field(default_factory=dict)

    def ancestors(self, term: str) -> frozenset[str]:
        """Return a deterministic transitive superclass closure."""
        seen: set[str] = set()
        frontier = [term]
        while frontier:
            current = frontier.pop()
            if current in seen:
                continue
            seen.add(current)
            frontier.extend(self.subclass_of.get(current, ()))
        return frozenset(seen)

    def mapped_terms(self, term: str) -> frozenset[str]:
        """Return aligned concepts, retaining the source term itself."""
        return frozenset((term, *self.concept_alignments.get(term, ())))

    def mapped_predicates(self, predicate: str) -> frozenset[str]:
        """Return aligned predicates, retaining the source predicate itself."""
        return frozenset((predicate, *self.predicate_alignments.get(predicate, ())))

    def type_is_disjoint(self, left_type: str, right_type: str) -> bool:
        """Return true only for an explicit disjointness assertion."""
        return frozenset((left_type, right_type)) in self.disjoint_types


_LEVEL_ORDER = {level: index for index, level in enumerate(AblationLevel)}
_ACTIVE_BY_LEVEL: dict[AblationLevel, tuple[str, ...]] = {
    AblationLevel.O0: (),
    AblationLevel.O1: ("type_compatibility",),
    AblationLevel.O2: ("type_compatibility", "taxonomic_similarity"),
    AblationLevel.O3: (
        "type_compatibility",
        "taxonomic_similarity",
        "domain_range_compatibility",
    ),
    AblationLevel.O4: (
        "type_compatibility",
        "taxonomic_similarity",
        "domain_range_compatibility",
        "relational_consistency",
    ),
    AblationLevel.O5: (
        "type_compatibility",
        "taxonomic_similarity",
        "domain_range_compatibility",
        "relational_consistency",
        "temporal_compatibility",
    ),
    AblationLevel.O6: (
        "type_compatibility",
        "taxonomic_similarity",
        "domain_range_compatibility",
        "relational_consistency",
        "temporal_compatibility",
        "constraint_compatibility",
    ),
    AblationLevel.O7: (
        "type_compatibility",
        "taxonomic_similarity",
        "domain_range_compatibility",
        "relational_consistency",
        "temporal_compatibility",
        "constraint_compatibility",
        "evidence_quality",
    ),
}
_WEIGHTS = {
    "lexical_similarity": 0.40,
    "attribute_similarity": 0.20,
    "embedding_similarity": 0.10,
    "type_compatibility": 0.08,
    "taxonomic_similarity": 0.07,
    "domain_range_compatibility": 0.05,
    "relational_consistency": 0.04,
    "temporal_compatibility": 0.03,
    "constraint_compatibility": 0.02,
    "evidence_quality": 0.01,
}


def active_features(
    level: AblationLevel | str,
    excluded_features: Iterable[str] = (),
) -> tuple[str, ...]:
    """Return active semantic components after optional leave-one-out removal."""
    resolved = AblationLevel(level)
    excluded = set(excluded_features)
    unknown = excluded - set(_WEIGHTS)
    if unknown:
        raise ValueError(f"unknown ontology features: {sorted(unknown)}")
    return tuple(name for name in _ACTIVE_BY_LEVEL[resolved] if name not in excluded)


def _normalised_tokens(value: Any) -> set[str]:
    """Tokenize a scalar attribute without interpreting missing values."""
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return set()
    return {token for token in str(value).casefold().replace("-", " ").split() if token}


def _text_similarity(left: Any, right: Any) -> float:
    """Return a deterministic token overlap score."""
    left_tokens = _normalised_tokens(left)
    right_tokens = _normalised_tokens(right)
    if not left_tokens or not right_tokens:
        return 0.5
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def _type_compatibility(left: EntityRecord, right: EntityRecord, context: OntologyContext) -> float:
    """Score explicit type agreement while leaving unknown relationships neutral."""
    if left.entity_type == right.entity_type:
        return 1.0
    if context.type_is_disjoint(left.entity_type, right.entity_type):
        return 0.0
    left_terms = set(left.ontology_types) | {left.entity_type}
    right_terms = set(right.ontology_types) | {right.entity_type}
    if any(context.ancestors(term) & right_terms for term in left_terms):
        return 0.8
    if any(context.ancestors(term) & left_terms for term in right_terms):
        return 0.8
    return 0.5


def _taxonomic_similarity(
    left: EntityRecord, right: EntityRecord, context: OntologyContext
) -> float:
    """Compare class closures and aligned concepts without closed-world negatives."""
    left_terms = set().union(*(context.mapped_terms(term) for term in left.ontology_types))
    right_terms = set().union(*(context.mapped_terms(term) for term in right.ontology_types))
    if not left_terms or not right_terms:
        return 0.5
    left_closure = set().union(*(context.ancestors(term) for term in left_terms))
    right_closure = set().union(*(context.ancestors(term) for term in right_terms))
    if left_closure & right_closure:
        return len(left_closure & right_closure) / len(left_closure | right_closure)
    return 0.5


def _expected_type_match(
    record: EntityRecord,
    expected: Iterable[str],
    context: OntologyContext,
) -> float:
    """Score a domain/range assertion, treating missing target data as unknown."""
    expected_set = set(expected)
    if not expected_set:
        return 0.5
    if record.entity_type in expected_set:
        return 1.0
    if any(context.ancestors(term) & expected_set for term in record.ontology_types):
        return 0.8
    if any(context.type_is_disjoint(record.entity_type, term) for term in expected_set):
        return 0.0
    return 0.5


def _domain_range_compatibility(
    left: EntityRecord,
    right: EntityRecord,
    context: OntologyContext,
) -> float:
    """Check asserted relation domains/ranges for both records."""
    scores: list[float] = []
    for record in (left, right):
        for predicate, targets in record.relationships.items():
            domain_types = set()
            range_types = set()
            for mapped_predicate in context.mapped_predicates(predicate):
                domain_types.update(context.property_domains.get(mapped_predicate, ()))
                range_types.update(context.property_ranges.get(mapped_predicate, ()))
            domain_score = _expected_type_match(record, domain_types, context)
            scores.append(domain_score)
            for target_id in targets:
                target = context.record_index.get(target_id)
                scores.append(
                    _expected_type_match(target, range_types, context)
                    if target is not None
                    else 0.5
                )
    return sum(scores) / len(scores) if scores else 0.5


def _relational_consistency(
    left: EntityRecord,
    right: EntityRecord,
    context: OntologyContext,
) -> float:
    """Compare explicit relationship predicates and source-record targets."""
    left_predicates = set().union(*(context.mapped_predicates(key) for key in left.relationships))
    right_predicates = set().union(*(context.mapped_predicates(key) for key in right.relationships))
    if not left_predicates or not right_predicates:
        return 0.5
    predicate_overlap = len(left_predicates & right_predicates) / len(
        left_predicates | right_predicates
    )
    target_overlap_scores = []
    for predicate in left_predicates & right_predicates:
        left_targets = _mapped_targets(left, predicate, context)
        right_targets = _mapped_targets(right, predicate, context)
        if left_targets and right_targets:
            target_overlap_scores.append(
                len(left_targets & right_targets) / len(left_targets | right_targets)
            )
    target_score = (
        sum(target_overlap_scores) / len(target_overlap_scores) if target_overlap_scores else 0.5
    )
    return 0.7 * predicate_overlap + 0.3 * target_score


def _mapped_targets(
    record: EntityRecord,
    predicate: str,
    context: OntologyContext,
) -> set[str]:
    """Collect targets from source predicates aligned with one canonical predicate."""
    targets: set[str] = set()
    for source_predicate, values in record.relationships.items():
        if predicate not in context.mapped_predicates(source_predicate):
            continue
        targets.update(values)
    return targets


def _temporal_compatibility(left: EntityRecord, right: EntityRecord) -> float:
    """Score interval overlap; absent intervals are unknown, not contradictory."""
    if left.valid_from is None or right.valid_from is None:
        return 0.5
    left_start = left.valid_from.replace(tzinfo=left.valid_from.tzinfo or UTC).astimezone(UTC)
    right_start = right.valid_from.replace(tzinfo=right.valid_from.tzinfo or UTC).astimezone(UTC)
    left_end = (
        left.valid_until.replace(tzinfo=left.valid_until.tzinfo or UTC).astimezone(UTC)
        if left.valid_until
        else datetime.max.replace(tzinfo=UTC)
    )
    right_end = (
        right.valid_until.replace(tzinfo=right.valid_until.tzinfo or UTC).astimezone(UTC)
        if right.valid_until
        else datetime.max.replace(tzinfo=UTC)
    )
    return 1.0 if max(left_start, right_start) <= min(left_end, right_end) else 0.0


def compute_ontology_features(
    left: EntityRecord,
    right: EntityRecord,
    context: OntologyContext,
    *,
    base_features: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """Compute base and semantic features for one pair."""
    left_attributes = left.attributes
    right_attributes = right.attributes
    shared_keys = sorted(set(left_attributes) & set(right_attributes))
    attribute_scores = [
        _text_similarity(left_attributes[key], right_attributes[key]) for key in shared_keys
    ]
    attributes = sum(attribute_scores) / len(attribute_scores) if attribute_scores else 0.5
    features = {
        "lexical_similarity": 0.5,
        "attribute_similarity": attributes,
        "embedding_similarity": 0.5,
        "type_compatibility": _type_compatibility(left, right, context),
        "taxonomic_similarity": _taxonomic_similarity(left, right, context),
        "domain_range_compatibility": _domain_range_compatibility(left, right, context),
        "relational_consistency": _relational_consistency(left, right, context),
        "temporal_compatibility": _temporal_compatibility(left, right),
        "constraint_compatibility": (
            0.0 if context.type_is_disjoint(left.entity_type, right.entity_type) else 1.0
        ),
        "evidence_quality": (left.evidence_quality + right.evidence_quality) / 2.0,
    }
    if base_features:
        features.update(base_features)
    return features


def feature_matched_signal(
    left: EntityRecord,
    right: EntityRecord,
    context: OntologyContext,
) -> float:
    """Use the same mapped inputs as an opaque structured feature, without closure."""
    left_terms = set().union(*(context.mapped_terms(term) for term in left.ontology_types))
    right_terms = set().union(*(context.mapped_terms(term) for term in right.ontology_types))
    type_overlap = (
        len(left_terms & right_terms) / len(left_terms | right_terms)
        if left_terms | right_terms
        else 0.5
    )
    left_predicates = set().union(
        *(context.mapped_predicates(predicate) for predicate in left.relationships)
    )
    right_predicates = set().union(
        *(context.mapped_predicates(predicate) for predicate in right.relationships)
    )
    relation_overlap = (
        len(left_predicates & right_predicates) / len(left_predicates | right_predicates)
        if left_predicates | right_predicates
        else 0.5
    )
    return 0.5 * type_overlap + 0.5 * relation_overlap


def weighted_score(
    features: Mapping[str, float],
    level: AblationLevel | str,
    excluded_features: Iterable[str] = (),
) -> float:
    """Combine active components and renormalize, keeping O0 comparable."""
    active = {
        "lexical_similarity",
        "attribute_similarity",
        "embedding_similarity",
        *active_features(level, excluded_features),
    }
    weights = {name: _WEIGHTS[name] for name in active}
    denominator = sum(weights.values())
    if denominator == 0.0:
        raise ValueError("an ablation configuration must retain at least one feature")
    return max(
        0.0,
        min(
            1.0,
            sum(features.get(name, 0.5) * weight for name, weight in weights.items()) / denominator,
        ),
    )


def is_hard_incompatibility(
    left: EntityRecord,
    right: EntityRecord,
    context: OntologyContext,
) -> bool:
    """Return only logically justified type incompatibilities."""
    return context.type_is_disjoint(left.entity_type, right.entity_type)
