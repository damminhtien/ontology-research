"""Tests for validated cross-vocabulary evaluation mappings."""

from __future__ import annotations

import pytest

from foundry.evaluation.entity_resolution.mappings import (
    CrossVocabularyMapping,
    MappingEvidence,
    MappingKind,
    MappingRelation,
    MappingReview,
    MappingStatus,
    ReviewRole,
    SchemaAssertion,
    SemanticConstraint,
    ValidatedMappingCatalog,
)


def _evidence(evidence_id: str, side: str = "source") -> MappingEvidence:
    """Return deterministic evidence for one mapping test."""
    return MappingEvidence(
        evidence_id=evidence_id,
        side=side,
        source_id="fixture-source",
        source_version="v1",
        license_id="fixture",
        source_url="fixture://vocabulary/source",
        locator=evidence_id,
        retrieved_at="2026-12-10T00:00:00Z",
        content_sha256="0" * 64,
    )


def _catalog(
    *,
    status: MappingStatus = MappingStatus.ACCEPTED,
    relation: MappingRelation | None = MappingRelation.EQUIVALENT,
    reviews: tuple[MappingReview, ...] | None = None,
    metadata: dict | None = None,
    include_target_evidence: bool = True,
) -> ValidatedMappingCatalog:
    """Build a minimal two-review catalog."""
    mapping_evidence_refs = (
        ("evidence-1", "evidence-2") if include_target_evidence else ("evidence-1",)
    )
    mapping = CrossVocabularyMapping(
        mapping_id="mapping-1",
        kind=MappingKind.CONCEPT,
        source_vocabulary="source-vocab",
        source_term="source:one",
        target_vocabulary="target-vocab",
        target_term="target:one",
        relation=relation,
        validation_status=status,
        split="mapping_test",
        evidence_refs=mapping_evidence_refs,
        reviewer_refs=("review-1", "review-2"),
        rationale="independent definition review",
    )
    default_reviews = (
        MappingReview(
            review_id="review-1",
            mapping_id="mapping-1",
            reviewer_id="reviewer-a",
            role=ReviewRole.REVIEWER,
            decision=status,
            relation=relation,
            evidence_refs=("evidence-1",),
            rationale="source and target definitions agree",
        ),
        MappingReview(
            review_id="review-2",
            mapping_id="mapping-1",
            reviewer_id="reviewer-b",
            role=ReviewRole.REVIEWER,
            decision=status,
            relation=relation,
            evidence_refs=("evidence-1",),
            rationale="source and target definitions agree",
        ),
    )
    return ValidatedMappingCatalog(
        mappings=(mapping,),
        evidence=(
            {
                "evidence-1": _evidence("evidence-1"),
                "evidence-2": _evidence("evidence-2", "target"),
            }
            if include_target_evidence
            else {"evidence-1": _evidence("evidence-1")}
        ),
        reviews=reviews or default_reviews,
        schema_assertions=(
            SchemaAssertion(
                vocabulary="target-vocab",
                subject="target:one",
                relation="subClassOf",
                object_term="target:vehicle",
                evidence_refs=("evidence-1", "evidence-2"),
            ),
        ),
        metadata=metadata or {},
    )


def test_catalog_requires_two_independent_reviewers() -> None:
    """One reviewer cannot promote a mapping into the runtime catalog."""
    review = MappingReview(
        review_id="review-1",
        mapping_id="mapping-1",
        reviewer_id="reviewer-a",
        role=ReviewRole.REVIEWER,
        decision=MappingStatus.ACCEPTED,
        relation=MappingRelation.EQUIVALENT,
        evidence_refs=("evidence-1",),
        rationale="one review is insufficient",
    )
    with pytest.raises(ValueError, match="requires two reviewers"):
        _catalog(reviews=(review,))


def test_resolved_mapping_requires_source_and_target_evidence() -> None:
    """A resolved mapping must cite both vocabulary sides."""
    with pytest.raises(ValueError, match="source and target evidence"):
        _catalog(include_target_evidence=False)


def test_catalog_requires_arbitration_for_disagreement() -> None:
    """Disagreement remains unresolved until an arbitrator records a decision."""
    reviews = (
        MappingReview(
            review_id="review-1",
            mapping_id="mapping-1",
            reviewer_id="reviewer-a",
            role=ReviewRole.REVIEWER,
            decision=MappingStatus.ACCEPTED,
            relation=MappingRelation.EQUIVALENT,
            evidence_refs=("evidence-1",),
            rationale="accepted",
        ),
        MappingReview(
            review_id="review-2",
            mapping_id="mapping-1",
            reviewer_id="reviewer-b",
            role=ReviewRole.REVIEWER,
            decision=MappingStatus.REJECTED,
            relation=MappingRelation.DISJOINT,
            evidence_refs=("evidence-1",),
            rationale="rejected",
        ),
    )
    with pytest.raises(ValueError, match="unresolved reviewer disagreement"):
        _catalog(reviews=reviews)


def test_unresolved_mapping_is_not_runtime_evidence() -> None:
    """Unresolved mappings remain visible for audit but are excluded from features."""
    catalog = _catalog(status=MappingStatus.UNRESOLVED, relation=None)
    assert catalog.accepted_mappings == ()
    assert len(catalog.unresolved_mappings) == 1
    assert catalog.report().unresolved_count == 1


def test_catalog_fingerprint_is_deterministic() -> None:
    """The complete mapping artifact has a stable reproducibility fingerprint."""
    assert _catalog().fingerprint() == _catalog().fingerprint()


def test_identity_link_metadata_is_rejected_by_leakage_validator() -> None:
    """The catalog records that alignment links cannot be semantic evidence."""
    from foundry.evaluation.entity_resolution.protocols import (
        EntityRecord,
        EvaluationDataset,
        LabelSource,
        MatchLabel,
        PairLabel,
    )
    from foundry.evaluation.entity_resolution.validation import LeakageError, validate_no_leakage

    dataset = EvaluationDataset(
        name="mapping-leakage",
        version="v1",
        records=(
            EntityRecord("left", "source-a", "Thing"),
            EntityRecord("right", "source-b", "Thing"),
        ),
        labels=(
            PairLabel(
                "left",
                "right",
                MatchLabel.NON_MATCH,
                LabelSource.GOLD,
                "test",
                "gold-pair",
                "independent label",
            ),
        ),
        gold_clusters={"left": "a", "right": "b"},
        mapping_catalog=ValidatedMappingCatalog(
            mappings=_catalog().mappings,
            evidence=_catalog().evidence,
            reviews=_catalog().reviews,
            metadata={"identity_links_used": True},
        ),
    )
    with pytest.raises(LeakageError, match="identity truth"):
        validate_no_leakage(dataset)


def test_semantic_constraint_requires_independent_evidence() -> None:
    """Record-level hard constraints cannot be created without evidence."""
    with pytest.raises(ValueError, match="require evidence"):
        SemanticConstraint("left", "right", (), "type mismatch", "ontology")
