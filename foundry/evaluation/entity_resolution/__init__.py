"""Ontology-aware entity-resolution evaluation contracts and runners."""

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
    "Decision",
    "EntityRecord",
    "EvaluationDataset",
    "MatchLabel",
    "PairKey",
    "PairLabel",
    "Prediction",
]
