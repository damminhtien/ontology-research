"""Analytical and regression tests for the ontology-aware ER framework."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest

from foundry.evaluation.entity_resolution.alignment import AlignmentDataset
from foundry.evaluation.entity_resolution.alignment_runner import run_alignment_experiment
from foundry.evaluation.entity_resolution.baselines import generate_candidates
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
    precision_coverage_curve,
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
from foundry.evaluation.entity_resolution.runner import (
    EvaluationConfig,
    compact_report,
    run_experiment,
)
from foundry.evaluation.entity_resolution.validation import LeakageError, validate_no_leakage

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_MANIFEST = (
    REPO_ROOT / "benchmarks/entity_resolution/manifests/vehicle_reference_er_bench.json"
)


def _sha256(path: Path) -> str:
    """Hash a temporary test data file using the production chunking contract."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json_lines(path: Path, rows: list[dict], *, compressed: bool = False) -> None:
    """Write a small test-only JSONL file in the format used by the loaders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(json.dumps(row) + "\n" for row in rows)
    if compressed:
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            handle.write(payload)
    else:
        path.write_text(payload, encoding="utf-8")


def _write_manifest(path: Path, payload: dict) -> None:
    """Write a complete temporary manifest accepted by the common reader."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "dataset": path.stem,
                "version": "test",
                "status": "integrated",
                "source": {"url": "https://example.invalid/test"},
                "license": {"id": "test"},
                "schema": {"records": "test"},
                "known_limitations": [],
                **payload,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def _write_openea_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Create a tiny OpenEA-shaped fixture with independent fold links."""
    data_directory = tmp_path / "openea"
    contents = {
        "attr_triples_1": ('a1\tp\t"Alpha"\na2\tp\t"Beta"\na3\tp\t"Gamma"\n'),
        "attr_triples_2": ('b1\tq\t"Alpha"\nb2\tq\t"Beta"\nb3\tq\t"Gamma"\n'),
        "rel_triples_1": "a1\trel\taux-a\n",
        "rel_triples_2": "b1\trel\taux-b\n",
        "ent_links": "a1\tb1\na2\tb2\na3\tb3\n",
        "721_5fold/1/train_links": "a1\tb1\n",
        "721_5fold/1/valid_links": "a2\tb2\n",
        "721_5fold/1/test_links": "a3\tb3\n",
    }
    file_hashes = {}
    for relative, content in contents.items():
        path = data_directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        file_hashes[relative] = _sha256(path)
    manifest_directory = tmp_path / "manifests"
    _write_manifest(
        manifest_directory / "openea_d_w_15k_v2.json",
        {
            "loader": {
                "kind": "openea_alignment",
                "paths": {
                    "attr_triples_1": "attr_triples_1",
                    "attr_triples_2": "attr_triples_2",
                    "rel_triples_1": "rel_triples_1",
                    "rel_triples_2": "rel_triples_2",
                    "ent_links": "ent_links",
                },
                "fold_directory": "721_5fold",
                "folds": [1],
                "files": file_hashes,
            }
        },
    )
    return manifest_directory, data_directory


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


def test_openea_loader_keeps_links_out_of_features_and_validates_folds(tmp_path: Path) -> None:
    """OpenEA graph features exclude official alignment links."""
    manifest_directory, data_directory = _write_openea_fixture(tmp_path)
    dataset = load_named_dataset(
        "openea_d_w_15k_v2",
        manifest_directory=manifest_directory,
        data_directory=data_directory,
    )
    assert isinstance(dataset, AlignmentDataset)
    assert len(dataset.left_records) == 4
    assert len(dataset.right_records) == 4
    assert len(dataset.links) == 3
    assert dataset.manifest["observed_statistics"]["folds"]["1"]["test"] == 1
    assert "alignment_links" not in dataset.left_records[0].attributes
    assert "b1" not in dataset.left_records[0].relationships.get("alignment", ())
    assert dataset.split_links(1, "test") == (("a3", "b3"),)


def test_openea_loader_fails_closed_on_checksum_change(tmp_path: Path) -> None:
    """The OpenEA manifest detects a changed extracted file."""
    manifest_directory, data_directory = _write_openea_fixture(tmp_path)
    (data_directory / "attr_triples_1").write_text('a1\tp\t"changed"\n', encoding="utf-8")
    with pytest.raises(DatasetUnavailable, match="checksum mismatch"):
        load_named_dataset(
            "openea_d_w_15k_v2",
            manifest_directory=manifest_directory,
            data_directory=data_directory,
        )


def test_openea_alignment_runner_is_deterministic_and_reports_ontology_status(
    tmp_path: Path,
) -> None:
    """The alignment track reuses a bounded candidate set deterministically."""
    manifest_directory, data_directory = _write_openea_fixture(tmp_path)
    dataset = load_named_dataset(
        "openea_d_w_15k_v2",
        manifest_directory=manifest_directory,
        data_directory=data_directory,
    )
    assert isinstance(dataset, AlignmentDataset)
    first = run_alignment_experiment(
        dataset,
        methods=("B2", "B5", "O0", "O7"),
        top_k=2,
        max_posting_size=10,
        max_candidates_per_source=3,
        bootstrap_resamples=20,
    )
    second = run_alignment_experiment(
        dataset,
        methods=("B2", "B5", "O0", "O7"),
        top_k=2,
        max_posting_size=10,
        max_candidates_per_source=3,
        bootstrap_resamples=20,
    )
    assert first["protocol"]["alignment_links_in_features"] is False
    assert "not_identifiable" in first["protocol"]["ontology_ablation_status"]
    assert first["results"]["B2"]["aggregate"] == second["results"]["B2"]["aggregate"]
    assert first["results"]["O7"]["status"] == "not_identifiable"
    assert first["results"]["O7"]["aggregate"] == {}
    assert first["results"]["O7"]["folds"][0]["reason"]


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


def test_wdc_loader_preserves_official_pair_universe_and_checksums(tmp_path: Path) -> None:
    """WDC uses sampled official pairs rather than an inferred all-pairs universe."""
    data_directory = tmp_path / "wdc"
    rows = {
        "train.json.gz": [
            {
                "id_left": 1,
                "id_right": 2,
                "title_left": "Alpha camera",
                "title_right": "Alpha camera",
                "description_left": None,
                "description_right": None,
                "brand_left": "A",
                "brand_right": "A",
                "price_left": "1",
                "price_right": "2",
                "priceCurrency_left": "USD",
                "priceCurrency_right": "USD",
                "cluster_id_left": 10,
                "cluster_id_right": 10,
                "pair_id": "1#2",
                "label": 1,
            }
        ],
        "validation.json.gz": [
            {
                "id_left": 3,
                "id_right": 4,
                "title_left": "Beta camera",
                "title_right": "Beta camera",
                "description_left": None,
                "description_right": None,
                "brand_left": "B",
                "brand_right": "B",
                "price_left": "1",
                "price_right": "2",
                "priceCurrency_left": "USD",
                "priceCurrency_right": "USD",
                "cluster_id_left": 10,
                "cluster_id_right": 10,
                "pair_id": "3#4",
                "label": 1,
            }
        ],
        "test.json.gz": [
            {
                "id_left": 5,
                "id_right": 6,
                "title_left": "Gamma camera",
                "title_right": "Delta camera",
                "description_left": None,
                "description_right": None,
                "brand_left": "C",
                "brand_right": "D",
                "price_left": "1",
                "price_right": "2",
                "priceCurrency_left": "USD",
                "priceCurrency_right": "USD",
                "cluster_id_left": 20,
                "cluster_id_right": 21,
                "pair_id": "5#6",
                "label": 0,
            }
        ],
    }
    file_hashes = {}
    for filename, file_rows in rows.items():
        path = data_directory / filename
        _write_json_lines(path, file_rows, compressed=True)
        file_hashes[filename] = _sha256(path)
    manifest_directory = tmp_path / "manifests"
    _write_manifest(
        manifest_directory / "wdc_products.json",
        {
            "evaluation": {"pair_scope": "official"},
            "leakage_policy": {"allow_train_validation_entity_overlap": True},
            "loader": {
                "kind": "wdc_products_pairwise",
                "require_test_entity_disjoint": True,
                "split_files": {
                    "train": "train.json.gz",
                    "validation": "validation.json.gz",
                    "test": "test.json.gz",
                },
                "files": file_hashes,
            },
        },
    )
    dataset = load_named_dataset(
        "wdc_products",
        manifest_directory=manifest_directory,
        data_directory=data_directory,
    )
    assert len(dataset.records) == 6
    assert dataset.pairs_for_split("test") == frozenset({("wdc-5", "wdc-6")})
    assert {label.source for label in dataset.labels} == {LabelSource.SILVER}
    assert validate_no_leakage(dataset).forbidden_fields == ()


def test_geographic_loader_records_singleton_overlap_without_leaking_gold(tmp_path: Path) -> None:
    """GeoSet normalization is deterministic and keeps cluster truth out of features."""
    data_directory = tmp_path / "geoset" / "geographicalSettelments"
    records = [
        {"id": 1, "data": {"label": "Alpha", "lat": 1.0, "lon": 1.0, "ontology": source}}
        for source in (
            "http://dbpedia.org/",
            "http://sws.geonames.org/",
            "http://rdf.freebase.com/",
            "http://data.nytimes.com/",
        )
    ]
    for index, record in enumerate(records, start=1):
        record["id"] = index
    clusters = [
        {"id": 0, "data": {"clusteredVertices": [1, 2, 3, 4]}},
        {"id": 1, "data": {"clusteredVertices": [1]}},
    ]
    _write_json_lines(data_directory / "settlements.json", records)
    _write_json_lines(data_directory / "combinedSettlements(PerfectMatch).json", clusters)
    (data_directory / "readMe.txt").write_text("test", encoding="utf-8")
    manifest_directory = tmp_path / "manifests"
    relative_files = {
        "geographicalSettelments/settlements.json": "settlements.json",
        "geographicalSettelments/combinedSettlements(PerfectMatch).json": (
            "combinedSettlements(PerfectMatch).json"
        ),
        "geographicalSettelments/readMe.txt": "readMe.txt",
    }
    _write_manifest(
        manifest_directory / "geographic_settlements.json",
        {
            "evaluation": {"pair_scope": "cross_source"},
            "loader": {
                "kind": "geographic_settlements",
                "records": "geographicalSettelments/settlements.json",
                "clusters": "geographicalSettelments/combinedSettlements(PerfectMatch).json",
                "files": {
                    relative: _sha256(data_directory / local)
                    for relative, local in relative_files.items()
                },
            },
        },
    )
    dataset = load_named_dataset(
        "geographic_settlements",
        manifest_directory=manifest_directory,
        data_directory=tmp_path / "geoset",
    )
    assert len(dataset.records) == 4
    assert len(dataset.labels) == 6
    assert dataset.manifest["observed_statistics"]["effective_cluster_count"] == 1
    assert dataset.manifest["observed_statistics"]["singleton_overlap_resolution_record_ids"] == [
        "geoset-1"
    ]
    assert validate_no_leakage(dataset).forbidden_fields == ()


def test_candidate_scope_and_precision_coverage_are_bounded() -> None:
    """Explicit pair/source scopes remain deterministic on dense candidate sets."""
    records = tuple(
        EntityRecord(record_id, source, "Settlement", attributes={"name": record_id})
        for record_id, source in (("a", "one"), ("b", "one"), ("c", "two"))
    )
    dataset = EvaluationDataset(
        "scope",
        "1",
        records,
        (),
        {"a": "1", "b": "1", "c": "2"},
        manifest={"evaluation": {"pair_scope": "cross_source"}},
        split_record_ids={"validation": ("a", "b", "c"), "test": ("a", "b", "c")},
    )
    candidates = generate_candidates(
        dataset,
        method_id="B2",
        record_ids=("a", "b", "c"),
        allowed_pairs={("a", "b"), ("a", "c")},
        cross_source_only=True,
    )
    assert {candidate.pair for candidate in candidates} == {("a", "c")}
    predictions = tuple(
        _prediction(f"left-{index}", f"right-{index}", 1.0 - index / 1000, Decision.REVIEW)
        for index in range(1, 1000)
    )
    curve = precision_coverage_curve(predictions, {("left-999", "right-999")})
    assert len(curve) == 999
    assert curve[-1]["accepted_pairs"] == 999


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


def test_compact_report_bounds_pair_payloads_and_preserves_metrics() -> None:
    """Publication reports omit dense payloads without changing aggregates."""
    dataset = load_jsonl_dataset(FIXTURE_MANIFEST)
    report = run_experiment(dataset, config=EvaluationConfig(bootstrap_resamples=10), seeds=(42,))
    compact = compact_report(report, max_curve_points=5)
    run = compact["results"]["O0"]["runs"][0]
    assert compact["serialization"]["kind"] == "compact"
    assert compact["results"]["O0"]["aggregate"] == report["results"]["O0"]["aggregate"]
    assert "predictions" not in run
    assert run["prediction_summary"]["prediction_count"] > 0
    assert run["test"]["pairwise"]["pr_curve_summary"]["point_count"] > 5
    assert len(run["test"]["pairwise"]["pr_curve_summary"]["sampled_points"]) == 5
    assert "precision_coverage" not in run["test"]
    assert len(run["test"]["precision_coverage_summary"]["sampled_points"]) == 5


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
