"""Data-plane monitoring endpoints: event log, SHACL gate, competency queries."""

from __future__ import annotations

import os
from collections import deque
from pathlib import Path
from typing import Annotated

from cq_runner import run_competency_queries
from fastapi import APIRouter, Depends, Query
from ontology_utils import find_module_files, materialize_type_closure
from pyshacl import validate as shacl_validate
from rdflib import RDF, Graph
from rdflib.namespace import SH

from foundry.console.api.provenance_access import (
    ProvenanceScope,
    provenance_scope,
    visible_source_ids,
)
from foundry.events import EventLog
from foundry.paths import data_root, production_event_log_path
from foundry.production_validation import load_canonical_validation_status

REPO_ROOT = Path(__file__).resolve().parents[3]

router = APIRouter(prefix="/monitor", tags=["monitoring"])


def event_log_path() -> Path:
    """Resolve the explicitly configured log or the production default.

    The console never falls back to the seed/demo log. A local test or an
    explicit development run can still select a log through FOUNDRY_EVENT_LOG.
    """
    if os.environ.get("FOUNDRY_ADMIN_LOG"):
        return production_event_log_path()
    if os.environ.get("FOUNDRY_EVENT_LOG"):
        return Path(os.environ["FOUNDRY_EVENT_LOG"]).expanduser()
    return production_event_log_path()


def _validation_graphs() -> tuple[Graph, Graph, list[str], list[str]]:
    """Build the full data graph and shapes graph the SHACL gate runs on."""
    data = Graph()
    data_files: list[str] = []
    for path in find_module_files():
        data.parse(path.as_posix(), format="turtle")
    for path in sorted((REPO_ROOT / "benchmarks" / "datasets").glob("*.ttl")):
        data.parse(path.as_posix(), format="turtle")
        data_files.append(path.name)
    materialize_type_closure(data)

    shapes = Graph()
    shapes_files: list[str] = []
    for path in sorted((REPO_ROOT / "shapes").glob("*.ttl")):
        shapes.parse(path.as_posix(), format="turtle")
        shapes_files.append(path.name)
    return data, shapes, data_files, shapes_files


@router.get("/events/stats")
def event_stats() -> dict:
    """Aggregate the event log: total count and counts per event type."""
    path = event_log_path()
    log = EventLog(path)
    if not log.has_data():
        return {
            "exists": False,
            "path": str(path),
            "total": 0,
            "by_type": {},
            "message": "No configured event log is available.",
        }
    by_type = log.event_type_counts()
    total = sum(by_type.values())
    return {"exists": True, "path": str(path), "total": total, "by_type": by_type}


@router.get("/events/recent")
def recent_events(
    limit: Annotated[int, Query(ge=1, le=500)],
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
) -> dict:
    """Return recent events with provenance limited to the caller's scope."""
    limit_value = min(limit, 500)
    path = event_log_path()
    log = EventLog(path)
    event_window = deque(maxlen=limit_value)
    total = 0
    if log.has_data():
        for event in log.iter_all():
            total += 1
            event_window.append(event)
    recent = []
    for event in reversed(event_window):
        payload = dict(event.payload)
        if event.event_type == "DocumentRegistered" and not scope.allows(
            payload.get("document_id")
        ):
            # The event contains its URI and title, so hiding only document_id
            # would still disclose the protected source.
            continue
        if "source_ids" in payload:
            payload["source_ids"] = visible_source_ids(payload["source_ids"], scope)
        if "source_id" in payload and not scope.allows(payload["source_id"]):
            payload.pop("source_id")
        recent.append(
            {
                "event_id": event.event_id,
                "event_type": event.event_type,
                "occurred_at": event.occurred_at,
                "payload": payload,
            }
        )
    return {"total": total, "returned": len(recent), "events": recent}


@router.get("/validation")
def validation() -> dict:
    """Run fixture SHACL and report the separately scoped canonical status."""
    data, shapes, data_files, shapes_files = _validation_graphs()

    conforms, results_graph, _results_text = shacl_validate(
        data_graph=data,
        shacl_graph=shapes,
        inference="none",
        advanced=True,
    )

    violations = []
    if not conforms:
        for report in results_graph.subjects(RDF.type, SH.ValidationReport):
            for result_node in results_graph.objects(report, SH.result):
                violations.append(
                    {
                        "focus_node": str(results_graph.value(result_node, SH.focusNode) or ""),
                        "path": str(results_graph.value(result_node, SH.resultPath) or ""),
                        "message": str(results_graph.value(result_node, SH.resultMessage) or ""),
                    }
                )

    canonical = load_canonical_validation_status(
        event_log_path(), data_root() / "quality" / "canonical-shacl.json"
    )
    canonical_status = canonical.get("status", "not_evaluated")
    production_status = (
        "failed"
        if canonical_status == "failed"
        else "incomplete"
        if canonical_status == "passed"
        else "not_evaluated"
    )

    return {
        "scope": "benchmark_fixtures",
        "schema_conformance": {"status": "not_evaluated"},
        "canonical_projection_conformance": {
            "status": canonical_status,
            "report": canonical,
        },
        "production_conformance": {
            "status": production_status,
            "scope": "full production estate; canonical projection is only one input",
            "reason": (
                "canonical event-log validation passed, but OSM, reference and other "
                "production stores are not covered"
                if canonical_status == "passed"
                else "canonical event-log validation failed"
                if canonical_status == "failed"
                else "no fresh canonical event-log validation report is available"
            ),
        },
        "data": data_files,
        "shapes": shapes_files,
        "conforms": conforms,
        "violation_count": len(violations),
        "violations": violations,
    }


@router.get("/cq")
def competency_queries() -> dict:
    """Run every competency query against the seed dataset and compare ground truth."""
    results = run_competency_queries()
    passed = sum(1 for r in results if r["passed"])
    return {
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "queries": results,
    }
