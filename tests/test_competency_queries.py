"""Regression harness for competency queries (Phase 0 contract).

Delegates execution to tools/cq_runner.py - the same runner the console
monitoring API uses - and asserts each query matches its ground truth.

This pins down ANSWER CORRECTNESS. Latency SLOs are measured separately once
the production read store exists (see requirements/performance_slo.md).
"""

from __future__ import annotations

import hashlib
import json

import cq_runner
import pytest
from conftest import QUERIES_DIR
from rdflib import Literal, URIRef
from rdflib.namespace import XSD


@pytest.fixture(scope="module")
def cq_graphs():
    return cq_runner.load_cq_graphs()


@pytest.mark.parametrize("spec", cq_runner.benchmark_specs(), ids=lambda spec: spec["id"])
def test_competency_query_matches_ground_truth(spec, cq_graphs):
    query_file = QUERIES_DIR / spec["query_file"]
    assert query_file.is_file(), f"missing query file {query_file}"

    result = cq_runner.run_query_spec(cq_graphs[cq_runner.cq_dataset(spec["id"])], spec)
    assert result["passed"], (
        f"{spec['id']} ({spec.get('group', '?')}): {result['error']}\n"
        f"actual rows: {result['actual_rows']}"
    )


def test_vehicle_reference_contract_has_ten_required_questions():
    questions = cq_runner.read_cq_contract()
    vehicle_questions = {
        question: group
        for question, (group, status) in questions.items()
        if question.startswith("VR-") and status == "Required"
    }

    assert vehicle_questions == {
        "VR-01": "Q1",
        "VR-02": "Q2",
        "VR-03": "Q2",
        "VR-04": "Q5",
        "VR-05": "Q2",
        "VR-06": "Q2",
        "VR-07": "Q4",
        "VR-08": "Q1",
        "VR-09": "Q1",
        "VR-10": "Q5",
    }
    assert len(cq_runner.benchmark_specs()) == 51


def test_vehicle_reference_fixture_isolated_from_legacy_graph(cq_graphs):
    ais_only = "urn:benchmark:vehicle:ais-only"

    ais_only_iri = URIRef(ais_only)
    assert (ais_only_iri, None, None) not in cq_graphs["legacy"]
    assert (ais_only_iri, None, None) in cq_graphs["vehicle_reference"]


def test_vehicle_reference_source_snapshots_match_manifest():
    fixture_dir = cq_runner.REPO_ROOT / "benchmarks" / "datasets" / "vehicle_reference"
    manifest = json.loads((fixture_dir / "sources.json").read_text(encoding="utf-8"))

    for filename, source in manifest["sources"].items():
        digest = hashlib.sha256((fixture_dir / filename).read_bytes()).hexdigest()
        assert digest == source["sha256"], filename

    openflights = manifest["sources"]["openflights.txt"]
    assert "ODbL-1.0" in openflights["license"]
    assert "DBCL-1.0" in openflights["license"]
    assert "Wikipedia" in openflights["upstream_notice"]


@pytest.mark.parametrize(
    ("lexical", "normalized"),
    [
        ("3575.0", "3575"),
        ("36.20", "36.2"),
        ("37.00", "37"),
        ("0.000", "0"),
        ("123456789012345678901234567890.0", "123456789012345678901234567890"),
    ],
)
def test_decimal_query_results_use_value_stable_lexical_form(lexical, normalized):
    value = Literal(lexical, datatype=XSD.decimal)

    assert cq_runner._normalize_cell(value) == normalized
