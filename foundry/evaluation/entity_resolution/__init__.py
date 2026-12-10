"""Ontology-aware entity-resolution evaluation contracts and runners."""

from foundry.evaluation.entity_resolution.alignment import (
    AlignmentDataset,
    AlignmentFold,
    AlignmentLink,
    OpenWorldAlignmentDataset,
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
    "Decision",
    "EntityRecord",
    "EvaluationDataset",
    "MatchLabel",
    "OpenWorldAlignmentDataset",
    "PairKey",
    "PairLabel",
    "Prediction",
]
