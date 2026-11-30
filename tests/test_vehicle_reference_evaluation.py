"""Controlled offline ablation checks for the vehicle reference pilot."""

from __future__ import annotations

from tools import evaluate_vehicle_reference as evaluation


def test_ablation_separates_source_lookup_resolution_and_reference_graph():
    stages = evaluation._evaluate_ablation(evaluation.build_ablation_graphs())

    assert stages["A"]["queries_passed"] == 3
    assert stages["B"]["per_query"]["VR-06"]["true_positive_rows"] == 1
    assert stages["C"]["queries_passed"] == 10
    assert stages["C"]["row_precision"] == 1.0
    assert stages["C"]["row_recall"] == 1.0


def test_row_metrics_preserve_duplicate_rows_as_multisets():
    metrics = evaluation._row_metrics([["expected"], ["expected"]], [["expected"], ["extra"]])

    assert metrics["true_positive_rows"] == 1
    assert metrics["false_positive_rows"] == 1
    assert metrics["false_negative_rows"] == 1
    assert metrics["precision"] == 0.5
    assert metrics["recall"] == 0.5


def test_pilot_marks_unadjudicated_precision_and_production_accuracy_unmeasured(tmp_path):
    report = evaluation.run_evaluation(
        output=tmp_path / "vehicle-reference-report.json",
        latency_records=1_000,
        latency_iterations=5,
    )

    assert report["fixture_metrics"]["crosswalk"]["precision"] is None
    assert report["fixture_metrics"]["provenance"]["asserted_rows"] == 7
    assert report["fixture_metrics"]["provenance"]["missing_evidence_locator_rows"] == 1
    assert report["idempotent_reingest"]["duplicate_logical_records"] == 0
    assert report["cq_regression"]["legacy_passed"] == 41
    assert report["cq_regression"]["vehicle_reference_passed"] == 10
    assert report["cq_regression"]["failed_ids"] == []
    assert report["production_metrics"]["global_type_classification_accuracy"] is None
    assert (tmp_path / "vehicle-reference-report.json").is_file()
