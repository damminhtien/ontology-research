"""Reproducible conventional and ontology-ablation experiment runner."""

from __future__ import annotations

import hashlib
import importlib.metadata
import itertools
import json
import math
import os
import platform
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from foundry.evaluation.entity_resolution.baselines import (
    BASELINE_SPECS,
    generate_candidates,
)
from foundry.evaluation.entity_resolution.clustering import build_clusters
from foundry.evaluation.entity_resolution.constraints import (
    ConstraintEvidence,
    ConstraintSet,
)
from foundry.evaluation.entity_resolution.datasets import (
    load_named_dataset,
)
from foundry.evaluation.entity_resolution.identifiability import assess_identifiability
from foundry.evaluation.entity_resolution.mapping_context import build_ontology_context
from foundry.evaluation.entity_resolution.mappings import ValidatedMappingCatalog
from foundry.evaluation.entity_resolution.metrics import (
    candidate_metrics,
    clustering_metrics,
    pairwise_metrics,
    precision_coverage_curve,
)
from foundry.evaluation.entity_resolution.ontology_features import (
    AblationLevel,
    OntologyContext,
    active_features,
    compute_ontology_features,
    feature_matched_signal,
    is_hard_incompatibility,
    weighted_score,
)
from foundry.evaluation.entity_resolution.protocols import (
    Candidate,
    Decision,
    EntityRecord,
    EvaluationDataset,
    MatchLabel,
    PairKey,
    Prediction,
)
from foundry.evaluation.entity_resolution.statistical_tests import bootstrap_estimate
from foundry.evaluation.entity_resolution.validation import validate_no_leakage

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_MANIFEST_DIRECTORY = REPO_ROOT / "benchmarks" / "entity_resolution" / "manifests"
DEFAULT_FEBRL4_DIRECTORY = REPO_ROOT / "build" / "splink-evaluation" / "datasets"
DEFAULT_SEEDS = (42, 43, 44, 45, 46)
_LEVEL_INDEX = {level: index for index, level in enumerate(AblationLevel)}


@dataclass(frozen=True)
class EvaluationConfig:
    """Frozen protocol parameters shared by all controlled comparisons."""

    baseline_method: str = "B2"
    ontology_levels: tuple[AblationLevel, ...] = tuple(AblationLevel)
    precision_target: float = 0.95
    precision_targets: tuple[float, ...] = (0.95, 0.99, 0.999)
    max_candidate_pairs: int = 100_000
    max_exact_universe_pairs: int = 1_000_000
    bootstrap_resamples: int = 2_000
    include_leave_one_out: bool = False
    candidate_mode: str = "end_to_end"
    feature_matched_control: bool = False
    require_identifiability: bool = False

    def __post_init__(self) -> None:
        """Validate precision-first operating constraints."""
        if not 0.0 < self.precision_target <= 1.0:
            raise ValueError("precision_target must be in (0, 1]")
        if self.max_candidate_pairs < 1 or self.max_exact_universe_pairs < 1:
            raise ValueError("pair limits must be positive")
        if self.candidate_mode not in {"shared", "end_to_end"}:
            raise ValueError("candidate_mode must be shared or end_to_end")


def default_ontology_context(dataset: EvaluationDataset) -> OntologyContext:
    """Build the small explicit context used by the offline domain fixture."""
    disjoint_types = {
        frozenset(("Vessel", "Aircraft")),
        frozenset(("VehicleModel", "VehicleFamily")),
        frozenset(("Vessel", "VehicleModel")),
        frozenset(("Vessel", "VehicleFamily")),
        frozenset(("Aircraft", "VehicleModel")),
        frozenset(("Aircraft", "VehicleFamily")),
    }
    subclass_of = {
        "Vessel": ("Vehicle",),
        "Aircraft": ("Vehicle",),
        "VehicleModel": ("VehicleConcept",),
        "VehicleFamily": ("VehicleConcept",),
        "CivilianVessel": ("Vessel",),
        "AircraftModel": ("VehicleModel",),
    }
    property_domains = {"madeBy": ("Vessel", "Aircraft", "VehicleModel")}
    property_ranges = {"madeBy": ("Organization",)}
    return OntologyContext(
        subclass_of=subclass_of,
        concept_alignments={"Vessel": ("CivilianVessel",), "AircraftModel": ("VehicleModel",)},
        disjoint_types=frozenset(disjoint_types),
        property_domains=property_domains,
        property_ranges=property_ranges,
        record_index=dataset.record_index,
    )


