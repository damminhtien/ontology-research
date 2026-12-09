"""Analytical and regression tests for the ontology-aware ER framework."""

from __future__ import annotations

from pathlib import Path

import pytest

from foundry.evaluation.entity_resolution.clustering import build_clusters
from foundry.evaluation.entity_resolution.constraints import ConstraintEvidence, ConstraintSet
from foundry.evaluation.entity_resolution.datasets import (
    DatasetUnavailable,
    load_jsonl_dataset,
    load_named_dataset,
)
from foundry.evaluation.entity_resolution.metrics import (
    alignment_metrics,
    candidate_metrics,
    clustering_metrics,
    latency_metrics,
    pairwise_metrics,
)
from foundry.evaluation.entity_resolution.ontology_features import (
    AblationLevel,
    OntologyContext,
    active_features,
    compute_ontology_features,
)
from foundry.evaluation.entity_resolution.protocols import (
    Candidate,
    Decision,
    EntityRecord,
    EvaluationDataset,
    LabelSource,
    MatchLabel,
    PairLabel,
    Prediction,
)
from foundry.evaluation.entity_resolution.robustness import (
    ROBUSTNESS_SPECS,
    perturb_context,
    perturb_dataset,
)
from foundry.evaluation.entity_resolution.runner import EvaluationConfig, run_experiment
from foundry.evaluation.entity_resolution.validation import LeakageError, validate_no_leakage

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_MANIFEST = (
    REPO_ROOT / "benchmarks/entity_resolution/manifests/vehicle_reference_er_bench.json"
)


def _prediction(left: str, right: str, score: float, decision: Decision) -> Prediction:
    """Create a compact prediction for analytical metric tests."""
    return Prediction(left, right, score, decision, "test")


def test_pairwise_metrics_are_analytically_verifiable() -> None:
    """One true match and one false match produce the expected counts."""
    truth = {("a", "b"), ("c", "d")}
    predictions = (
        _prediction("a", "b", 0.9, Decision.MATCH),
        _prediction("a", "c", 0.8, Decision.MATCH),
        _prediction("c", "d", 0.7, Decision.REVIEW),
    )
    metrics = pairwise_metrics(
        predictions,
        truth,
        universe=(truth | {("a", "c"), ("e", "f")}),
    )
    assert metrics["true_positives"] == 1
    assert metrics["false_positives"] == 1
    assert metrics["false_negatives"] == 1
    assert metrics["precision"] == pytest.approx(0.5)
    assert metrics["recall"] == pytest.approx(0.5)
    assert metrics["f1"] == pytest.approx(0.5)


def test_pairwise_pr_curve_preserves_each_distinct_score_cutoff() -> None:
    """PR metrics remain exact while handling many distinct scores linearly."""
    predictions = tuple(
        _prediction(f"left-{index}", f"right-{index}", index / 1000, Decision.REVIEW)
        for index in range(1, 1000)
    )
    truth = {("left-999", "right-999")}
    metrics = pairwise_metrics(predictions, truth)
    assert len(metrics["pr_curve"]) == 999
    assert metrics["pr_curve"][-1]["predicted_positives"] == 999


def test_alignment_metrics_cover_hits_mrr_and_open_world_rejection() -> None:
    """Alignment metrics distinguish matched and intentionally unmatched nodes."""
    metrics = alignment_metrics(
        {"a": ("x", "y"), "b": (), "c": ("z",)},
        {"a": "y", "b": None, "c": "z"},
        hits_at=(1, 2),
    )
    assert metrics["hits_at"] == {"1": pytest.approx(0.5), "2": pytest.approx(1.0)}
    assert metrics["mean_reciprocal_rank"] == pytest.approx(0.75)
    assert metrics["open_world_precision"] == pytest.approx(0.5)
    assert metrics["open_world_recall"] == pytest.approx(0.5)
    assert metrics["unmatched_rejection_rate"] == pytest.approx(1.0)


