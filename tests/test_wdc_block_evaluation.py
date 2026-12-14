"""Offline contract tests for the WDC Block loader and runner."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from foundry.evaluation.entity_resolution.datasets import load_named_dataset
from foundry.evaluation.entity_resolution.wdc_block import run_wdc_block_experiment


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_fixture(tmp_path: Path) -> tuple[Path, Path]:
    data_directory = tmp_path / "data"
    relative_root = Path("wdc-small")
    fixture_root = data_directory / relative_root
    fixture_root.mkdir(parents=True)
    table_header = "id,brand,title,description,price,cluster_id,pricecurrency,page_url\n"
    (fixture_root / "tableA.csv").write_text(
        table_header
        + "0,Acme,Blue Widget,compact product,10,1,USD,\n"
        + "1,Other,Red Tool,another product,20,2,USD,\n",
        encoding="utf-8",
    )
    (fixture_root / "tableB.csv").write_text(
        table_header
        + "0,Acme,Blue Widget,compact product,11,99,USD,\n"
        + "1,Different,Red Tool,another product,21,100,USD,\n",
        encoding="utf-8",
    )
    split_header = "ltable_id,rtable_id,label,cluster_id_left,cluster_id_right,pair_id\n"
    (fixture_root / "train.csv").write_text(
        split_header + "0,1,0,1,100,train-negative\n", encoding="utf-8"
    )
    (fixture_root / "valid.csv").write_text(
        split_header + "1,1,1,2,100,valid-positive\n", encoding="utf-8"
    )
    (fixture_root / "test.csv").write_text(
        split_header + "0,0,1,1,99,test-positive\n" + "1,0,0,2,99,test-negative\n",
        encoding="utf-8",
    )
    manifest_directory = tmp_path / "manifests"
    manifest_directory.mkdir()
    files = {
        f"{relative_root}/tableA.csv": _sha256(fixture_root / "tableA.csv"),
        f"{relative_root}/tableB.csv": _sha256(fixture_root / "tableB.csv"),
        f"{relative_root}/train.csv": _sha256(fixture_root / "train.csv"),
        f"{relative_root}/valid.csv": _sha256(fixture_root / "valid.csv"),
        f"{relative_root}/test.csv": _sha256(fixture_root / "test.csv"),
    }
    manifest = {
        "dataset": "wdc_block",
        "version": "fixture",
        "status": "integrated",
        "source": {"url": "https://example.invalid/wdc-block"},
        "license": {"id": "fixture"},
        "schema": {"records": "csv", "ground_truth": "pair labels"},
        "known_limitations": [],
        "loader": {
            "kind": "wdc_block",
            "tables": {"a": f"{relative_root}/tableA.csv", "b": f"{relative_root}/tableB.csv"},
            "split_files": {
                "train": f"{relative_root}/train.csv",
                "validation": f"{relative_root}/valid.csv",
                "test": f"{relative_root}/test.csv",
            },
            "files": files,
        },
    }
    manifest_path = manifest_directory / "wdc_block.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_directory, data_directory


def test_wdc_block_loader_keeps_source_cluster_ids_out_of_features(tmp_path: Path) -> None:
    manifest_directory, data_directory = _write_fixture(tmp_path)
    dataset = load_named_dataset(
        "wdc_block",
        manifest_directory=manifest_directory,
        data_directory=data_directory,
    )

    assert len(dataset.records) == 4
    assert len(dataset.labels_for_split("test")) == 2
    assert sum(label.label.value == "MATCH" for label in dataset.labels_for_split("test")) == 1
    assert "cluster_id" not in dataset.records[0].attributes
    assert dataset.manifest["observed_statistics"]["overlapping_labeled_pairs"] == 0


def test_wdc_block_runner_measures_full_cartesian_reduction(tmp_path: Path) -> None:
    manifest_directory, data_directory = _write_fixture(tmp_path)
    dataset = load_named_dataset(
        "wdc_block",
        manifest_directory=manifest_directory,
        data_directory=data_directory,
    )
    report = run_wdc_block_experiment(
        dataset,
        max_posting_size=10,
        max_candidates_per_source=1,
        bootstrap_resamples=100,
    )

    b2 = report["results"]["B2"]["candidate_generation"]
    assert report["protocol"]["candidate_set_is_full_cross_source_index"] is True
    assert b2["candidate_pairs"] <= 2
    assert b2["reduction_ratio"] >= 0.5
    assert report["results"]["O1"]["status"] == "not_identifiable"
