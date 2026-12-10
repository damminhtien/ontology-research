"""Offline contract tests for the DBP2.0 open-world alignment track."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from foundry.evaluation.entity_resolution.alignment import (
    AlignmentDataset,
    AlignmentFold,
    OpenWorldAlignmentDataset,
    parse_dbp2_graph,
)
from foundry.evaluation.entity_resolution.datasets import load_named_dataset
from foundry.evaluation.entity_resolution.dbp2_runner import run_dbp2_experiment


def _write(path: Path, text: str) -> str:
    """Write one fixture file and return its checksum."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Create a minimal DBP2.0-shaped setting with explicit unmatched truth."""
    data = tmp_path / "data"
    setting = data / "toy"
    files = {
        "rel_triples_1": "left-1\tp\tleft-2\nleft-2\tp\tleft-1\n",
        "rel_triples_2": "right-1\tq\tright-2\nright-2\tq\tright-1\n",
        "ent_links": "left-1\tright-1\nleft-2\tright-2\nleft-3\tright-3\n",
        "splits/train_links": "left-1\tright-1\n",
        "splits/valid_links": "left-2\tright-2\n",
        "splits/test_links": "left-3\tright-3\n",
        "splits/train_unlinked_ent1": "left-unlinked-train\n",
        "splits/train_unlinked_ent2": "right-unlinked-train\n",
        "splits/valid_unlinked_ent1": "left-unlinked-valid\n",
        "splits/valid_unlinked_ent2": "right-unlinked-valid\n",
        "splits/test_unlinked_ent1": "left-unlinked-test\n",
        "splits/test_unlinked_ent2": "right-unlinked-test\n",
    }
    hashes = {f"toy/{name}": _write(setting / name, text) for name, text in files.items()}
    manifest_directory = tmp_path / "manifests"
    manifest_directory.mkdir()
    manifest = {
        "dataset": "fixture_dbp2",
        "version": "fixture-v1",
        "status": "integrated",
        "source": {"url": "https://example.invalid/dbp2"},
        "license": {"id": "test"},
        "schema": {"records": "test", "ground_truth": "test"},
        "known_limitations": [],
        "loader": {
            "kind": "dbp2_alignment",
            "settings": {
                "toy": {
                    "rel_triples_1": "toy/rel_triples_1",
                    "rel_triples_2": "toy/rel_triples_2",
                    "ent_links": "toy/ent_links",
                    "split_directory": "toy/splits",
                }
            },
            "files": hashes,
        },
    }
    manifest_path = manifest_directory / "fixture_dbp2.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_directory, data


def test_dbp2_parser_excludes_relation_targets_from_features(tmp_path: Path) -> None:
    """Relation signatures are features, but graph targets are not leaked."""
    path = tmp_path / "relations"
    _write(path, "left-1\tpredicate\tleft-2\n")

    graph = parse_dbp2_graph(path, source_id="left", known_entities=("left-unlinked",))

    record = next(item for item in graph.records if item.record_id == "left-1")
    assert record.attributes["relation_degree"] == 1
    assert "predicate" in record.attributes["alignment_tokens"]
    assert record.relationships == {}
    assert {item.record_id for item in graph.records} == {
        "left-1",
        "left-2",
        "left-unlinked",
    }


def test_dbp2_loader_preserves_linked_and_unlinked_split_outcomes(tmp_path: Path) -> None:
    """Explicit dangling lists must remain separate from alignment links."""
    manifest_directory, data_directory = _write_fixture(tmp_path)

    dataset = load_named_dataset(
        "fixture_dbp2",
        manifest_directory=manifest_directory,
        data_directory=data_directory,
    )

    assert isinstance(dataset, OpenWorldAlignmentDataset)
    setting = dataset.settings["toy"]
    assert setting.split_outcomes(1, "test") == {
        "left-3": "right-3",
        "left-unlinked-test": None,
    }
    assert setting.split_outcomes(1, "test", direction="right_to_left") == {
        "right-3": "left-3",
        "right-unlinked-test": None,
    }


def test_alignment_contract_rejects_cross_split_unlinked_reuse(tmp_path: Path) -> None:
    """Unlinked truth must not cross a split boundary or change label later."""
    manifest_directory, data_directory = _write_fixture(tmp_path)
    dataset = load_named_dataset(
        "fixture_dbp2",
        manifest_directory=manifest_directory,
        data_directory=data_directory,
    )
    assert isinstance(dataset, OpenWorldAlignmentDataset)
    base = dataset.settings["toy"]
    with pytest.raises(ValueError, match="repeats entities across splits"):
        AlignmentFold(
            fold=1,
            train_links=base.folds[1].train_links,
            validation_links=base.folds[1].validation_links,
            test_links=base.folds[1].test_links,
            unlinked_left_by_split={
                "train": ("left-unlinked-train",),
                "test": ("left-unlinked-train",),
            },
        )

    with pytest.raises(ValueError, match="linked in one split and unlinked"):
        AlignmentDataset(
            name=base.name,
            version=base.version,
            left_records=base.left_records,
            right_records=base.right_records,
            links=base.links,
            folds={
                1: AlignmentFold(
                    fold=1,
                    train_links=base.folds[1].train_links,
                    validation_links=base.folds[1].validation_links,
                    test_links=base.folds[1].test_links,
                    unlinked_left_by_split={"train": ("left-2",)},
                )
            },
        )


def test_dbp2_runner_is_deterministic_and_does_not_measure_ontology_without_mapping(
    tmp_path: Path,
) -> None:
    """Open-world metrics are reproducible and semantic ablations fail closed."""
    manifest_directory, data_directory = _write_fixture(tmp_path)
    dataset = load_named_dataset(
        "fixture_dbp2",
        manifest_directory=manifest_directory,
        data_directory=data_directory,
    )
    assert isinstance(dataset, OpenWorldAlignmentDataset)

    first = run_dbp2_experiment(
        dataset,
        methods=("B2", "B5", "O0", "O1"),
        top_k=2,
        max_posting_size=10,
        max_candidates_per_source=3,
        bootstrap_resamples=20,
    )
    second = run_dbp2_experiment(
        dataset,
        methods=("B2", "B5", "O0", "O1"),
        top_k=2,
        max_posting_size=10,
        max_candidates_per_source=3,
        bootstrap_resamples=20,
    )

    assert first["protocol"]["unlinked_entities_in_features"] is False
    assert first["results"]["O1"]["status"] == "not_identifiable"
    assert first["results"]["O1"]["aggregate"] == {}
    assert first["results"]["B2"]["aggregate"] == second["results"]["B2"]["aggregate"]
    direction = first["results"]["B2"]["settings"]["toy"]["left_to_right"]
    assert direction["aggregate"]["unmatched_rejection_rate"]["mean"] == pytest.approx(0.0)
