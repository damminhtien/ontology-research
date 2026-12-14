"""Ontology-aware entity-resolution evaluation contracts and runners."""

from foundry.evaluation.entity_resolution.alignment import (
    AlignmentDataset,
    AlignmentFold,
    AlignmentLink,
    OpenWorldAlignmentDataset,
)
from foundry.evaluation.entity_resolution.mappings import (
    CrossVocabularyMapping,
    MappingEvidence,
    MappingKind,
    MappingRelation,
    MappingReview,
    MappingStatus,
    MappingValidationReport,
    ReviewRole,
    SchemaAssertion,
    SemanticConstraint,
    ValidatedMappingCatalog,
)
from foundry.evaluation.entity_resolution.protocols import (
    Decision,
    EntityRecord,
    EvaluationDataset,
    MatchLabel,
    PairKey,
    PairLabel,
    Prediction,
)

__all__ = [
    "AlignmentDataset",
    "AlignmentFold",
    "AlignmentLink",
    "CrossVocabularyMapping",
    "Decision",
    "EntityRecord",
    "EvaluationDataset",
    "MappingEvidence",
    "MappingKind",
    "MappingRelation",
    "MappingReview",
    "MappingStatus",
    "MappingValidationReport",
    "MatchLabel",
    "OpenWorldAlignmentDataset",
    "PairKey",
    "PairLabel",
    "Prediction",
    "ReviewRole",
    "SchemaAssertion",
    "SemanticConstraint",
    "ValidatedMappingCatalog",
]
