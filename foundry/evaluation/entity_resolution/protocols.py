"""Typed, leakage-safe contracts shared by entity-resolution experiments."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from foundry.evaluation.entity_resolution.mappings import ValidatedMappingCatalog

type PairKey = tuple[str, str]


class Decision(StrEnum):
    """Action emitted by an evaluator for one candidate pair."""

    MATCH = "MATCH"
    NON_MATCH = "NON_MATCH"
    REVIEW = "REVIEW"
    CONFLICT = "CONFLICT"


class MatchLabel(StrEnum):
    """Ground-truth label for a pair."""

    MATCH = "MATCH"
    NON_MATCH = "NON_MATCH"


class LabelSource(StrEnum):
    """How a pair label was established."""

    GOLD = "gold"
    SILVER = "silver"
    SYNTHETIC_ADVERSARIAL = "synthetic_adversarial"


def canonical_pair(left_record_id: str, right_record_id: str) -> PairKey:
    """Return a stable, direction-independent pair key."""
    if not left_record_id or not right_record_id:
        raise ValueError("pair records must have non-empty identifiers")
    if left_record_id == right_record_id:
        raise ValueError("a pair cannot contain the same record twice")
    return tuple(sorted((left_record_id, right_record_id)))


def _freeze_mapping(value: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """Copy a mapping at the contract boundary so callers cannot mutate it."""
    return MappingProxyType(dict(value or {}))


def _freeze_relationships(
    value: Mapping[str, Iterable[str]] | None,
) -> Mapping[str, tuple[str, ...]]:
    """Normalize relationship targets without imposing a closed-world model."""
    return MappingProxyType(
        {
            str(predicate): tuple(sorted({str(target) for target in targets if str(target)}))
            for predicate, targets in (value or {}).items()
        }
    )


@dataclass(frozen=True)
class EntityRecord:
    """One source record exposed to an evaluation method.

    Gold cluster identifiers are deliberately not a field on this object. They
    live in :class:`EvaluationDataset.gold_clusters`, which lets leakage checks
    reject accidental use of labels as model features.
    """

    record_id: str
    source_id: str
    entity_type: str
    attributes: Mapping[str, Any] = field(default_factory=dict)
    ontology_types: tuple[str, ...] = ()
    relationships: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    evidence_quality: float = 0.5

    def __post_init__(self) -> None:
        """Validate source input while keeping missing information neutral."""
        for field_name in ("record_id", "source_id", "entity_type"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string")
            object.__setattr__(self, field_name, value.strip())
        if not 0.0 <= self.evidence_quality <= 1.0:
            raise ValueError("evidence_quality must be in [0, 1]")
        if self.valid_from and self.valid_until and self.valid_from > self.valid_until:
            raise ValueError("valid_from must not be after valid_until")
        object.__setattr__(self, "attributes", _freeze_mapping(self.attributes))
        object.__setattr__(self, "ontology_types", tuple(sorted(set(self.ontology_types))))
        object.__setattr__(self, "relationships", _freeze_relationships(self.relationships))


@dataclass(frozen=True)
class PairLabel:
    """One independently sourced pair label."""

    left_record_id: str
    right_record_id: str
    label: MatchLabel
    source: LabelSource
    split: str
    evidence_ref: str
    rationale: str
    cannot_link: bool = False

    @property
    def pair(self) -> PairKey:
        """Return the canonical pair key."""
        return canonical_pair(self.left_record_id, self.right_record_id)

    def __post_init__(self) -> None:
        """Validate label provenance and split assignment."""
        canonical_pair(self.left_record_id, self.right_record_id)
        if not self.split.strip():
            raise ValueError("pair labels require a split")
        if not self.evidence_ref.strip():
            raise ValueError("pair labels require an evidence reference")
        if not self.rationale.strip():
            raise ValueError("pair labels require a rationale")
        if self.label != MatchLabel.NON_MATCH and self.cannot_link:
            raise ValueError("cannot_link is only valid for non-match labels")


@dataclass(frozen=True)
class Candidate:
    """A generated comparison candidate before a final decision."""

    left_record_id: str
    right_record_id: str
    score: float
    method: str
    features: Mapping[str, float] = field(default_factory=dict)
    evidence: tuple[str, ...] = ()

    @property
    def pair(self) -> PairKey:
        """Return the canonical pair key."""
        return canonical_pair(self.left_record_id, self.right_record_id)

    def __post_init__(self) -> None:
        """Keep scores and feature values bounded and deterministic."""
        if not 0.0 <= self.score <= 1.0:
            raise ValueError("candidate score must be in [0, 1]")
        if not self.method.strip():
            raise ValueError("candidate method must be non-empty")
        if any(not 0.0 <= value <= 1.0 for value in self.features.values()):
            raise ValueError("candidate features must be in [0, 1]")
        object.__setattr__(self, "features", _freeze_mapping(self.features))
        object.__setattr__(self, "evidence", tuple(sorted(set(self.evidence))))


@dataclass(frozen=True)
class Prediction:
    """A scored candidate with an explicit match/review/conflict outcome."""

    left_record_id: str
    right_record_id: str
    score: float
    decision: Decision
    method: str
    features: Mapping[str, float] = field(default_factory=dict)
    evidence: tuple[str, ...] = ()
    reason: str = ""

    @property
    def pair(self) -> PairKey:
        """Return the canonical pair key."""
        return canonical_pair(self.left_record_id, self.right_record_id)

    def __post_init__(self) -> None:
        """Validate the public prediction contract."""
        if not 0.0 <= self.score <= 1.0:
            raise ValueError("prediction score must be in [0, 1]")
        if not self.method.strip():
            raise ValueError("prediction method must be non-empty")
        object.__setattr__(self, "features", _freeze_mapping(self.features))
        object.__setattr__(self, "evidence", tuple(sorted(set(self.evidence))))


@dataclass(frozen=True)
class EvaluationDataset:
    """A benchmark dataset and its split-aware independent labels."""

    name: str
    version: str
    records: tuple[EntityRecord, ...]
    labels: tuple[PairLabel, ...]
    gold_clusters: Mapping[str, str]
    manifest: Mapping[str, Any] = field(default_factory=dict)
    pair_universe: Mapping[str, Iterable[PairKey]] = field(default_factory=dict)
    split_record_ids: Mapping[str, Iterable[str]] = field(default_factory=dict)
    mapping_catalog: ValidatedMappingCatalog | None = None

    def __post_init__(self) -> None:
        """Check record, label, and cluster references at load time."""
        if not self.name.strip() or not self.version.strip():
            raise ValueError("dataset name and version are required")
        record_ids = [record.record_id for record in self.records]
        if len(record_ids) != len(set(record_ids)):
            raise ValueError("dataset contains duplicate record identifiers")
        known = set(record_ids)
        seen_pairs: set[PairKey] = set()
        for label in self.labels:
            if label.left_record_id not in known or label.right_record_id not in known:
                raise ValueError(f"label references an unknown record: {label.pair}")
            if label.pair in seen_pairs:
                raise ValueError(f"duplicate pair label: {label.pair}")
            seen_pairs.add(label.pair)
        if set(self.gold_clusters) != known:
            missing = sorted(known - set(self.gold_clusters))
            extra = sorted(set(self.gold_clusters) - known)
            raise ValueError(f"gold cluster coverage mismatch; missing={missing}, extra={extra}")
        frozen_pair_universe: dict[str, frozenset[PairKey]] = {}
        for split, pairs in self.pair_universe.items():
            normalized_pairs = frozenset(canonical_pair(*pair) for pair in pairs)
            unknown_pairs = sorted(
                pair for pair in normalized_pairs if pair[0] not in known or pair[1] not in known
            )
            if unknown_pairs:
                raise ValueError(f"pair universe references unknown records: {unknown_pairs[:3]}")
            frozen_pair_universe[str(split)] = normalized_pairs
        frozen_split_record_ids: dict[str, frozenset[str]] = {}
        for split, record_ids in self.split_record_ids.items():
            normalized_ids = frozenset(str(record_id) for record_id in record_ids)
            unknown_ids = sorted(normalized_ids - known)
            if unknown_ids:
                raise ValueError(f"split references unknown records: {unknown_ids[:3]}")
            frozen_split_record_ids[str(split)] = normalized_ids
        object.__setattr__(self, "gold_clusters", MappingProxyType(dict(self.gold_clusters)))
        object.__setattr__(self, "manifest", _freeze_mapping(self.manifest))
        object.__setattr__(self, "pair_universe", MappingProxyType(frozen_pair_universe))
        object.__setattr__(self, "split_record_ids", MappingProxyType(frozen_split_record_ids))

    @property
    def record_index(self) -> Mapping[str, EntityRecord]:
        """Return a record lookup index."""
        return MappingProxyType({record.record_id: record for record in self.records})

    @property
    def truth_pairs(self) -> frozenset[PairKey]:
        """Return all positive labels across the dataset."""
        return frozenset(label.pair for label in self.labels if label.label == MatchLabel.MATCH)

    @property
    def cannot_link_pairs(self) -> frozenset[PairKey]:
        """Return independently verified hard cannot-link pairs."""
        return frozenset(label.pair for label in self.labels if label.cannot_link)

    def labels_for_split(self, split: str) -> tuple[PairLabel, ...]:
        """Return labels for one frozen split."""
        return tuple(label for label in self.labels if label.split == split)

    def records_for_split(self, split: str) -> tuple[EntityRecord, ...]:
        """Return records whose gold cluster participates in a split."""
        record_ids = set(self.split_record_ids.get(split, ()))
        if not record_ids:
            record_ids = {
                record_id
                for label in self.labels_for_split(split)
                for record_id in (label.left_record_id, label.right_record_id)
            }
        return tuple(record for record in self.records if record.record_id in record_ids)

    def pairs_for_split(self, split: str) -> frozenset[PairKey] | None:
        """Return an explicit pair universe when the benchmark supplies one."""
        pairs = self.pair_universe.get(split)
        return frozenset(pairs) if pairs is not None else None
