"""Evaluation-boundary checks for label leakage and split integrity."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from foundry.evaluation.entity_resolution.protocols import EvaluationDataset


class LeakageError(ValueError):
    """Raised when labels or split assignments cross the evaluation boundary."""


@dataclass(frozen=True)
class LeakageReport:
    """Machine-readable outcome of leakage checks."""

    checked_records: int
    checked_labels: int
    checked_splits: tuple[str, ...]
    forbidden_fields: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize the validation result."""
        return {
            "checked_records": self.checked_records,
            "checked_labels": self.checked_labels,
            "checked_splits": list(self.checked_splits),
            "forbidden_fields": list(self.forbidden_fields),
        }


_FORBIDDEN_FIELDS = frozenset(
    {
        "gold_entity_id",
        "gold_cluster_id",
        "ground_truth",
        "ground_truth_id",
        "match_label",
        "pair_label",
        "truth",
    }
)


def _find_forbidden_fields(value: Mapping[str, Any], path: str = "") -> set[str]:
    """Recursively find reserved label fields in feature payloads."""
    found: set[str] = set()
    for key, child in value.items():
        field_path = f"{path}.{key}" if path else str(key)
        if str(key).casefold() in _FORBIDDEN_FIELDS:
            found.add(field_path)
        if isinstance(child, Mapping):
            found.update(_find_forbidden_fields(child, field_path))
    return found


def validate_no_leakage(dataset: EvaluationDataset) -> LeakageReport:
    """Reject label fields in features and clusters split across partitions."""
    forbidden = set()
    for record in dataset.records:
        forbidden.update(_find_forbidden_fields(record.attributes))
    if forbidden:
        raise LeakageError(f"gold-label fields found in record features: {sorted(forbidden)}")

    split_by_cluster: dict[str, set[str]] = defaultdict(set)
    for label in dataset.labels:
        cluster_left = dataset.gold_clusters[label.left_record_id]
        cluster_right = dataset.gold_clusters[label.right_record_id]
        split_by_cluster[cluster_left].add(label.split)
        split_by_cluster[cluster_right].add(label.split)
    leakage_policy = dataset.manifest.get("leakage_policy", {})
    allow_train_validation_overlap = (
        isinstance(leakage_policy, Mapping)
        and leakage_policy.get("allow_train_validation_entity_overlap") is True
    )
    crossed = {}
    for cluster, splits in split_by_cluster.items():
        if len(splits) <= 1:
            continue
        if allow_train_validation_overlap and splits <= {"train", "validation"}:
            continue
        crossed[cluster] = sorted(splits)
    if crossed:
        raise LeakageError(f"gold entities cross split boundaries: {crossed}")
    return LeakageReport(
        checked_records=len(dataset.records),
        checked_labels=len(dataset.labels),
        checked_splits=tuple(sorted({label.split for label in dataset.labels})),
        forbidden_fields=tuple(sorted(forbidden)),
    )
