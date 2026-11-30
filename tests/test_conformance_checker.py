"""Regression tests for the cross-engine ontology conformance matrix."""

from __future__ import annotations

import sys
from pathlib import Path

import check_conformance
import cq_runner
import pytest
from check_conformance import (
    REPO_ROOT,
    _bad_fixture,
    _canonical_export_data,
    _interop_export_graph,
    _interop_negative_fixtures,
    _shacl_group_paths,
    _write_base_modules,
)
from pyshacl import validate
from rdflib import Graph


def test_write_base_modules_materializes_the_base_tree_not_only_head_modules(tmp_path, monkeypatch):
    repo_root = tmp_path / "repo"
    monkeypatch.setattr(check_conformance, "REPO_ROOT", repo_root)
    commands = []

    def fake_run(command, *, env=None):
        commands.append(command)
        if command[1] == "ls-tree":
            return "ontology/core/core.ttl\nontology/domain/removed.ttl\n"
        return "@prefix : <urn:baseline:> . :old a :Term ."

    monkeypatch.setattr(check_conformance, "_run", fake_run)
    destination = tmp_path / "baseline"

    paths = _write_base_modules(destination, "base-sha")

    assert {path.relative_to(destination).as_posix() for path in paths} == {
        "ontology/core/core.ttl",
        "ontology/domain/removed.ttl",
    }
    assert len(commands) == 3


def test_run_renders_pathlike_arguments_when_a_command_fails():
    with pytest.raises(RuntimeError, match="command failed") as error:
        check_conformance._run([Path(sys.executable), "-c", "raise SystemExit(2)"])

    assert sys.executable in str(error.value)


def test_conformance_matrix_covers_canonical_and_vehicle_reference_shapes():
    paths = _shacl_group_paths()
    assert {path.name for path in paths} == {
        "core_shapes.ttl",
        "identity_shapes.ttl",
        "domain_shapes.ttl",
        "assertion_shapes.ttl",
        "vehicle_reference_shapes.ttl",
    }
    assert (REPO_ROOT / "shapes" / "interop_shapes.ttl").is_file()
    assert all(_bad_fixture(path.name) for path in paths)


def test_vehicle_reference_cq_fixture_conforms_to_vehicle_shapes():
    data = cq_runner.load_benchmark_graph(data=cq_runner.vehicle_fixture_paths(REPO_ROOT))
    shapes = Graph().parse(REPO_ROOT / "shapes" / "vehicle_reference_shapes.ttl")

    conforms, _, report = validate(
        data_graph=data,
        shacl_graph=shapes,
        inference="none",
        advanced=True,
    )
    assert conforms, report


def test_interop_export_and_negative_fixtures_validate_with_pyshacl(tmp_path):
    data = _interop_export_graph(tmp_path)
    shapes = Graph().parse(REPO_ROOT / "shapes" / "interop_shapes.ttl")

    conforms, _, report = validate(
        data_graph=data,
        shacl_graph=shapes,
        inference="none",
        advanced=True,
    )
    assert conforms, report

    for fixture in _interop_negative_fixtures(data).values():
        conforms, _, _ = validate(
            data_graph=fixture,
            shacl_graph=shapes,
            inference="none",
            advanced=True,
        )
        assert not conforms


def test_canonical_export_conforms_to_the_canonical_shape_groups(tmp_path):
    data = _canonical_export_data(tmp_path)
    shapes = Graph()
    for shape_path in _shacl_group_paths():
        shapes.parse(shape_path)

    conforms, _, report = validate(
        data_graph=data,
        shacl_graph=shapes,
        inference="none",
        advanced=True,
    )
    assert conforms, report
