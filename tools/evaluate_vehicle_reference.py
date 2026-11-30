#!/usr/bin/env python3
"""Run a controlled, offline ablation pilot for Vehicle Reference queries."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import statistics
import sys
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from rdflib import RDF, Graph, Namespace

REPO_ROOT = Path(__file__).resolve().parent.parent
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.provenance import normalize_source_id  # noqa: E402
from foundry.reference import (  # noqa: E402
    ReferenceConcept,
    ReferenceLabel,
    ReferenceSnapshot,
    ReferenceSnapshotInfo,
    read_reference_manifest,
    write_reference_snapshot,
)
from foundry.reference_query import MemoryReferenceReadModel  # noqa: E402
from tools import cq_runner  # noqa: E402

BENCHMARK = REPO_ROOT / "benchmarks" / "datasets" / "vehicle_reference"
EX = Namespace("urn:benchmark:vehicle:")
CORE = Namespace("https://damminhtien.github.io/ontology-research/ontology/core#")
IDENTITY = Namespace("https://damminhtien.github.io/ontology-research/ontology/middle/identity#")
ASSERTION = Namespace("https://damminhtien.github.io/ontology-research/ontology/middle/assertion#")
VEHICLE = Namespace("https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#")
SYNTHETIC_SOURCE = EX.synthetic


def _read_fixture() -> Graph:
    graph = Graph()
    graph.parse(BENCHMARK / "reference.ttl", format="turtle")
    return graph


def _source_records_graph(graph: Graph) -> Graph:
    """Keep pinned source records, dropping synthetic mutations and crosswalks."""
    synthetic_subjects = set(graph.subjects(CORE.hasSource, SYNTHETIC_SOURCE))
    synthetic_subjects.update(graph.subjects(EX.recordSource, SYNTHETIC_SOURCE))
    crosswalks = set(graph.subjects(RDF.type, VEHICLE.Crosswalk))
    result = Graph()
    for subject, predicate, obj in graph:
        if subject in synthetic_subjects or obj in synthetic_subjects:
            continue
        if subject in crosswalks:
            continue
        result.add((subject, predicate, obj))
    return result


def _resolution_graph(source_graph: Graph, full_graph: Graph) -> Graph:
    """Add source-backed candidate crosswalks to the exact-lookup baseline."""
    result = Graph()
    for triple in source_graph:
        result.add(triple)
    for crosswalk in full_graph.subjects(RDF.type, VEHICLE.Crosswalk):
        if (crosswalk, VEHICLE.fromSource, SYNTHETIC_SOURCE) in full_graph:
            continue
        status = next(full_graph.objects(crosswalk, VEHICLE.matchStatus), None)
        if status is None or str(status) != "candidate":
            continue
        for triple in full_graph.triples((crosswalk, None, None)):
            result.add(triple)
    return result


def build_ablation_graphs() -> dict[str, Graph]:
    """Return A raw-source, B plus candidate resolution, and C full fixture."""
    full_graph = _read_fixture()
    raw_graph = _source_records_graph(full_graph)
    return {
        "A": raw_graph,
        "B": _resolution_graph(raw_graph, full_graph),
        "C": full_graph,
    }


def _rows(spec: dict, graph: Graph) -> list[list]:
    query_text = (cq_runner.QUERIES_DIR / spec["query_file"]).read_text(encoding="utf-8")
    variables, rows = cq_runner.RDFLibQueryAdapter(graph).select(
        query_text, cq_runner._query_bindings(spec)
    )
    if variables != spec["variables"]:
        raise RuntimeError(f"{spec['id']} projected {variables}, expected {spec['variables']}")
    return rows


def _expected_rows(spec: dict) -> list[list]:
    return [
        [cell if cell is None or isinstance(cell, (bool, int)) else str(cell) for cell in row]
        for row in spec["rows"]
    ]


def _row_metrics(expected: list[list], actual: list[list]) -> dict:
    expected_counts = Counter(tuple(row) for row in expected)
    actual_counts = Counter(tuple(row) for row in actual)
    true_positive = sum((expected_counts & actual_counts).values())
    false_positive = sum(actual_counts.values()) - true_positive
    false_negative = sum(expected_counts.values()) - true_positive
    precision = (
        true_positive / (true_positive + false_positive) if true_positive + false_positive else None
    )
    recall = (
        true_positive / (true_positive + false_negative) if true_positive + false_negative else None
    )
    return {
        "true_positive_rows": true_positive,
        "false_positive_rows": false_positive,
        "false_negative_rows": false_negative,
        "precision": precision,
        "recall": recall,
        "expected_rows": sum(expected_counts.values()),
        "actual_rows": sum(actual_counts.values()),
        "exact_match": expected_counts == actual_counts,
    }


def _evaluate_ablation(graphs: dict[str, Graph]) -> dict:
    specs = [spec for spec in cq_runner.benchmark_specs() if spec["id"].startswith("VR-")]
    stages = {}
    for stage, graph in graphs.items():
        per_query = {}
        for spec in specs:
            actual = _rows(spec, graph)
            per_query[spec["id"]] = _row_metrics(_expected_rows(spec), actual)
        totals = {
            key: sum(result[key] for result in per_query.values())
            for key in (
                "true_positive_rows",
                "false_positive_rows",
                "false_negative_rows",
                "expected_rows",
                "actual_rows",
            )
        }
        predicted = totals["true_positive_rows"] + totals["false_positive_rows"]
        relevant = totals["true_positive_rows"] + totals["false_negative_rows"]
        stages[stage] = {
            "queries_passed": sum(item["exact_match"] for item in per_query.values()),
            "queries_total": len(per_query),
            **totals,
            "row_precision": totals["true_positive_rows"] / predicted if predicted else None,
            "row_recall": totals["true_positive_rows"] / relevant if relevant else None,
            "per_query": per_query,
        }
    return stages


def _count_complete_assertions(graph: Graph) -> dict:
    asserted = set(graph.subjects(ASSERTION.status, None))
    asserted = {
        item
        for item in asserted
        if any(str(status) == "asserted" for status in graph.objects(item, ASSERTION.status))
    }
    complete = 0
    missing_source = 0
    missing_locator = 0
    for item in asserted:
        has_source = bool(list(graph.objects(item, CORE.hasSource)))
        locators = [
            locator
            for evidence in graph.objects(item, ASSERTION.evidence)
            for locator in graph.objects(evidence, ASSERTION.locator)
            if str(locator).strip()
        ]
        missing_source += not has_source
        missing_locator += not bool(locators)
        complete += has_source and bool(locators)
    total = len(asserted)
    return {
        "asserted_rows": total,
        "complete_rows": complete,
        "missing_source_rows": missing_source,
        "missing_evidence_locator_rows": missing_locator,
        "completeness": complete / total if total else None,
        "scope": "all asserted RDF fixture rows, including synthetic mutations",
    }


def _fixture_resolution_metrics(graph: Graph, stage_c: dict) -> dict:
    candidate_count = sum(
        1
        for crosswalk in graph.subjects(RDF.type, VEHICLE.Crosswalk)
        if any(
            str(status) == "candidate" for status in graph.objects(crosswalk, VEHICLE.matchStatus)
        )
    )
    unresolved_crosswalk_count = sum(
        1
        for crosswalk in graph.subjects(RDF.type, VEHICLE.Crosswalk)
        if any(
            str(status) == "unresolved" for status in graph.objects(crosswalk, VEHICLE.matchStatus)
        )
    )
    resolution_records = set(graph.subjects(EX.resolutionStatus, None))
    unresolved_records = {
        item
        for item in resolution_records
        if any(str(status) == "unresolved" for status in graph.objects(item, EX.resolutionStatus))
    }
    conflict = stage_c["C"]["per_query"]["VR-10"]
    crosswalk = stage_c["C"]["per_query"]["VR-06"]
    return {
        "exact_classification_lookup_cases": {
            "correct": stage_c["C"]["per_query"]["VR-01"]["true_positive_rows"],
            "total": stage_c["C"]["per_query"]["VR-01"]["expected_rows"],
            "accuracy": stage_c["C"]["per_query"]["VR-01"]["recall"],
            "scope": (
                "four exact scheme/code CQ cases, including unknown and wrong-scheme negatives"
            ),
        },
        "crosswalk": {
            "candidate_count": candidate_count,
            "unresolved_crosswalk_count": unresolved_crosswalk_count,
            "fixture_query_rows_retrieved": crosswalk["actual_rows"],
            "fixture_query_rows_expected": crosswalk["expected_rows"],
            "precision": None,
            "coverage": None,
            "not_estimable_reason": (
                "the fixture has no independently adjudicated crosswalk truth labels; candidate "
                "status is a review state, not an accepted mapping"
            ),
        },
        "unresolved": {
            "unresolved_records": len(unresolved_records),
            "resolution_status_records": len(resolution_records),
            "rate": len(unresolved_records) / len(resolution_records)
            if resolution_records
            else None,
            "scope": "two synthetic resolution-control records in the CQ fixture",
        },
        "provenance": _count_complete_assertions(graph),
        "contradictions": {
            "detected_fixture_pairs": conflict["true_positive_rows"],
            "expected_fixture_pairs": conflict["expected_rows"],
            "precision": conflict["precision"],
            "recall": conflict["recall"],
            "scope": (
                "synthetic conflict mutations plus one pinned source claim; not production labels"
            ),
        },
    }


def _measure_idempotent_reingest() -> dict:
    source_id = normalize_source_id("vehicle-reference-evaluation")
    concept = ReferenceConcept(
        source_record_key="vehicle-reference-evaluation:sample-1",
        source_id=source_id,
        source_version="evaluation-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at="2026-11-24T00:00:00Z",
        concept_id="urn:vehicle-reference-evaluation:sample-1",
        scheme_id="urn:vehicle-reference-evaluation:scheme",
        code="sample-1",
        labels=(ReferenceLabel("en", "Evaluation sample"),),
    )
    with tempfile.TemporaryDirectory(prefix="vehicle-reference-eval-") as directory:
        first = write_reference_snapshot([concept], root=Path(directory))
        replay = write_reference_snapshot([concept], root=Path(directory))
        manifest = read_reference_manifest(Path(directory), source_id)
        snapshots = manifest["snapshots"]
        return {
            "logical_records": first.rows["concepts"],
            "snapshot_count_after_replay": len(snapshots),
            "same_snapshot_id": first.id == replay.id,
            "replay_created_snapshot": replay.created,
            "duplicate_logical_records": 0
            if first.id == replay.id and len(snapshots) == 1
            else None,
            "scope": "one normalized record, repeated through the snapshot writer",
        }


def _measure_memory_lookup(record_count: int, iterations: int) -> dict:
    if record_count < 1 or iterations < 3:
        raise ValueError("lookup benchmark requires at least one record and three iterations")
    source_id = normalize_source_id("vehicle-reference-scale-pilot")
    scheme_id = "urn:vehicle-reference-scale:scheme"
    concepts = tuple(
        ReferenceConcept(
            source_record_key=f"vehicle-reference-scale:{index}",
            source_id=source_id,
            source_version="synthetic-scale-v1",
            license_id="CC0-1.0",
            license_url=None,
            retrieved_at="2026-11-24T00:00:00Z",
            concept_id=f"urn:vehicle-reference-scale:concept:{index}",
            scheme_id=scheme_id,
            code=f"{index:09d}",
        )
        for index in range(record_count)
    )
    info = ReferenceSnapshotInfo(
        id="synthetic-scale-v1",
        created_at="2026-11-24T00:00:00Z",
        source_id=source_id,
        source_version="synthetic-scale-v1",
        license_id="CC0-1.0",
        license_url=None,
        paths={},
        rows={"concepts": record_count, "entities": 0, "assertions": 0},
        content_sha256="0" * 64,
    )
    index_build_started = time.perf_counter_ns()
    read_model = MemoryReferenceReadModel([ReferenceSnapshot(info, concepts, (), ())])
    index_build_ms = (time.perf_counter_ns() - index_build_started) / 1_000_000
    target_code = f"{record_count - 1:09d}"
    for _ in range(3):
        read_model.vehicle_identifier(scheme_id, target_code)
    timings_ms = []
    for _ in range(iterations):
        start = time.perf_counter_ns()
        result = read_model.vehicle_identifier(scheme_id, target_code)
        timings_ms.append((time.perf_counter_ns() - start) / 1_000_000)
        if len(result["concepts"]) != 1:
            raise RuntimeError("synthetic exact lookup returned an unexpected result count")
    ordered = sorted(timings_ms)
    p95_index = math.ceil(0.95 * len(ordered)) - 1
    return {
        "adapter": "MemoryReferenceReadModel",
        "records": record_count,
        "index_build_ms": index_build_ms,
        "iterations": iterations,
        "lookup_position": "last record in insertion order",
        "p50_ms": statistics.median(ordered),
        "p95_ms": ordered[p95_index],
        "p99_ms": ordered[min(len(ordered) - 1, math.ceil(0.99 * len(ordered)) - 1)],
        "max_ms": max(ordered),
        "target_p95_ms": 100,
        "target_met": ordered[p95_index] < 100,
        "scope": "local indexed in-process lookup; excludes HTTP, PostgreSQL and network overhead",
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _input_hashes() -> dict[str, str]:
    paths = [
        REPO_ROOT / "tools" / "evaluate_vehicle_reference.py",
        REPO_ROOT / "foundry" / "reference_query.py",
        REPO_ROOT / "tools" / "cq_runner.py",
        BENCHMARK / "README.md",
        BENCHMARK / "reference.ttl",
        BENCHMARK / "sources.json",
        BENCHMARK / "ais.csv",
        BENCHMARK / "openflights.txt",
        BENCHMARK / "wikidata.json",
        *sorted((REPO_ROOT / "benchmarks" / "queries").glob("vr*.rq")),
        *sorted((REPO_ROOT / "benchmarks" / "expected_results").glob("vr-*.json")),
        REPO_ROOT / "ontology" / "middle" / "vehicle.ttl",
        REPO_ROOT / "ontology" / "domain" / "maritime.ttl",
        REPO_ROOT / "ontology" / "domain" / "aviation.ttl",
    ]
    return {path.relative_to(REPO_ROOT).as_posix(): _sha256(path) for path in paths}


def run_evaluation(
    *, output: Path, latency_records: int = 100_000, latency_iterations: int = 51
) -> dict:
    """Evaluate the offline ablation, controlled fixture metrics and lookup pilot."""
    full_graph = _read_fixture()
    ablation = _evaluate_ablation(build_ablation_graphs())
    fixture_metrics = _fixture_resolution_metrics(full_graph, ablation)
    cq_results = cq_runner.run_competency_queries()
    cq_regression = {
        "legacy_passed": sum(
            result["passed"] for result in cq_results if result["id"].startswith("CQ-")
        ),
        "legacy_total": sum(result["id"].startswith("CQ-") for result in cq_results),
        "vehicle_reference_passed": sum(
            result["passed"] for result in cq_results if result["id"].startswith("VR-")
        ),
        "vehicle_reference_total": sum(result["id"].startswith("VR-") for result in cq_results),
        "failed_ids": [result["id"] for result in cq_results if not result["passed"]],
        "engine": "RDFLib",
    }
    report = {
        "report_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "scope": {
            "mode": "controlled offline pilot",
            "gold_set": (
                "committed Phase 0 CQ expected-result fixtures, not independent adjudication"
            ),
            "generalization": "results do not estimate global maritime or aviation accuracy",
            "stages": {
                "A": (
                    "pinned source facts and exact scheme/code lookup; "
                    "synthetic records and crosswalks removed"
                ),
                "B": "A plus the source-backed model crosswalk candidate",
                "C": (
                    "complete CQ graph including provenance, ambiguity, time "
                    "and synthetic mutations"
                ),
            },
            "query_engine": "RDFLib; no OWL reasoner or SHACL inference in this ablation",
        },
        "targets": {
            "reference_crosswalk_precision": 0.99,
            "type_classification_accuracy": 0.98,
            "accepted_assertion_provenance_coverage": 1.0,
            "idempotent_reingest_duplicate_records": 0,
            "exact_lookup_p95_ms_at_100k": 100,
            "legacy_cqs": "41/41",
            "vehicle_reference_cqs": "10/10",
        },
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "inputs_sha256": _input_hashes(),
        "ablation": ablation,
        "cq_regression": cq_regression,
        "fixture_metrics": fixture_metrics,
        "idempotent_reingest": _measure_idempotent_reingest(),
        "exact_lookup_latency": _measure_memory_lookup(latency_records, latency_iterations),
        "production_metrics": {
            "adjudicated_crosswalk_precision": None,
            "global_type_classification_accuracy": None,
            "production_api_p95": None,
            "reason": (
                "no independent adjudicated vehicle gold set or representative maritime and "
                "aviation reference snapshots are available"
            ),
        },
        "reproduction": {
            "command": (
                "make vehicle-reference-eval"
                if output.resolve()
                == (
                    REPO_ROOT / "benchmarks/evaluations/reports/vehicle-reference-pilot-v1.json"
                ).resolve()
                else f".venv/bin/python tools/evaluate_vehicle_reference.py --output {output}"
            ),
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main() -> int:
    """Run the controlled pilot and print its principal results."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "benchmarks/evaluations/reports/vehicle-reference-pilot-v1.json",
    )
    parser.add_argument("--latency-records", type=int, default=100_000)
    parser.add_argument("--latency-iterations", type=int, default=51)
    args = parser.parse_args()
    report = run_evaluation(
        output=args.output,
        latency_records=args.latency_records,
        latency_iterations=args.latency_iterations,
    )
    print(f"wrote {args.output}")
    for stage, metrics in report["ablation"].items():
        print(
            f"{stage}: CQ={metrics['queries_passed']}/{metrics['queries_total']} "
            f"row P={metrics['row_precision']:.3f} R={metrics['row_recall']:.3f}"
        )
    lookup = report["exact_lookup_latency"]
    print(
        f"{lookup['adapter']} {lookup['records']} records: "
        f"p95={lookup['p95_ms']:.3f} ms (target < {lookup['target_p95_ms']} ms)"
    )
    cqs = report["cq_regression"]
    print(
        f"CQ regression: legacy={cqs['legacy_passed']}/{cqs['legacy_total']} "
        f"vehicle={cqs['vehicle_reference_passed']}/{cqs['vehicle_reference_total']}"
    )
    return 1 if cqs["failed_ids"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