def test_latency_metrics_interpolate_percentiles_in_milliseconds() -> None:
    """Latency summaries use deterministic interpolated p50/p95/p99 values."""
    metrics = latency_metrics((0.001, 0.002, 0.003, 0.004))
    assert metrics["sample_count"] == 4
    assert metrics["p50_ms"] == pytest.approx(2.5)
    assert metrics["p95_ms"] == pytest.approx(3.85)
    assert metrics["p99_ms"] == pytest.approx(3.97)


def test_candidate_recall_at_k_and_reduction_ratio() -> None:
    """Candidate metrics use deterministic score ordering and exact pair counts."""
    candidates = (
        Candidate("a", "x", 0.9, "test"),
        Candidate("a", "y", 0.8, "test"),
        Candidate("b", "z", 0.7, "test"),
    )
    metrics = candidate_metrics(
        candidates,
        {("a", "y"), ("b", "z")},
        left_record_ids=("a", "b"),
        right_record_ids=("x", "y", "z"),
        recall_at_k=(1, 2),
    )
    assert metrics["candidate_recall"] == pytest.approx(1.0)
    assert metrics["recall_at_1"] == pytest.approx(0.5)
    assert metrics["recall_at_2"] == pytest.approx(1.0)
    assert metrics["reduction_ratio"] == pytest.approx(0.5)


def test_candidate_reduction_uses_unique_pairs_for_same_side_comparisons() -> None:
    """Same-side candidate generation measures n choose 2, not n squared."""
    candidates = (Candidate("a", "b", 0.9, "test"),)
    metrics = candidate_metrics(
        candidates,
        {("a", "b")},
        left_record_ids=("a", "b", "c"),
        right_record_ids=("a", "b", "c"),
    )
    assert metrics["reduction_ratio"] == pytest.approx(1.0 - 1.0 / 3.0)


def test_constraint_aware_clustering_blocks_transitive_false_merge() -> None:
    """A cannot-link between endpoints must block an unsafe transitive union."""
    records = tuple(
        EntityRecord(record_id=value, source_id="test", entity_type="Vessel")
        for value in ("a", "b", "c")
    )
    predictions = (
        _prediction("a", "b", 0.9, Decision.MATCH),
        _prediction("b", "c", 0.8, Decision.MATCH),
    )
    constraints = ConstraintSet()
    constraints.add_cannot_link(
        ("a", "c"), ConstraintEvidence("manual:cannot-link", "distinct hulls", "reviewer")
    )
    clusters = build_clusters(records, predictions, constraints=constraints, constraint_aware=True)
    assert clusters["a"] == clusters["b"]
    assert clusters["b"] != clusters["c"]
    metrics = clustering_metrics(
        clusters,
        {"a": "one", "b": "one", "c": "two"},
        predictions=predictions,
        cannot_link_pairs=constraints.cannot_links,
    )
    assert metrics["cannot_link_violations"] == 0
    assert metrics["incorrect_pairwise_co_memberships_from_transitive_merges"] == 0


def test_missing_ontology_information_is_neutral_but_disjointness_is_hard() -> None:
    """Open-world missing facts do not become negative evidence."""
    vessel = EntityRecord("vessel", "a", "Vessel", ontology_types=("Vessel",))
    unknown = EntityRecord("unknown", "b", "Unknown", ontology_types=())
    aircraft = EntityRecord("aircraft", "c", "Aircraft", ontology_types=("Aircraft",))
    context = OntologyContext(
        disjoint_types=frozenset({frozenset(("Vessel", "Aircraft"))}),
        record_index={record.record_id: record for record in (vessel, unknown, aircraft)},
    )
    missing = compute_ontology_features(vessel, unknown, context)
    incompatible = compute_ontology_features(vessel, aircraft, context)
    assert missing["type_compatibility"] == pytest.approx(0.5)
    assert incompatible["type_compatibility"] == pytest.approx(0.0)
    assert incompatible["constraint_compatibility"] == pytest.approx(0.0)


def test_fixture_loader_verifies_checksums_and_label_sources() -> None:
    """The domain fixture keeps features, labels, and provenance separate."""
    dataset = load_jsonl_dataset(FIXTURE_MANIFEST)
    assert len(dataset.records) == 27
    assert {label.source for label in dataset.labels} == {
        LabelSource.GOLD,
        LabelSource.SYNTHETIC_ADVERSARIAL,
    }
    assert all("gold" not in record.attributes for record in dataset.records)
    report = validate_no_leakage(dataset)
    assert report.checked_labels == 17
    assert report.forbidden_fields == ()