def _git_sha() -> str:
    """Return the exact source revision or an explicit unknown marker."""
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _ontology_fingerprint() -> str:
    """Hash ontology and shape bytes used by the evaluation contract."""
    digest = hashlib.sha256()
    paths = sorted((*REPO_ROOT.glob("ontology/**/*.ttl"), *REPO_ROOT.glob("shapes/**/*.ttl")))
    for path in paths:
        digest.update(path.relative_to(REPO_ROOT).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _constraints_from_catalog(
    catalog: ValidatedMappingCatalog | None,
    record_ids: set[str] | None = None,
) -> ConstraintSet:
    """Build hard constraints only from independently evidenced catalog inputs."""
    result = ConstraintSet()
    if catalog is None:
        return result
    for constraint in catalog.semantic_constraints:
        if record_ids is not None and not set(constraint.pair) <= record_ids:
            continue
        result.add_cannot_link(
            constraint.pair,
            ConstraintEvidence(
                evidence_ref="|".join(constraint.evidence_refs),
                basis=constraint.basis,
                source=constraint.source,
            ),
        )
    return result


def _package_versions() -> dict[str, str]:
    """Collect installed versions without requiring optional evaluators."""
    versions = {"python": platform.python_version()}
    for name in ("rdflib", "pyshacl", "psutil", "splink", "duckdb"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "unavailable"
    return versions


def _environment() -> dict[str, Any]:
    """Capture software and hardware identifiers required for reproduction."""
    try:
        logical_cpus = os.cpu_count()
    except OSError:
        logical_cpus = None
    return {
        "software": _package_versions(),
        "hardware": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "logical_cpu_count": logical_cpus,
        },
        "python_executable": sys.executable,
    }


def _universe(
    record_ids: Sequence[str],
    labels: Iterable[object],
    candidates: Iterable[Candidate],
    max_exact_pairs: int,
    explicit_pairs: Iterable[PairKey] | None = None,
) -> tuple[set[tuple[str, str]], str]:
    """Choose an exact or bounded pair universe without unbounded memory use."""
    if explicit_pairs is not None:
        pairs = set(explicit_pairs)
        pairs.update(candidate.pair for candidate in candidates)
        pairs.update(label.pair for label in labels)
        return pairs, "official_pair_universe"
    possible = len(record_ids) * (len(record_ids) - 1) // 2
    if possible <= max_exact_pairs:
        return set(itertools.combinations(sorted(record_ids), 2)), "all_record_pairs"
    pairs = {candidate.pair for candidate in candidates}
    pairs.update(label.pair for label in labels)
    return pairs, "candidate_and_labeled_pairs"


def _pair_scope_options(
    dataset: EvaluationDataset,
    records: Sequence[EntityRecord],
    split: str,
) -> tuple[frozenset[PairKey] | None, bool, int | None]:
    """Return explicit candidate scope and its denominator for one split."""
    evaluation = dataset.manifest.get("evaluation", {})
    scope = evaluation.get("pair_scope") if isinstance(evaluation, Mapping) else None
    explicit_pairs = dataset.pairs_for_split(split)
    cross_source_only = scope == "cross_source"
    if explicit_pairs is not None:
        possible_pairs = len(explicit_pairs)
    elif cross_source_only:
        source_counts: dict[str, int] = {}
        for record in records:
            source_counts[record.source_id] = source_counts.get(record.source_id, 0) + 1
        possible_pairs = sum(
            source_counts[left] * source_counts[right]
            for left, right in itertools.combinations(sorted(source_counts), 2)
        )
    else:
        possible_pairs = None
    return explicit_pairs, cross_source_only, possible_pairs


def _predictions(
    candidates: Sequence[Candidate],
    threshold: float,
    records: Mapping[str, EntityRecord],
    *,
    constraints: ConstraintSet,
    ontology_context: OntologyContext,
    method_id: str,
    constraint_aware: bool,
) -> tuple[Prediction, ...]:
    """Convert candidates into explicit decisions with hard safeguards."""
    result = []
    for candidate in candidates:
        left = records[candidate.pair[0]]
        right = records[candidate.pair[1]]
        if constraint_aware and constraints.pair_incompatible(left, right):
            decision = Decision.CONFLICT
            reason = "explicit hard type or cannot-link constraint"
        elif constraint_aware and is_hard_incompatibility(left, right, ontology_context):
            decision = Decision.CONFLICT
            reason = "explicit disjoint entity types"
        elif candidate.score >= threshold:
            decision = Decision.MATCH
            reason = "score meets validation-locked threshold"
        else:
            decision = Decision.REVIEW
            reason = "score below validation-locked threshold"
        result.append(
            Prediction(
                candidate.left_record_id,
                candidate.right_record_id,
                candidate.score,
                decision,
                method_id,
                features=candidate.features,
                evidence=candidate.evidence,
                reason=reason,
            )
        )
    return tuple(result)


def _validation_threshold_curve(
    candidates: Sequence[Candidate],
    truth: set[tuple[str, str]],
    records: Mapping[str, EntityRecord],
    *,
    constraints: ConstraintSet,
    ontology_context: OntologyContext,
    constraint_aware: bool,
) -> tuple[tuple[float, float | None, float | None], ...]:
    """Build validation operating points in one sorted pass.

    Threshold tuning must not rescan every candidate for every distinct score.
    This keeps dense blocking bounded at O(n log n) while retaining every
    score-derived operating point and an explicit abstain-all point.
    """
    ordered = sorted(candidates, key=lambda item: (-item.score, item.pair))
    points: list[tuple[float, float | None, float | None]] = []
    true_positive = 0
    false_positive = 0
    index = 0
    while index < len(ordered):
        threshold = ordered[index].score
        while index < len(ordered) and ordered[index].score == threshold:
            candidate = ordered[index]
            left = records[candidate.pair[0]]
            right = records[candidate.pair[1]]
            blocked = constraint_aware and (
                constraints.pair_incompatible(left, right)
                or is_hard_incompatibility(left, right, ontology_context)
            )
            if not blocked:
                if candidate.pair in truth:
                    true_positive += 1
                else:
                    false_positive += 1
            index += 1
        predicted = true_positive + false_positive
        points.append(
            (
                threshold,
                true_positive / predicted if predicted else None,
                true_positive / len(truth) if truth else None,
            )
        )
    no_match_threshold = math.nextafter(
        max((item.score for item in ordered), default=0.0), math.inf
    )
    points.append((no_match_threshold, None, 0.0 if truth else None))
    return tuple(points)


def _tune_threshold(
    candidates: Sequence[Candidate],
    labels: Sequence[object],
    records: Mapping[str, EntityRecord],
    *,
    config: EvaluationConfig,
    constraints: ConstraintSet,
    ontology_context: OntologyContext,
    method_id: str,
    ontology_level: AblationLevel | None,
    explicit_pairs: Iterable[PairKey] | None = None,
) -> tuple[float, dict[str, Any], bool]:
    """Tune a threshold on validation only under a precision constraint."""
    truth = {label.pair for label in labels if label.label == MatchLabel.MATCH}
    universe, _ = _universe(
        tuple(records),
        labels,
        candidates,
        config.max_exact_universe_pairs,
        explicit_pairs=explicit_pairs,
    )
    constraint_aware = ontology_level in {AblationLevel.O6, AblationLevel.O7}
    operating_points = _validation_threshold_curve(
        candidates,
        truth,
        records,
        constraints=constraints,
        ontology_context=ontology_context,
        constraint_aware=constraint_aware,
    )
    eligible = [
        (threshold, precision, recall)
        for threshold, precision, recall in operating_points
        if precision is not None and precision >= config.precision_target
    ]
    if eligible:
        threshold, _, _ = max(
            eligible,
            key=lambda item: (
                item[2] if item[2] is not None else -1.0,
                item[1] if item[1] is not None else -1.0,
                item[0],
            ),
        )
        precision_feasible = True
    else:
        threshold, _, _ = max(
            operating_points,
            key=lambda item: (
                item[1] if item[1] is not None else -1.0,
                item[2] if item[2] is not None else -1.0,
                item[0],
            ),
        )
        precision_feasible = False
    predictions = _predictions(
        candidates,
        threshold,
        records,
        constraints=constraints,
        ontology_context=ontology_context,
        method_id=method_id,
        constraint_aware=constraint_aware,
    )
    metrics = pairwise_metrics(
        predictions, truth, universe=universe, precision_targets=config.precision_targets
    )
    return threshold, metrics, precision_feasible


def _score_ontology_candidate(
    candidate: Candidate,
    records: Mapping[str, EntityRecord],
    context: OntologyContext,
    level: AblationLevel,
    *,
    constraints: ConstraintSet,
    excluded_features: Sequence[str] = (),
) -> Candidate:
    """Add ontology features to a candidate without changing its record inputs."""
    left = records[candidate.pair[0]]
    right = records[candidate.pair[1]]
    features = compute_ontology_features(left, right, context, base_features=candidate.features)
    if candidate.pair in constraints.cannot_links:
        features["constraint_compatibility"] = 0.0
    score = weighted_score(features, level, excluded_features)
    evidence = (*candidate.evidence, *active_features(level, excluded_features))
    return Candidate(
        candidate.left_record_id,
        candidate.right_record_id,
        score,
        f"{level.value}+{candidate.method}",
        features=features,
        evidence=evidence,
    )


def _score_feature_matched_candidate(
    candidate: Candidate,
    records: Mapping[str, EntityRecord],
    context: OntologyContext,
) -> Candidate:
    """Score mapped inputs as ordinary structured features without reasoning."""
    left = records[candidate.pair[0]]
    right = records[candidate.pair[1]]
    signal = feature_matched_signal(left, right, context)
    score = max(0.0, min(1.0, 0.85 * candidate.score + 0.15 * signal))
    features = dict(candidate.features)
    features["feature_matched_semantic_signal"] = signal
    return Candidate(
        candidate.left_record_id,
        candidate.right_record_id,
        score,
        "FM0",
        features=features,
        evidence=(*candidate.evidence, "feature_matched_structured_inputs"),
    )


def _run_method(
    dataset: EvaluationDataset,
    *,
    method_id: str,
    seed: int,
    config: EvaluationConfig,
    ontology_context: OntologyContext,
    level: AblationLevel | None = None,
    excluded_features: Sequence[str] = (),
) -> dict[str, Any]:
    """Run one method over frozen validation/test splits."""
    del seed  # deterministic methods still record the fixed seed in the caller.
    validation_labels = dataset.labels_for_split("validation")
    test_labels = dataset.labels_for_split("test")
    validation_records = dataset.records_for_split("validation")
    test_records = dataset.records_for_split("test")
    validation_pair_universe, validation_cross_source, validation_possible_pairs = (
        _pair_scope_options(dataset, validation_records, "validation")
    )
    test_pair_universe, test_cross_source, test_possible_pairs = _pair_scope_options(
        dataset, test_records, "test"
    )
    record_index = dataset.record_index
    constraints = _constraints_from_catalog(dataset.mapping_catalog)
    constraints.disjoint_types.update(ontology_context.disjoint_types)
    feature_matched = method_id == "FM0"
    candidate_method = config.baseline_method if level is not None or feature_matched else method_id

    validation_start = time.perf_counter()
    validation_candidates = generate_candidates(
        dataset,
        method_id=candidate_method,
        record_ids=[record.record_id for record in validation_records],
        max_pairs=config.max_candidate_pairs,
        type_filter=config.candidate_mode == "end_to_end"
        and level is not None
        and level
        in {
            AblationLevel.O1,
            AblationLevel.O2,
            AblationLevel.O3,
            AblationLevel.O4,
            AblationLevel.O5,
            AblationLevel.O6,
            AblationLevel.O7,
        },
        ontology_context=ontology_context,
        allowed_pairs=validation_pair_universe,
        cross_source_only=validation_cross_source,
    )
    if feature_matched:
        validation_candidates = tuple(
            _score_feature_matched_candidate(candidate, record_index, ontology_context)
            for candidate in validation_candidates
        )
    elif level is not None:
        validation_candidates = tuple(
            _score_ontology_candidate(
                candidate,
                record_index,
                ontology_context,
                level,
                constraints=constraints,
                excluded_features=excluded_features,
            )
            for candidate in validation_candidates
        )
    validation_elapsed = time.perf_counter() - validation_start
    method_name = method_id if level is None else level.value
    if excluded_features:
        method_name = f"{method_name}-LOO-{'-'.join(excluded_features)}"
    threshold, validation_pairwise, precision_feasible = _tune_threshold(
        validation_candidates,
        validation_labels,
        {record.record_id: record for record in validation_records},
        config=config,
        constraints=constraints,
        ontology_context=ontology_context,
        method_id=method_name,
        ontology_level=level,
        explicit_pairs=validation_pair_universe,
    )
    test_start = time.perf_counter()
    test_candidates = generate_candidates(
        dataset,
        method_id=candidate_method,
        record_ids=[record.record_id for record in test_records],
        max_pairs=config.max_candidate_pairs,
        type_filter=config.candidate_mode == "end_to_end"
        and level is not None
        and level
        in {
            AblationLevel.O1,
            AblationLevel.O2,
            AblationLevel.O3,
            AblationLevel.O4,
            AblationLevel.O5,
            AblationLevel.O6,
            AblationLevel.O7,
        },
        ontology_context=ontology_context,
        allowed_pairs=test_pair_universe,
        cross_source_only=test_cross_source,
    )
    if feature_matched:
        test_candidates = tuple(
            _score_feature_matched_candidate(candidate, record_index, ontology_context)
            for candidate in test_candidates
        )
    elif level is not None:
        test_candidates = tuple(
            _score_ontology_candidate(
                candidate,
                record_index,
                ontology_context,
                level,
                constraints=constraints,
                excluded_features=excluded_features,
            )
            for candidate in test_candidates
        )
    test_elapsed = time.perf_counter() - test_start
    test_records_by_id = {record.record_id: record for record in test_records}
    test_constraints = ConstraintSet(
        disjoint_types=set(constraints.disjoint_types),
        cannot_links={
            pair: evidence
            for pair, evidence in constraints.cannot_links.items()
            if set(pair) <= set(test_records_by_id)
        },
    )
    predictions = _predictions(
        test_candidates,
        threshold,
        test_records_by_id,
        constraints=test_constraints,
        ontology_context=ontology_context,
        method_id=method_name,
        constraint_aware=level in {AblationLevel.O6, AblationLevel.O7},
    )
    truth = {label.pair for label in test_labels if label.label == MatchLabel.MATCH}
    universe, universe_policy = _universe(
        tuple(test_records_by_id),
        test_labels,
        test_candidates,
        config.max_exact_universe_pairs,
        explicit_pairs=test_pair_universe,
    )
    cluster_map = build_clusters(
        test_records,
        predictions,
        constraints=test_constraints,
        constraint_aware=level in {AblationLevel.O6, AblationLevel.O7},
    )
    test_metrics = pairwise_metrics(
        predictions,
        truth,
        universe=universe,
        precision_targets=config.precision_targets,
    )
    return {
        "method": method_name,
        "baseline_method": candidate_method,
        "ontology_level": level.value if level is not None else None,
        "feature_matched_control": feature_matched,
        "excluded_ontology_features": list(excluded_features),
        "active_ontology_features": (
            list(active_features(level, excluded_features)) if level is not None else []
        ),
        "threshold": threshold,
        "precision_constraint_satisfied_on_validation": precision_feasible,
        "validation": {
            "pairwise": validation_pairwise,
            "candidate": candidate_metrics(
                validation_candidates,
                {label.pair for label in validation_labels if label.label == MatchLabel.MATCH},
                left_record_ids=[record.record_id for record in validation_records],
                right_record_ids=[record.record_id for record in validation_records],
                possible_pair_count=validation_possible_pairs,
                elapsed_seconds=validation_elapsed,
            ),
        },
        "test": {
            "pairwise": test_metrics,
            "candidate": candidate_metrics(
                test_candidates,
                truth,
                left_record_ids=[record.record_id for record in test_records],
                right_record_ids=[record.record_id for record in test_records],
                possible_pair_count=test_possible_pairs,
                elapsed_seconds=test_elapsed,
            ),
            "clustering": clustering_metrics(
                cluster_map,
                {
                    record.record_id: dataset.gold_clusters[record.record_id]
                    for record in test_records
                },
                predictions=predictions,
                cannot_link_pairs=test_constraints.cannot_links,
            ),
            "precision_coverage": precision_coverage_curve(predictions, truth, universe=universe),
        },
        "universe_policy": universe_policy,
        "predictions": [
            {
                "pair": list(prediction.pair),
                "score": prediction.score,
                "decision": prediction.decision.value,
                "reason": prediction.reason,
                "evidence": list(prediction.evidence),
            }
            for prediction in predictions
        ],
    }


def _aggregate_seed_results(
    seed_results: Sequence[dict[str, Any]], config: EvaluationConfig
) -> dict[str, Any]:
    """Summarize primary test metrics over the fixed seed set."""
    metric_paths = {
        "precision": ("test", "pairwise", "precision"),
        "recall": ("test", "pairwise", "recall"),
        "f1": ("test", "pairwise", "f1"),
        "candidate_recall": ("test", "candidate", "candidate_recall"),
        "over_merge_rate": ("test", "clustering", "over_merge_rate"),
        "cannot_link_violations": ("test", "clustering", "cannot_link_violations"),
    }
    result: dict[str, Any] = {}
    for name, path in metric_paths.items():
        values = []
        for seed_result in seed_results:
            value: Any = seed_result
            for part in path:
                value = value[part]
            if value is not None:
                values.append(float(value))
        result[name] = bootstrap_estimate(
            values, seed=42, resamples=config.bootstrap_resamples
        ).to_dict()
    return result


def run_experiment(
    dataset: EvaluationDataset,
    *,
    config: EvaluationConfig | None = None,
    seeds: Sequence[int] = DEFAULT_SEEDS,
    ontology_context: OntologyContext | None = None,
) -> dict[str, Any]:
    """Run conventional and cumulative ontology ablations on one dataset."""
    resolved_config = config or EvaluationConfig()
    if not seeds:
        raise ValueError("at least one random seed is required")
    leakage = validate_no_leakage(dataset)
    catalog = dataset.mapping_catalog
    require_identifiability = resolved_config.require_identifiability or catalog is not None
    context = ontology_context or (
        build_ontology_context(dataset.record_index, catalog)
        if catalog is not None
        else default_ontology_context(dataset)
    )
    identifiability = assess_identifiability(dataset, context, catalog)
    methods = [spec.method_id for spec in BASELINE_SPECS if spec.status == "implemented"]
    methods.append("O0")
    if resolved_config.feature_matched_control and catalog is not None:
        methods.append("FM0")
    methods.extend(
        level.value for level in resolved_config.ontology_levels if level != AblationLevel.O0
    )
    results: dict[str, Any] = {}

    def run_configuration(
        method: str,
        level: AblationLevel | None,
        excluded_features: Sequence[str] = (),
    ) -> None:
        if level is not None and level != AblationLevel.O0 and require_identifiability:
            component_levels = tuple(AblationLevel)[1 : _LEVEL_INDEX[level] + 1]
            component_status = {item.level: item for item in identifiability.components}
            failing = [
                component_status[item.value].to_dict()
                for item in component_levels
                if not component_status[item.value].identifiable
            ]
            if failing:
                results[method] = {
                    "status": "not_identifiable",
                    "reason": "identifiability gate failed",
                    "components": failing,
                    "ontology_level": level.value,
                }
                return
        method_seed_results = [
            _run_method(
                dataset,
                method_id=method,
                seed=seed,
                config=resolved_config,
                ontology_context=context,
                level=level,
                excluded_features=excluded_features,
            )
            for seed in seeds
        ]
        results[method] = {
            "seeds": list(seeds),
            "runs": method_seed_results,
            "aggregate": _aggregate_seed_results(method_seed_results, resolved_config),
        }

    for method in methods:
        run_configuration(method, AblationLevel(method) if method.startswith("O") else None)
    if (
        resolved_config.include_leave_one_out
        and AblationLevel.O7 in resolved_config.ontology_levels
    ):
        for excluded in active_features(AblationLevel.O7):
            run_configuration(
                f"O7-LOO-{excluded}",
                AblationLevel.O7,
                (excluded,),
            )
    return {
        "report_version": 1,
        "metadata": {
            "git_commit_sha": _git_sha(),
            "ontology_contract_sha256": _ontology_fingerprint(),
            "dataset_manifest": dict(dataset.manifest),
            "environment": _environment(),
            "mapping_catalog_fingerprint": (catalog.fingerprint() if catalog is not None else None),
        },
        "protocol": {
            "precision_first": True,
            "precision_target_for_threshold_tuning": resolved_config.precision_target,
            "precision_targets_reported": list(resolved_config.precision_targets),
            "baseline_method": resolved_config.baseline_method,
            "max_candidate_pairs": resolved_config.max_candidate_pairs,
            "max_exact_universe_pairs": resolved_config.max_exact_universe_pairs,
            "bootstrap_resamples": resolved_config.bootstrap_resamples,
            "include_leave_one_out": resolved_config.include_leave_one_out,
            "candidate_mode": resolved_config.candidate_mode,
            "feature_matched_control": resolved_config.feature_matched_control,
            "require_identifiability": require_identifiability,
            "threshold_tuning": "validation only; maximize recall subject to target precision",
            "seeds": list(seeds),
            "ontology_levels": [level.value for level in resolved_config.ontology_levels],
            "ground_truth_not_in_features": True,
            "missing_ontology_information": "neutral under open-world assumption",
            "hard_constraints": "explicit disjointness or independently evidenced cannot-link only",
            "identical_candidate_set_matching_comparison": (
                "available through fixed candidate inputs; default end-to-end run "
                "measures generation too"
            ),
        },
        "dataset": {
            "name": dataset.name,
            "version": dataset.version,
            "record_count": len(dataset.records),
            "label_count": len(dataset.labels),
            "gold_cluster_count": len(set(dataset.gold_clusters.values())),
            "label_sources": sorted({label.source.value for label in dataset.labels}),
        },
        "leakage_check": leakage.to_dict(),
        "identifiability": identifiability.to_dict(),
        "results": results,
    }


def run_named_experiment(
    name: str,
    *,
    manifest_directory: Path = DEFAULT_MANIFEST_DIRECTORY,
    febrl4_directory: Path = DEFAULT_FEBRL4_DIRECTORY,
    data_directory: Path | None = None,
    config: EvaluationConfig | None = None,
    seeds: Sequence[int] = DEFAULT_SEEDS,
) -> dict[str, Any]:
    """Load one named benchmark and execute the common protocol."""
    dataset = load_named_dataset(
        name,
        manifest_directory=manifest_directory,
        febrl4_directory=febrl4_directory,
        data_directory=data_directory,
    )
    return run_experiment(dataset, config=config, seeds=seeds)


def run_named_robustness_experiments(
    name: str,
    *,
    manifest_directory: Path = DEFAULT_MANIFEST_DIRECTORY,
    febrl4_directory: Path = DEFAULT_FEBRL4_DIRECTORY,
    data_directory: Path | None = None,
    config: EvaluationConfig | None = None,
    seeds: Sequence[int] = DEFAULT_SEEDS,
) -> dict[str, Any]:
    """Load one benchmark and run the controlled robustness scenarios."""
    from foundry.evaluation.entity_resolution.robustness import run_robustness_experiments

    dataset = load_named_dataset(
        name,
        manifest_directory=manifest_directory,
        febrl4_directory=febrl4_directory,
        data_directory=data_directory,
    )
    context = default_ontology_context(dataset)
    return run_robustness_experiments(
        dataset,
        config=config or EvaluationConfig(),
        seeds=seeds,
        ontology_context=context,
    )


def _sample_curve(
    points: Sequence[Mapping[str, Any]], max_points: int
) -> tuple[dict[str, Any], ...]:
    """Keep deterministic evenly spaced curve points for compact reports."""
    if max_points < 2:
        raise ValueError("max_points must be at least 2")
    if len(points) <= max_points:
        return tuple(dict(point) for point in points)
    last_index = len(points) - 1
    denominator = max_points - 1
    indexes = [(index * last_index) // denominator for index in range(max_points)]
    return tuple(dict(points[index]) for index in indexes)


def _compact_curve(points: Sequence[Mapping[str, Any]], max_points: int) -> dict[str, Any]:
    """Summarize a dense curve without discarding its endpoints."""
    return {
        "point_count": len(points),
        "sampled_points": list(_sample_curve(points, max_points)),
    }


def _compact_run(run: Mapping[str, Any], max_curve_points: int) -> dict[str, Any]:
    """Remove per-pair payloads while retaining metrics and decision counts."""
    compact = {key: value for key, value in run.items() if key != "predictions"}
    for split in ("validation", "test"):
        section = dict(run[split])
        pairwise = dict(section["pairwise"])
        curve = pairwise.pop("pr_curve", None)
        if curve is not None:
            pairwise["pr_curve_summary"] = _compact_curve(curve, max_curve_points)
        section["pairwise"] = pairwise
        coverage = section.pop("precision_coverage", None)
        if coverage is not None:
            section["precision_coverage_summary"] = _compact_curve(coverage, max_curve_points)
        compact[split] = section

    predictions = tuple(run.get("predictions", ()))
    scores = [float(item["score"]) for item in predictions]
    compact["prediction_summary"] = {
        "prediction_count": len(predictions),
        "decision_counts": dict(
            sorted(Counter(str(item["decision"]) for item in predictions).items())
        ),
        "score_range": [min(scores), max(scores)] if scores else None,
    }
    return compact


def compact_report(report: Mapping[str, Any], *, max_curve_points: int = 101) -> dict[str, Any]:
    """Return a publication-sized report with bounded per-run serialization.

    The full in-memory report remains available to callers for plots and error
    analysis. Compact JSON omits repeated pair-level predictions and dense
    curves, retaining scalar metrics, deterministic curve samples, and decision
    counts for auditability.
    """
    compact = {key: value for key, value in report.items() if key != "results"}
    compact["serialization"] = {
        "kind": "compact",
        "max_curve_points": max_curve_points,
        "omitted": [
            "results.*.runs.*.predictions",
            "results.*.runs.*.(validation|test).pairwise.pr_curve",
            "results.*.runs.*.test.precision_coverage",
        ],
    }
    compact["results"] = {}
    for method, payload in report["results"].items():
        compact["results"][method] = {key: value for key, value in payload.items() if key != "runs"}
        compact["results"][method]["runs"] = [
            _compact_run(run, max_curve_points) for run in payload.get("runs", ())
        ]
    return compact


def write_json_report(report: Mapping[str, Any], output_path: Path) -> None:
    """Write a stable machine-readable JSON report."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
