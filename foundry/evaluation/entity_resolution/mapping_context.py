"""Build evaluation ontology contexts from validated mapping catalogs."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping

from foundry.evaluation.entity_resolution.mappings import (
    CrossVocabularyMapping,
    MappingKind,
    MappingRelation,
    SchemaAssertion,
    ValidatedMappingCatalog,
)
from foundry.evaluation.entity_resolution.ontology_features import OntologyContext
from foundry.evaluation.entity_resolution.protocols import EntityRecord


def build_ontology_context(
    records: Mapping[str, EntityRecord],
    catalog: ValidatedMappingCatalog,
) -> OntologyContext:
    """Translate accepted vocabulary facts into the existing feature context."""
    subclass_of: dict[str, set[str]] = defaultdict(set)
    concept_alignments: dict[str, set[str]] = defaultdict(set)
    predicate_alignments: dict[str, set[str]] = defaultdict(set)
    disjoint_types: set[frozenset[str]] = set()
    property_domains: dict[str, set[str]] = defaultdict(set)
    property_ranges: dict[str, set[str]] = defaultdict(set)

    for assertion in catalog.schema_assertions:
        _apply_schema_assertion(
            assertion,
            subclass_of=subclass_of,
            disjoint_types=disjoint_types,
            property_domains=property_domains,
            property_ranges=property_ranges,
        )
    for mapping in catalog.accepted_mappings:
        if mapping.kind in {MappingKind.CONCEPT, MappingKind.TYPE}:
            _apply_concept_mapping(mapping, concept_alignments, subclass_of, disjoint_types)
        elif mapping.kind in {MappingKind.PROPERTY, MappingKind.RELATION} and mapping.relation in {
            MappingRelation.EQUIVALENT,
            MappingRelation.CLOSE,
        }:
            predicate_alignments[mapping.source_term].add(mapping.target_term)
            predicate_alignments[mapping.target_term].add(mapping.source_term)

    return OntologyContext(
        subclass_of={key: tuple(sorted(values)) for key, values in subclass_of.items()},
        concept_alignments={
            key: tuple(sorted(values)) for key, values in concept_alignments.items()
        },
        predicate_alignments={
            key: tuple(sorted(values)) for key, values in predicate_alignments.items()
        },
        disjoint_types=frozenset(disjoint_types),
        property_domains={key: tuple(sorted(values)) for key, values in property_domains.items()},
        property_ranges={key: tuple(sorted(values)) for key, values in property_ranges.items()},
        record_index=records,
    )


def _apply_concept_mapping(
    mapping: CrossVocabularyMapping,
    concept_alignments: dict[str, set[str]],
    subclass_of: dict[str, set[str]],
    disjoint_types: set[frozenset[str]],
) -> None:
    """Apply one accepted concept/type mapping with explicit relation semantics."""
    source = mapping.source_term
    target = mapping.target_term
    relation = mapping.relation
    if relation in {MappingRelation.EQUIVALENT, MappingRelation.CLOSE}:
        concept_alignments[source].add(target)
        concept_alignments[target].add(source)
    elif relation == MappingRelation.BROADER:
        subclass_of[target].add(source)
    elif relation == MappingRelation.NARROWER:
        subclass_of[source].add(target)
    elif relation == MappingRelation.DISJOINT:
        disjoint_types.add(frozenset((source, target)))


def _apply_schema_assertion(
    assertion: SchemaAssertion,
    *,
    subclass_of: dict[str, set[str]],
    disjoint_types: set[frozenset[str]],
    property_domains: dict[str, set[str]],
    property_ranges: dict[str, set[str]],
) -> None:
    """Apply a canonical vocabulary schema assertion."""
    if assertion.relation in {"subClassOf", "broader"}:
        subclass_of[assertion.subject].add(assertion.object_term)
    elif assertion.relation in {"domain", "rdfs:domain"}:
        property_domains[assertion.subject].add(assertion.object_term)
    elif assertion.relation in {"range", "rdfs:range"}:
        property_ranges[assertion.subject].add(assertion.object_term)
    elif assertion.relation in {"disjointWith", "disjoint"}:
        disjoint_types.add(frozenset((assertion.subject, assertion.object_term)))
