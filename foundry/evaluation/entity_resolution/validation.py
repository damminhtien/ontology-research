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
    checked_mappings: int = 0
    checked_mapping_evidence: int = 0
    mapping_forbidden_fields: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize the validation result."""
        return {
            "checked_records": self.checked_records,
            "checked_labels": self.checked_labels,
            "checked_splits": list(self.checked_splits),
            "forbidden_fields": list(self.forbidden_fields),
            "checked_mappings": self.checked_mappings,
            "checked_mapping_evidence": self.checked_mapping_evidence,
            "mapping_forbidden_fields": list(self.mapping_forbidden_fields),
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
    mapping_forbidden = _validate_mapping_boundary(dataset)
    return LeakageReport(
        checked_records=len(dataset.records),
        checked_labels=len(dataset.labels),
        checked_splits=tuple(sorted({label.split for label in dataset.labels})),
        forbidden_fields=tuple(sorted(forbidden)),
        checked_mappings=(len(dataset.mapping_catalog.mappings) if dataset.mapping_catalog else 0),
        checked_mapping_evidence=(
            len(dataset.mapping_catalog.evidence) if dataset.mapping_catalog else 0
        ),
        mapping_forbidden_fields=tuple(sorted(mapping_forbidden)),
    )


def _validate_mapping_boundary(dataset: EvaluationDataset) -> set[str]:
    """Reject mapping artifacts that reuse identity truth or test labels."""
    catalog = dataset.mapping_catalog
    if catalog is None:
        return set()
    forbidden: set[str] = set()
    label_evidence = {label.evidence_ref for label in dataset.labels}
    metadata = catalog.metadata
    if metadata.get("identity_links_used") is True:
        forbidden.add("mapping_catalog.identity_links_used")
    if metadata.get("derived_from_gold_labels") is True:
        forbidden.add("mapping_catalog.derived_from_gold_labels")
    for mapping in catalog.mappings:
        if mapping.mapping_id in label_evidence:
            forbidden.add(f"mapping.{mapping.mapping_id}.mapping_id")
        if any(reference in label_evidence for reference in mapping.evidence_refs):
            forbidden.add(f"mapping.{mapping.mapping_id}.evidence_refs")
    for evidence_id, evidence in catalog.evidence.items():
        marker = f"{evidence.source_url} {evidence.locator}".casefold()
        if any(token in marker for token in ("ent_links", "alignment_link", "gold_cluster")):
            forbidden.add(f"mapping_evidence.{evidence_id}.identity_source")
    for constraint in catalog.semantic_constraints:
        if constraint.source == "benchmark-label":
            forbidden.add(f"semantic_constraint.{constraint.pair}.source")
        if any(reference in label_evidence for reference in constraint.evidence_refs):
            forbidden.add(f"semantic_constraint.{constraint.pair}.evidence_refs")
        if constraint.left_record_id not in dataset.record_index:
            forbidden.add(f"semantic_constraint.{constraint.pair}.left_record_id")
        if constraint.right_record_id not in dataset.record_index:
            forbidden.add(f"semantic_constraint.{constraint.pair}.right_record_id")
    if forbidden:
        raise LeakageError(f"identity truth found in mapping inputs: {sorted(forbidden)}")
    return forbidden
