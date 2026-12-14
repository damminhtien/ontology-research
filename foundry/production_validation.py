"""Bounded SHACL validation for the canonical event-log RDF projection."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from pyshacl import validate
from rdflib import RDF, Graph
from rdflib.namespace import SH

from foundry.events import EventLog
from foundry.rdf_export import project_event_log
from tools.ontology_utils import find_module_files, materialize_type_closure

ROOT = Path(__file__).resolve().parents[1]
SHAPE_FILES = (
    "core_shapes.ttl",
    "identity_shapes.ttl",
    "domain_shapes.ttl",
    "assertion_shapes.ttl",
    "vehicle_reference_shapes.ttl",
)


def contract_sha256(ontology_paths: list[Path], shape_paths: list[Path]) -> str:
    """Hash names and bytes of the exact ontology and shape inputs."""
    digest = hashlib.sha256()
    for package in ("pyshacl", "rdflib"):
        digest.update(f"{package}=={version(package)}\n".encode())
    implementation = [
        ROOT / "foundry" / name
        for name in (
            "production_validation.py",
            "rdf_export.py",
            "identity_rdf.py",
            "assertions.py",
            "tracking.py",
            "provenance.py",
            "namespaces.py",
        )
    ]
    implementation.append(ROOT / "tools" / "ontology_utils.py")
    for path in sorted(
        [*ontology_paths, *shape_paths, *implementation], key=lambda item: item.as_posix()
    ):
        digest.update(path.name.encode() + b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def fingerprint_sha256(log: EventLog) -> str:
    """Hash segment metadata for inexpensive freshness checks."""
    return hashlib.sha256(json.dumps(log.fingerprint(), separators=(",", ":")).encode()).hexdigest()


def validate_canonical_projection(
    log_path: Path,
    *,
    max_bytes: int = 64 * 1024 * 1024,
    ontology_paths: list[Path] | None = None,
    shape_paths: list[Path] | None = None,
) -> dict:
    """Validate one bounded event-log projection, refusing unstable inputs."""
    log = EventLog(log_path)
    if not log.has_data():
        raise ValueError("empty event log has no production data to validate")
    before_fingerprint = fingerprint_sha256(log)
    before = log.content_sha256()
    if before["size_bytes"] > max_bytes:
        raise ValueError("event log exceeds the bounded validation size")
    ontology = list(find_module_files()) if ontology_paths is None else ontology_paths
    shapes = (
        [ROOT / "shapes" / name for name in SHAPE_FILES] if shape_paths is None else shape_paths
    )
    contract_hash = contract_sha256(ontology, shapes)
    projection = project_event_log(log_path, profile="canonical-v1")
    graph = projection.dataset.default_graph
    for path in ontology:
        graph.parse(path.as_posix(), format="turtle")
    materialize_type_closure(graph)
    shape_graph = Graph()
    for path in shapes:
        shape_graph.parse(path.as_posix(), format="turtle")
    conforms, report_graph, _ = validate(
        graph, shacl_graph=shape_graph, inference="none", advanced=True
    )
    violations = list(report_graph.subjects(RDF.type, SH.ValidationResult))
    groups = Counter(
        (
            str(report_graph.value(node, SH.sourceConstraintComponent) or ""),
            str(report_graph.value(node, SH.resultPath) or ""),
            str(report_graph.value(node, SH.resultMessage) or ""),
        )
        for node in violations
    )
    after = log.content_sha256()
    if before != after or before_fingerprint != fingerprint_sha256(log):
        raise ValueError("event log changed during validation; result was discarded")
    if contract_hash != contract_sha256(ontology, shapes):
        raise ValueError("ontology or shapes changed during validation; result was discarded")
    return {
        "report_version": 1,
        "scope": "canonical event-log RDF projection only; excludes OSM and reference stores",
        "status": "passed" if conforms else "failed",
        "evaluated_at": datetime.now(UTC).isoformat(),
        "event_count": projection.event_count,
        "last_sequence": before["last_sequence"],
        "event_log_sha256": before["sha256"],
        "log_fingerprint_sha256": before_fingerprint,
        "validation_contract_sha256": contract_hash,
        "skipped_event_types": list(projection.skipped_event_types),
        "violation_count": len(violations),
        "violation_groups": [
            {"constraint": key[0], "path": key[1], "message": key[2], "count": count}
            for key, count in sorted(groups.items(), key=lambda item: (-item[1], item[0]))[:100]
        ],
        "violation_groups_truncated": len(groups) > 100,
    }


def load_canonical_validation_status(log_path: Path, report_path: Path) -> dict:
    """Read a saved report only when its event and validation inputs still match."""
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        log = EventLog(log_path)
        ontology = list(find_module_files())
        shapes = [ROOT / "shapes" / name for name in SHAPE_FILES]
        if (
            report.get("report_version") != 1
            or report.get("status") not in {"passed", "failed"}
            or report.get("last_sequence") != log.last_sequence
            or report.get("log_fingerprint_sha256") != fingerprint_sha256(log)
            or report.get("validation_contract_sha256") != contract_sha256(ontology, shapes)
        ):
            return {"status": "stale"}
        return report
    except (OSError, ValueError, TypeError, AttributeError):
        return {"status": "not_evaluated"}