def test_febrl4_named_loader_enforces_manifest_checksums(tmp_path: Path) -> None:
    """The integrated FEBRL4 path fails closed when pinned files differ."""
    manifest_directory = REPO_ROOT / "benchmarks/entity_resolution/manifests"
    with pytest.raises(DatasetUnavailable, match="FEBRL4 files are not available"):
        load_named_dataset(
            "febrl4", manifest_directory=manifest_directory, febrl4_directory=tmp_path
        )


def test_leakage_check_rejects_gold_feature_and_cross_split_cluster() -> None:
    """Both common forms of accidental test leakage fail closed."""
    record_a = EntityRecord("a", "s", "Vessel", attributes={"gold_entity_id": "truth"})
    record_b = EntityRecord("b", "s", "Vessel")
    with pytest.raises(LeakageError, match="gold-label"):
        validate_no_leakage(
            EvaluationDataset("leak", "1", (record_a, record_b), (), {"a": "one", "b": "two"})
        )
    labels = (
        PairLabel(
            "a",
            "b",
            MatchLabel.MATCH,
            LabelSource.GOLD,
            "train",
            "manual:1",
            "independent review",
        ),
        PairLabel(
            "b",
            "c",
            MatchLabel.NON_MATCH,
            LabelSource.GOLD,
            "validation",
            "manual:2",
            "independent review",
        ),
    )
    with pytest.raises(LeakageError, match="cross split"):
        validate_no_leakage(
            EvaluationDataset(
                "split",
                "1",
                tuple(EntityRecord(record_id, "s", "Vessel") for record_id in ("a", "b", "c")),
                labels,
                {"a": "one", "b": "one", "c": "one"},
            )
        )


def test_runner_is_deterministic_for_decisions_and_metrics() -> None:
    """Repeated runs preserve protocol results even when timings vary."""
    dataset = load_jsonl_dataset(FIXTURE_MANIFEST)
    config = EvaluationConfig(bootstrap_resamples=20)
    first = run_experiment(dataset, config=config, seeds=(42,))
    second = run_experiment(dataset, config=config, seeds=(42,))
    for method in first["results"]:
        first_run = first["results"][method]["runs"][0]
        second_run = second["results"][method]["runs"][0]
        assert first_run["threshold"] == second_run["threshold"]
        assert first_run["test"]["pairwise"] == second_run["test"]["pairwise"]
        assert first_run["test"]["clustering"] == second_run["test"]["clustering"]


def test_leave_one_out_reports_each_complete_configuration_component() -> None:
    """The complete O7 configuration exposes an explicit leave-one-out track."""
    dataset = load_jsonl_dataset(FIXTURE_MANIFEST)
    report = run_experiment(
        dataset,
        config=EvaluationConfig(include_leave_one_out=True, bootstrap_resamples=10),
        seeds=(42,),
    )
    expected = {f"O7-LOO-{feature}" for feature in active_features(AblationLevel.O7)}
    observed = {method for method in report["results"] if method.startswith("O7-LOO-")}
    assert observed == expected
    for method in sorted(observed):
        assert report["results"][method]["runs"][0]["excluded_ontology_features"] == [
            method.removeprefix("O7-LOO-")
        ]


def test_robustness_perturbations_preserve_independent_gold() -> None:
    """Robustness scenarios alter features or mappings, never benchmark truth."""
    dataset = load_jsonl_dataset(FIXTURE_MANIFEST)
    context = OntologyContext(record_index=dataset.record_index)
    for spec in ROBUSTNESS_SPECS:
        perturbed = perturb_dataset(dataset, spec.scenario_id, seed=42)
        assert perturbed.labels == dataset.labels
        assert perturbed.gold_clusters == dataset.gold_clusters
        assert validate_no_leakage(perturbed).forbidden_fields == ()
        assert perturb_context(context, spec.scenario_id, perturbed).record_index == (
            perturbed.record_index
        )
