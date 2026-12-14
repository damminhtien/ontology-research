"""Explicit hard constraints and open-world validation helpers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from foundry.evaluation.entity_resolution.protocols import EntityRecord, PairKey, canonical_pair


@dataclass(frozen=True)
class ConstraintEvidence:
    """Traceable evidence for a hard cannot-link constraint."""

    evidence_ref: str
    basis: str
    source: str

    def __post_init__(self) -> None:
        """Require an independently inspectable basis."""
        if not all(value.strip() for value in (self.evidence_ref, self.basis, self.source)):
            raise ValueError("constraint evidence requires reference, basis, and source")


@dataclass
class ConstraintSet:
    """Hard constraints used by candidate filtering and clustering.

    Missing ontology facts never create a constraint. Callers must provide
    explicit disjoint type assertions or independently verified cannot-links.
    """

    disjoint_types: set[frozenset[str]] = field(default_factory=set)
    cannot_links: dict[PairKey, ConstraintEvidence] = field(default_factory=dict)

    def add_disjoint_types(self, left_type: str, right_type: str) -> None:
        """Register a symmetric, explicitly justified type incompatibility."""
        if not left_type.strip() or not right_type.strip() or left_type == right_type:
            raise ValueError("disjoint types must be two distinct non-empty types")
        self.disjoint_types.add(frozenset((left_type, right_type)))

    def add_cannot_link(self, pair: PairKey, evidence: ConstraintEvidence) -> None:
        """Add a hard cannot-link and reject conflicting evidence for the pair."""
        normalized = canonical_pair(*pair)
        previous = self.cannot_links.get(normalized)
        if previous is not None and previous != evidence:
            raise ValueError(f"cannot-link already has different evidence: {normalized}")
        self.cannot_links[normalized] = evidence

    def type_incompatible(self, left: EntityRecord, right: EntityRecord) -> bool:
        """Return true only for an explicitly declared disjoint type pair."""
        return frozenset((left.entity_type, right.entity_type)) in self.disjoint_types

    def pair_incompatible(self, left: EntityRecord, right: EntityRecord) -> bool:
        """Return true for a hard type or independently evidenced cannot-link."""
        return (
            self.type_incompatible(left, right)
            or canonical_pair(left.record_id, right.record_id) in self.cannot_links
        )

    def violations(
        self,
        clusters: Mapping[str, str],
        records: Mapping[str, EntityRecord],
    ) -> tuple[PairKey, ...]:
        """List hard constraints violated by a final partition."""
        violations: set[PairKey] = set()
        for pair in self.cannot_links:
            if (
                pair[0] in clusters
                and pair[1] in clusters
                and clusters[pair[0]] == clusters[pair[1]]
            ):
                violations.add(pair)
        record_ids = sorted(records)
        for index, left_id in enumerate(record_ids):
            for right_id in record_ids[index + 1 :]:
                if clusters.get(left_id) != clusters.get(right_id):
                    continue
                if self.type_incompatible(records[left_id], records[right_id]):
                    violations.add(canonical_pair(left_id, right_id))
        return tuple(sorted(violations))


def constraints_from_labels(
    labels: Iterable[object],
    *,
    evidence_source: str = "benchmark-label",
) -> ConstraintSet:
    """Build hard constraints only from labels explicitly marked cannot-link."""
    result = ConstraintSet()
    for label in labels:
        if not getattr(label, "cannot_link", False):
            continue
        pair = label.pair
        result.add_cannot_link(
            pair,
            ConstraintEvidence(
                evidence_ref=str(label.evidence_ref),
                basis=str(label.rationale),
                source=evidence_source,
            ),
        )
    return result
