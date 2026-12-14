"""Deterministic, constraint-aware clustering for ER evaluation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from foundry.evaluation.entity_resolution.constraints import ConstraintSet
from foundry.evaluation.entity_resolution.protocols import Decision, EntityRecord, Prediction


class _UnionFind:
    """Small deterministic disjoint-set implementation for benchmark partitions."""

    def __init__(self, values: Iterable[str]) -> None:
        self.parent = {value: value for value in values}

    def find(self, value: str) -> str:
        """Return the current root with path compression."""
        parent = self.parent[value]
        if parent != value:
            self.parent[value] = self.find(parent)
        return self.parent[value]

    def union(self, left: str, right: str) -> None:
        """Join two roots using lexical ordering for deterministic output."""
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root == right_root:
            return
        root, child = sorted((left_root, right_root))
        self.parent[child] = root


def build_clusters(
    records: Iterable[EntityRecord],
    predictions: Iterable[Prediction],
    *,
    constraints: ConstraintSet | None = None,
    constraint_aware: bool = True,
) -> dict[str, str]:
    """Build a final partition from scored match edges without unsafe unions."""
    record_list = tuple(records)
    record_index = {record.record_id: record for record in record_list}
    union_find = _UnionFind(record_index)
    component_members = {record_id: {record_id} for record_id in record_index}
    component_types = {
        record_id: {record.entity_type} for record_id, record in record_index.items()
    }
    for prediction in sorted(
        (item for item in predictions if item.decision == Decision.MATCH),
        key=lambda item: (-item.score, item.pair),
    ):
        left, right = prediction.pair
        if left not in record_index or right not in record_index:
            continue
        if constraint_aware and constraints is not None:
            if constraints.pair_incompatible(record_index[left], record_index[right]):
                continue
            left_root = union_find.find(left)
            right_root = union_find.find(right)
            if left_root != right_root and not _components_compatible(
                component_members[left_root],
                component_members[right_root],
                component_types[left_root],
                component_types[right_root],
                constraints,
            ):
                continue
        union_find.union(left, right)
        if constraint_aware and constraints is not None and left_root != right_root:
            merged_root = union_find.find(left_root)
            removed_root = right_root if merged_root == left_root else left_root
            component_members[merged_root].update(component_members[removed_root])
            component_types[merged_root].update(component_types[removed_root])
            del component_members[removed_root]
            del component_types[removed_root]
    return {record_id: union_find.find(record_id) for record_id in sorted(record_index)}


def _components_compatible(
    left_members: set[str],
    right_members: set[str],
    left_types: set[str],
    right_types: set[str],
    constraints: ConstraintSet,
) -> bool:
    """Check a prospective union without rebuilding the full partition."""
    if any(
        frozenset((left_type, right_type)) in constraints.disjoint_types
        for left_type in left_types
        for right_type in right_types
    ):
        return False
    smaller, larger = (
        (left_members, right_members)
        if len(left_members) <= len(right_members)
        else (right_members, left_members)
    )
    for member in smaller:
        prohibited = {
            pair[1] if pair[0] == member else pair[0]
            for pair in constraints.cannot_links
            if member in pair
        }
        if prohibited & larger:
            return False
    return True


def cluster_memberships(clusters: Mapping[str, str]) -> dict[str, tuple[str, ...]]:
    """Invert a record-to-cluster map with stable member ordering."""
    members: dict[str, list[str]] = {}
    for record_id, cluster_id in clusters.items():
        members.setdefault(cluster_id, []).append(record_id)
    return {cluster: tuple(sorted(values)) for cluster, values in sorted(members.items())}
