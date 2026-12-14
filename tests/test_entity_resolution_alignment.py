"""Offline contract tests for graph-alignment benchmark evaluation."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import pytest

from foundry.evaluation.entity_resolution.alignment import (
    AlignmentDataset,
    AlignmentFold,
    parse_alignment_links,
    parse_openea_graph,
)
from foundry.evaluation.entity_resolution.alignment_runner import (
    run_alignment_experiment,
    write_alignment_csv,
    write_alignment_svg,
)
from foundry.evaluation.entity_resolution.datasets import (
    DatasetUnavailable,
    load_named_dataset,
)
from foundry.evaluation.entity_resolution.protocols import EntityRecord


def _write(path: Path, text: str) -> str:
    """Write a UTF-8 fixture and return its checksum."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _alignment_dataset() -> AlignmentDataset:
    """Build a small one-to-one alignment with a complete official fold."""
    left = tuple(
        EntityRecord(
            record_id=f"left-{index}",
            source_id="left",
            entity_type="KGEntity",
            attributes={
                "attribute_tokens": (token,),
                "relation_degree": index,
            },
        )
        for index, token in enumerate(("alpha", "bravo", "charlie"), start=1)
    )
    right = tuple(
        EntityRecord(
            record_id=f"right-{index}",
            source_id="right",
            entity_type="KGEntity",
            attributes={
                "attribute_tokens": (token,),
                "relation_degree": index,
            },
        )
        for index, token in enumerate(("alpha", "bravo", "charlie"), start=1)
    )
    links = tuple((f"left-{index}", f"right-{index}") for index in range(1, 4))
    return AlignmentDataset(
        name="fixture-alignment",
        version="v1",
        left_records=left,
        right_records=right,
        links=links,
        folds={
            1: AlignmentFold(
                fold=1,
                train_links=(links[0],),
                validation_links=(links[1],),
                test_links=(links[2],),
            )
        },
        manifest={"fixture": True},
    )


def test_alignment_contract_rejects_incomplete_or_non_bijective_folds() -> None:
    """Fold validation must fail closed before any metrics are computed."""
    dataset = _alignment_dataset()
    with pytest.raises(ValueError, match="does not cover all official"):
        AlignmentDataset(
            name=dataset.name,
            version=dataset.version,
            left_records=dataset.left_records,
            right_records=dataset.right_records,
            links=dataset.links,
            folds={
                1: AlignmentFold(
                    fold=1,
                    train_links=(dataset.links[0],),
                    validation_links=(),
                    test_links=(dataset.links[2],),
                )
            },
        )


def test_alignment_runner_reports_only_identifiable_methods(tmp_path: Path) -> None:
    """Unmapped ontology ablations must not be serialized as measured results."""
    report = run_alignment_experiment(
        _alignment_dataset(),
        methods=("B2", "B5", "O0", "O1"),
        top_k=2,
        max_posting_size=10,
        max_candidates_per_source=5,
        bootstrap_resamples=20,
    )

    assert report["results"]["B2"]["status"] == "executed"
    assert report["results"]["O0"]["status"] == "executed"
    assert report["results"]["O0"]["aggregate"]["hits_at_1"]["mean"] == 1.0
    assert report["results"]["O1"]["status"] == "not_identifiable"
    assert report["results"]["O1"]["aggregate"] == {}
    assert report["results"]["O1"]["folds"][0]["reason"]

    csv_path = tmp_path / "alignment.csv"
    svg_path = tmp_path / "alignment.svg"
    write_alignment_csv(report, csv_path)
    write_alignment_svg(report, svg_path)
    with csv_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert {row["method"] for row in rows} == {"B2", "B5", "O0"}
    assert "O1" not in svg_path.read_text(encoding="utf-8")


def test_openea_loader_verifies_files_and_parses_official_shape(tmp_path: Path) -> None:
    """The loader must consume extracted files only after checksum verification."""
    data = tmp_path / "data"
    files = {
        "attr_triples_1": 'left-1\tname\t"Alpha aircraft"\n',
        "attr_triples_2": 'right-1\tname\t"Alpha aircraft"\n',
        "rel_triples_1": "left-1\trelated\tleft-1\n",
        "rel_triples_2": "right-1\trelated\tright-1\n",
        "ent_links": "left-1\tright-1\n",
        "721_5fold/1/train_links": "\n",
        "721_5fold/1/valid_links": "\n",
        "721_5fold/1/test_links": "left-1\tright-1\n",
    }
    hashes = {name: _write(data / name, text) for name, text in files.items()}
    manifest_dir = tmp_path / "manifests"
    manifest_dir.mkdir()
    manifest = {
        "dataset": "fixture_openea",
        "version": "fixture-v1",
        "status": "integrated",
        "source": {"url": "https://example.invalid/openea"},
        "license": {"id": "test"},
        "schema": {"records": "test", "ground_truth": "test"},
        "known_limitations": [],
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
            "files": hashes,
        },
    }
    manifest_path = manifest_dir / "fixture_openea.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    dataset = load_named_dataset(
        "fixture_openea",
        manifest_directory=manifest_dir,
        data_directory=data,
    )
    assert dataset.name == "fixture_openea"
    assert len(dataset.left_records) == 1
    assert len(dataset.right_records) == 1
    assert dataset.split_links(1, "test") == (("left-1", "right-1"),)
    assert dataset.manifest["observed_statistics"]["alignment_links"] == 1

    _write(data / "attr_triples_1", 'left-1\tname\t"changed"\n')
    with pytest.raises(DatasetUnavailable, match="checksum mismatch"):
        load_named_dataset(
            "fixture_openea",
            manifest_directory=manifest_dir,
            data_directory=data,
        )


def test_openea_parsers_preserve_graph_and_link_boundaries(tmp_path: Path) -> None:
    """Graph parsing exposes attributes and relations without consuming links."""
    attributes = tmp_path / "attr"
    relations = tmp_path / "rel"
    links = tmp_path / "links"
    _write(attributes, 'left-1\tname\t"Alpha aircraft"\n')
    _write(relations, "left-1\trelated\tleft-2\n")
    _write(links, "left-1\tright-1\n")

    graph = parse_openea_graph(attributes, relations, source_id="left")
    assert {record.record_id for record in graph.records} == {"left-1", "left-2"}
    record = next(item for item in graph.records if item.record_id == "left-1")
    assert record.attributes["attribute_tokens"] == ("aircraft", "alpha")
    assert record.relationships["related"] == ("left-2",)
    assert parse_alignment_links(links) == (("left-1", "right-1"),)
