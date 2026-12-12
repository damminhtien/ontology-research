"""Pre-flight checks proving that ontology ablations have observable contrasts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from foundry.evaluation.entity_resolution.mappings import MappingRelation, ValidatedMappingCatalog
from foundry.evaluation.entity_resolution.ontology_features import (
    AblationLevel,
    OntologyContext,
    compute_ontology_features,
)
from foundry.evaluation.entity_resolution.protocols import EvaluationDataset, MatchLabel

_COMPONENTS = {
    AblationLevel.O1: "type_compatibility",
    AblationLevel.O2: "taxonomic_similarity",
    AblationLevel.O3: "domain_range_compatibility",
    AblationLevel.O4: "relational_consistency",
    AblationLevel.O5: "temporal_compatibility",
    AblationLevel.O6: "constraint_compatibility",
    AblationLevel.O7: "evidence_quality",
}


@dataclass(frozen=True)
class ComponentIdentifiability:
    """Coverage and contrast evidence for one cumulative ablation component."""

    level: str
    component: str
    test_cases: int
    positive_cases: int
    negative_cases: int
    non_neutral_cases: int
    accepted_mapping_count: int
    required_test_cases: int
    required_positive_cases: int
    required_negative_cases: int
    required_non_neutral_cases: int
    required_mapping_count: int
    positive_mean: float | None
    negative_mean: float | None
    class_contrast: float
    required_class_contrast: float
    identifiable: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize one component gate."""
        return {
            "level": self.level,
            "component": self.component,
            "test_cases": self.test_cases,
            "positive_cases": self.positive_cases,
            "negative_cases": self.negative_cases,
            "non_neutral_cases": self.non_neutral_cases,
            "accepted_mapping_count": self.accepted_mapping_count,
            "required_test_cases": self.required_test_cases,
            "required_positive_cases": self.required_positive_cases,
            "required_negative_cases": self.required_negative_cases,
            "required_non_neutral_cases": self.required_non_neutral_cases,
            "required_mapping_count": self.required_mapping_count,
            "positive_mean": self.positive_mean,
            "negative_mean": self.negative_mean,
            "class_contrast": self.class_contrast,
            "required_class_contrast": self.required_class_contrast,
            "identifiable": self.identifiable,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class IdentifiabilityReport:
    """Overall gate result used to fail closed before an O-level run."""

    status: str
    components: tuple[ComponentIdentifiability, ...]
    mapping_fingerprint: str | None

    @property
    def identifiable(self) -> bool:
        """Return whether every requested semantic component is observable."""
        return self.status == "identifiable"

    def to_dict(self) -> dict[str, Any]:
        """Serialize the complete gate report."""
        return {
            "status": self.status,
            "identifiable": self.identifiable,
            "mapping_fingerprint": self.mapping_fingerprint,
            "components": [component.to_dict() for component in self.components],
        }


def assess_identifiability(
    dataset: EvaluationDataset,
    context: OntologyContext,
    catalog: ValidatedMappingCatalog | None = None,
) -> IdentifiabilityReport:
    """Check that O1-O7 have independent positive, negative, and semantic contrasts."""
    requirements = _requirements(dataset.manifest)
    labels = dataset.labels_for_split("test")
    record_index = dataset.record_index
    constraint_pairs = (
        {constraint.pair for constraint in catalog.semantic_constraints} if catalog else set()
    )
    mapping_count = len(catalog.accepted_mappings) if catalog else 0
    components = []
    for level, component in _COMPONENTS.items():
        values: list[float] = []
        positive_values: list[float] = []
        negative_values: list[float] = []
        positives = 0
        negatives = 0
        for label in labels:
            features = compute_ontology_features(
                record_index[label.left_record_id],
                record_index[label.right_record_id],
                context,
            )
            value = float(features[component])
            if component == "constraint_compatibility" and label.pair in constraint_pairs:
                value = 0.0
            values.append(value)
            if label.label == MatchLabel.MATCH:
                positives += 1
                positive_values.append(value)
            else:
                negatives += 1
                negative_values.append(value)
        non_neutral = sum(value != 0.5 for value in values)
        positive_mean = sum(positive_values) / len(positive_values) if positive_values else None
        negative_mean = sum(negative_values) / len(negative_values) if negative_values else None
        class_contrast = (
            abs(positive_mean - negative_mean)
            if positive_mean is not None and negative_mean is not None
            else 0.0
        )
        requirement = requirements.get(component, {})
        required_test = int(requirement.get("test_cases", 1))
        required_positive = int(requirement.get("positive_cases", 1))
        required_negative = int(requirement.get("negative_cases", 1))
        required_non_neutral = int(requirement.get("non_neutral_cases", 1))
        required_mapping = int(requirement.get("accepted_mappings", 0))
        required_contrast = float(requirement.get("class_contrast", 0.0))
        reasons = []
        if len(values) < required_test:
            reasons.append(f"test_cases<{required_test}")
        if positives < required_positive:
            reasons.append(f"positive_cases<{required_positive}")
        if negatives < required_negative:
            reasons.append(f"negative_cases<{required_negative}")
        if non_neutral < required_non_neutral:
            reasons.append(f"non_neutral_cases<{required_non_neutral}")
        if mapping_count < required_mapping:
            reasons.append(f"accepted_mappings<{required_mapping}")
        if class_contrast < required_contrast:
            reasons.append(f"class_contrast<{required_contrast}")
        if level == AblationLevel.O2 and catalog and not _has_cross_vocabulary_pair(catalog):
            reasons.append("fewer_than_two_vocabulary_pairs")
        components.append(
            ComponentIdentifiability(
                level=level.value,
                component=component,
                test_cases=len(values),
                positive_cases=positives,
                negative_cases=negatives,
                non_neutral_cases=non_neutral,
                accepted_mapping_count=mapping_count,
                required_test_cases=required_test,
                required_positive_cases=required_positive,
                required_negative_cases=required_negative,
                required_non_neutral_cases=required_non_neutral,
                required_mapping_count=required_mapping,
                positive_mean=positive_mean,
                negative_mean=negative_mean,
                class_contrast=class_contrast,
                required_class_contrast=required_contrast,
                identifiable=not reasons,
                reasons=tuple(reasons),
            )
        )
    status = "identifiable" if all(item.identifiable for item in components) else "not_identifiable"
    return IdentifiabilityReport(
        status=status,
        components=tuple(components),
        mapping_fingerprint=catalog.fingerprint() if catalog else None,
    )


def _requirements(manifest: Mapping[str, Any]) -> Mapping[str, Any]:
    """Read benchmark-declared minimums or use conservative unit-test defaults."""
    value = manifest.get("identifiability", {})
    return value if isinstance(value, Mapping) else {}


def _has_cross_vocabulary_pair(catalog: ValidatedMappingCatalog) -> bool:
    """Require O2 to span more than one source/target vocabulary pair."""
    pairs = {
        (mapping.source_vocabulary, mapping.target_vocabulary)
        for mapping in catalog.accepted_mappings
        if mapping.relation
        in {
            MappingRelation.EQUIVALENT,
            MappingRelation.CLOSE,
            MappingRelation.BROADER,
            MappingRelation.NARROWER,
        }
    }
    return len(pairs) >= 2
