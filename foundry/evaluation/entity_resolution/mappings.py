"""Validated, provenance-bearing cross-vocabulary mappings for evaluation."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any


class MappingKind(StrEnum):
    """Kind of vocabulary term connected by a mapping."""

    CONCEPT = "concept"
    TYPE = "type"
    PROPERTY = "property"
    RELATION = "relation"


class MappingRelation(StrEnum):
    """Open-world semantic relation between two vocabulary terms."""

    EQUIVALENT = "equivalent"
    CLOSE = "close"
    BROADER = "broader"
    NARROWER = "narrower"
    RELATED = "related"
    DISJOINT = "disjoint"


class MappingStatus(StrEnum):
    """Adjudication state of one mapping candidate."""

    ACCEPTED = "accepted"
    REJECTED = "rejected"
    UNRESOLVED = "unresolved"


class ReviewRole(StrEnum):
    """Role held by a mapping reviewer."""

    REVIEWER = "reviewer"
    ARBITRATOR = "arbitrator"


@dataclass(frozen=True)
class MappingEvidence:
    """One independently inspectable evidence item for a mapping."""

    evidence_id: str
    side: str
    source_id: str
    source_version: str
    license_id: str
    source_url: str
    locator: str
    retrieved_at: str
    content_sha256: str

    def __post_init__(self) -> None:
        """Require reproducible source metadata without interpreting the claim."""
        for name in (
            "evidence_id",
            "side",
            "source_id",
            "source_version",
            "license_id",
            "source_url",
            "locator",
            "retrieved_at",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if self.side not in {"source", "target", "independent"}:
            raise ValueError("evidence side must be source, target, or independent")
        try:
            datetime.fromisoformat(self.retrieved_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("retrieved_at must be an ISO 8601 timestamp") from exc
        if len(self.content_sha256) != 64 or any(
            character not in "0123456789abcdef" for character in self.content_sha256.lower()
        ):
            raise ValueError("content_sha256 must be a hexadecimal SHA-256 digest")


@dataclass(frozen=True)
class MappingReview:
    """One blinded review decision for one mapping candidate."""

    review_id: str
    mapping_id: str
    reviewer_id: str
    role: ReviewRole
    decision: MappingStatus
    relation: MappingRelation | None
    evidence_refs: tuple[str, ...]
    rationale: str

    def __post_init__(self) -> None:
        """Reject incomplete review records before consensus is computed."""
        for name in ("review_id", "mapping_id", "reviewer_id", "rationale"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"{name} must be a non-empty string")
        if self.decision == MappingStatus.UNRESOLVED and self.relation is not None:
            raise ValueError("unresolved reviews must not declare a relation")
        if self.decision != MappingStatus.UNRESOLVED and self.relation is None:
            raise ValueError("resolved reviews require a relation")
        if not self.evidence_refs and self.decision != MappingStatus.UNRESOLVED:
            raise ValueError("resolved reviews require evidence references")
        object.__setattr__(self, "evidence_refs", tuple(sorted(set(self.evidence_refs))))


@dataclass(frozen=True)
class CrossVocabularyMapping:
    """A semantic mapping whose identity meaning is deliberately explicit."""

    mapping_id: str
    kind: MappingKind
    source_vocabulary: str
    source_term: str
    target_vocabulary: str
    target_term: str
    relation: MappingRelation | None
    validation_status: MappingStatus
    split: str
    evidence_refs: tuple[str, ...]
    reviewer_refs: tuple[str, ...]
    rationale: str

    def __post_init__(self) -> None:
        """Validate source-scoped terms and preserve the open-world status."""
        for name in (
            "mapping_id",
            "source_vocabulary",
            "source_term",
            "target_vocabulary",
            "target_term",
            "split",
            "rationale",
        ):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"{name} must be a non-empty string")
        if self.source_vocabulary == self.target_vocabulary:
            raise ValueError("cross-vocabulary mappings require distinct vocabularies")
        if self.validation_status == MappingStatus.UNRESOLVED and self.relation is not None:
            raise ValueError("unresolved mappings must not declare a relation")
        if self.validation_status != MappingStatus.UNRESOLVED and self.relation is None:
            raise ValueError("resolved mappings require a relation")
        object.__setattr__(self, "evidence_refs", tuple(sorted(set(self.evidence_refs))))
        object.__setattr__(self, "reviewer_refs", tuple(sorted(set(self.reviewer_refs))))


@dataclass(frozen=True)
class SemanticConstraint:
    """An independently evidenced record-level hard cannot-link."""

    left_record_id: str
    right_record_id: str
    evidence_refs: tuple[str, ...]
    basis: str
    source: str

    def __post_init__(self) -> None:
        """Validate a non-self constraint with inspectable evidence."""
        if not self.left_record_id.strip() or not self.right_record_id.strip():
            raise ValueError("semantic constraints require two record identifiers")
        if self.left_record_id == self.right_record_id:
            raise ValueError("semantic constraints cannot target one record")
        if not self.evidence_refs or not self.basis.strip() or not self.source.strip():
            raise ValueError("semantic constraints require evidence, basis, and source")
        object.__setattr__(self, "evidence_refs", tuple(sorted(set(self.evidence_refs))))

    @property
    def pair(self) -> tuple[str, str]:
        """Return a direction-independent record pair."""
        return tuple(sorted((self.left_record_id, self.right_record_id)))


@dataclass(frozen=True)
class SchemaAssertion:
    """A provenance-bearing taxonomy or property schema assertion."""

    vocabulary: str
    subject: str
    relation: str
    object_term: str
    evidence_refs: tuple[str, ...]

    def __post_init__(self) -> None:
        """Require source-scoped terms and inspectable evidence."""
        for name in ("vocabulary", "subject", "relation", "object_term"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not self.evidence_refs:
            raise ValueError("schema assertions require evidence references")
        object.__setattr__(self, "evidence_refs", tuple(sorted(set(self.evidence_refs))))


@dataclass(frozen=True)
class MappingValidationReport:
    """Machine-readable mapping and identifiability input summary."""

    mapping_count: int
    accepted_count: int
    rejected_count: int
    unresolved_count: int
    evidence_count: int
    review_count: int
    relation_counts: Mapping[str, int]
    coverage_by_pair: Mapping[str, int]

    def to_dict(self) -> dict[str, Any]:
        """Serialize the report without exposing mutable mappings."""
        return {
            "mapping_count": self.mapping_count,
            "accepted_count": self.accepted_count,
            "rejected_count": self.rejected_count,
            "unresolved_count": self.unresolved_count,
            "evidence_count": self.evidence_count,
            "review_count": self.review_count,
            "relation_counts": dict(self.relation_counts),
            "coverage_by_pair": dict(self.coverage_by_pair),
        }


@dataclass(frozen=True)
class ValidatedMappingCatalog:
    """Frozen mapping knowledge available to an isolated evaluation run."""

    mappings: tuple[CrossVocabularyMapping, ...] = ()
    evidence: Mapping[str, MappingEvidence] = field(default_factory=dict)
    reviews: tuple[MappingReview, ...] = ()
    schema_assertions: tuple[SchemaAssertion, ...] = ()
    semantic_constraints: tuple[SemanticConstraint, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Validate consensus, evidence references, and hard-constraint provenance."""
        mapping_ids = [mapping.mapping_id for mapping in self.mappings]
        if len(mapping_ids) != len(set(mapping_ids)):
            raise ValueError("mapping catalog contains duplicate mapping identifiers")
        evidence_map = dict(self.evidence)
        if len(evidence_map) != len(self.evidence):
            raise ValueError("mapping evidence identifiers must be unique")
        review_ids = [review.review_id for review in self.reviews]
        if len(review_ids) != len(set(review_ids)):
            raise ValueError("mapping reviews must have unique identifiers")
        reviews_by_mapping: dict[str, list[MappingReview]] = {}
        for review in self.reviews:
            if review.mapping_id not in set(mapping_ids):
                raise ValueError(f"review references unknown mapping: {review.mapping_id}")
            if any(reference not in evidence_map for reference in review.evidence_refs):
                raise ValueError(f"review references unknown evidence: {review.review_id}")
            reviews_by_mapping.setdefault(review.mapping_id, []).append(review)
        for mapping in self.mappings:
            if any(reference not in evidence_map for reference in mapping.evidence_refs):
                raise ValueError(f"mapping references unknown evidence: {mapping.mapping_id}")
            if mapping.validation_status != MappingStatus.UNRESOLVED and not mapping.evidence_refs:
                raise ValueError(f"resolved mapping requires evidence: {mapping.mapping_id}")
            if mapping.validation_status != MappingStatus.UNRESOLVED:
                sides = {evidence_map[reference].side for reference in mapping.evidence_refs}
                if not {"source", "target"}.issubset(sides):
                    raise ValueError(
                        "resolved mapping requires source and target evidence: "
                        f"{mapping.mapping_id}"
                    )
            _validate_consensus(mapping, reviews_by_mapping.get(mapping.mapping_id, ()))
        for assertion in self.schema_assertions:
            if any(reference not in evidence_map for reference in assertion.evidence_refs):
                raise ValueError(
                    f"schema assertion references unknown evidence: {assertion.subject}"
                )
        for constraint in self.semantic_constraints:
            if any(reference not in evidence_map for reference in constraint.evidence_refs):
                raise ValueError(f"constraint references unknown evidence: {constraint.pair}")
        object.__setattr__(self, "evidence", MappingProxyType(evidence_map))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    @property
    def accepted_mappings(self) -> tuple[CrossVocabularyMapping, ...]:
        """Return only validated mappings safe for semantic features."""
        return tuple(
            mapping
            for mapping in self.mappings
            if mapping.validation_status == MappingStatus.ACCEPTED
        )

    @property
    def rejected_mappings(self) -> tuple[CrossVocabularyMapping, ...]:
        """Return mappings explicitly rejected by adjudication."""
        return tuple(
            mapping
            for mapping in self.mappings
            if mapping.validation_status == MappingStatus.REJECTED
        )

    @property
    def unresolved_mappings(self) -> tuple[CrossVocabularyMapping, ...]:
        """Return mappings that must remain unknown to the resolver."""
        return tuple(
            mapping
            for mapping in self.mappings
            if mapping.validation_status == MappingStatus.UNRESOLVED
        )

    def report(self) -> MappingValidationReport:
        """Return deterministic coverage and review statistics."""
        relation_counts = Counter(
            mapping.relation.value
            for mapping in self.accepted_mappings
            if mapping.relation is not None
        )
        pair_counts = Counter(
            f"{mapping.source_vocabulary}->{mapping.target_vocabulary}"
            for mapping in self.accepted_mappings
        )
        return MappingValidationReport(
            mapping_count=len(self.mappings),
            accepted_count=len(self.accepted_mappings),
            rejected_count=len(self.rejected_mappings),
            unresolved_count=len(self.unresolved_mappings),
            evidence_count=len(self.evidence),
            review_count=len(self.reviews),
            relation_counts=MappingProxyType(dict(sorted(relation_counts.items()))),
            coverage_by_pair=MappingProxyType(dict(sorted(pair_counts.items()))),
        )

    def fingerprint(self) -> str:
        """Hash the complete frozen catalog, including rejected evidence."""
        payload = {
            "mappings": [_as_jsonable(item) for item in self.mappings],
            "evidence": [_as_jsonable(self.evidence[key]) for key in sorted(self.evidence)],
            "reviews": [_as_jsonable(item) for item in self.reviews],
            "schema_assertions": [_as_jsonable(item) for item in self.schema_assertions],
            "semantic_constraints": [_as_jsonable(item) for item in self.semantic_constraints],
            "metadata": dict(self.metadata),
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()


def _validate_consensus(
    mapping: CrossVocabularyMapping,
    reviews: tuple[MappingReview, ...] | list[MappingReview],
) -> None:
    """Require two independent reviewers and arbitration for disagreement."""
    if len({review.reviewer_id for review in reviews}) != len(reviews):
        raise ValueError(f"mapping has duplicate reviewer decisions: {mapping.mapping_id}")
    primary = [review for review in reviews if review.role == ReviewRole.REVIEWER]
    arbitration = [review for review in reviews if review.role == ReviewRole.ARBITRATOR]
    if len(primary) != 2 or len(arbitration) > 1:
        raise ValueError(f"mapping requires two reviewers: {mapping.mapping_id}")
    primary_votes = {(review.decision, review.relation) for review in primary}
    if len(primary_votes) == 1:
        decision, relation = next(iter(primary_votes))
    else:
        if len(arbitration) != 1:
            if mapping.validation_status != MappingStatus.UNRESOLVED:
                raise ValueError(f"unresolved reviewer disagreement: {mapping.mapping_id}")
            return
        decision, relation = arbitration[0].decision, arbitration[0].relation
    if mapping.validation_status != decision or mapping.relation != relation:
        raise ValueError(f"mapping status does not match review consensus: {mapping.mapping_id}")


def _as_jsonable(value: Any) -> Any:
    """Convert frozen enum/dataclass values into deterministic JSON primitives."""
    if isinstance(value, StrEnum):
        return value.value
    if hasattr(value, "__dataclass_fields__"):
        return {name: _as_jsonable(getattr(value, name)) for name in value.__dataclass_fields__}
    if isinstance(value, Mapping):
        return {str(key): _as_jsonable(item) for key, item in sorted(value.items())}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_as_jsonable(item) for item in value]
    return value
