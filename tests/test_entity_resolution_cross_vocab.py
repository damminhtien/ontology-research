"""End-to-end tests for the identifiable cross-vocabulary fixture."""

from __future__ import annotations

from pathlib import Path

from foundry.evaluation.entity_resolution.datasets import load_named_dataset
from foundry.evaluation.entity_resolution.mapping_context import build_ontology_context
from foundry.evaluation.entity_resolution.ontology_features import compute_ontology_features
from foundry.evaluation.entity_resolution.runner import EvaluationConfig, run_experiment

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_DIRECTORY = ROOT / "benchmarks/entity_resolution/manifests"
DATASET_NAME = "vehicle_reference_cross_vocab_v1"


def _dataset():
    """Load the committed checksum-pinned fixture."""
    return load_named_dataset(DATASET_NAME, manifest_directory=MANIFEST_DIRECTORY)


def test_cross_vocabulary_fixture_passes_all_identifiability_gates() -> None:
    """Every O1-O7 component has independent observable contrasts."""
    dataset = _dataset()
    context = build_ontology_context(dataset.record_index, dataset.mapping_catalog)
    positive = dataset.record_index["entity-120-a"]
    counterpart = dataset.record_index["entity-120-b"]
    features = compute_ontology_features(positive, counterpart, context)
    assert features["taxonomic_similarity"] != 0.5
    assert features["domain_range_compatibility"] != 0.5
    assert features["relational_consistency"] != 0.5

    report = run_experiment(
        dataset,
        config=EvaluationConfig(
            bootstrap_resamples=10,
            candidate_mode="shared",
            feature_matched_control=True,
        ),
        seeds=(42,),
    )
    assert report["identifiability"]["status"] == "identifiable"
    for component in report["identifiability"]["components"]:
        assert component["class_contrast"] >= component["required_class_contrast"]
    for level in ("O1", "O2", "O3", "O4", "O5", "O6", "O7"):
        assert report["results"][level]["runs"]
        assert (
            report["results"][level]["runs"][0]["test"]["clustering"]["cannot_link_violations"] == 0
        )
    assert report["results"]["FM0"]["runs"][0]["feature_matched_control"] is True


def test_shared_candidate_mode_keeps_matching_candidates_identical() -> None:
    """Semantic scoring is compared on one frozen candidate set."""
    report = run_experiment(
        _dataset(),
        config=EvaluationConfig(bootstrap_resamples=10, candidate_mode="shared"),
        seeds=(42,),
    )
    o0_pairs = {tuple(item["pair"]) for item in report["results"]["O0"]["runs"][0]["predictions"]}
    o7_pairs = {tuple(item["pair"]) for item in report["results"]["O7"]["runs"][0]["predictions"]}
    assert o0_pairs == o7_pairs


def test_catalog_keeps_unresolved_mapping_out_of_runtime_context() -> None:
    """An unresolved source term must not be exposed as an accepted alignment."""
    dataset = _dataset()
    context = build_ontology_context(dataset.record_index, dataset.mapping_catalog)
    assert "unknown:vehicle" not in context.concept_alignments
    assert len(dataset.mapping_catalog.unresolved_mappings) == 1
