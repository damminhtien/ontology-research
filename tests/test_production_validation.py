"""Production projection validation is distinct from fixture conformance."""

from __future__ import annotations

import json

import pytest

from foundry.events import EventLog, make_event
from foundry.production_validation import (
    ROOT,
    SHAPE_FILES,
    contract_sha256,
    fingerprint_sha256,
    load_canonical_validation_status,
    validate_canonical_projection,
)
from tools.ontology_utils import find_module_files


def test_real_projection_shacl_failure_and_empty_log(tmp_path):
    log_path = tmp_path / "production.jsonl"
    with pytest.raises(ValueError, match="empty event log"):
        validate_canonical_projection(log_path, ontology_paths=[], shape_paths=[])
    EventLog(log_path).append(
        make_event(
            "EntityCreated",
            {
                "entity_id": "urn:entity:test",
                "entity_type": "Platform",
                "name": "Test",
            },
        )
    )
    shapes = tmp_path / "shape.ttl"
    shapes.write_text(
        """@prefix sh: <http://www.w3.org/ns/shacl#> .
        @prefix core: <https://damminhtien.github.io/ontology-research/ontology/core#> .
        @prefix ex: <urn:example:> .
        ex:Shape a sh:NodeShape ; sh:targetClass core:Entity ;
          sh:property [ sh:path ex:required ; sh:minCount 1 ] .""",
        encoding="utf-8",
    )
    report = validate_canonical_projection(log_path, ontology_paths=[], shape_paths=[shapes])
    assert report["status"] == "failed"
    assert report["violation_count"] == 1
    assert report["last_sequence"] == 1
    assert "excludes OSM" in report["scope"]
    with pytest.raises(ValueError, match="exceeds"):
        validate_canonical_projection(
            log_path, max_bytes=1, ontology_paths=[], shape_paths=[shapes]
        )


def test_saved_report_is_stale_after_new_event(tmp_path):
    log = EventLog(tmp_path / "production.jsonl")
    log.append(
        make_event(
            "EntityCreated",
            {"entity_id": "urn:test:entity", "entity_type": "Platform", "name": "Test"},
        )
    )
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(
            {
                "report_version": 1,
                "status": "failed",
                "last_sequence": log.last_sequence,
                "log_fingerprint_sha256": fingerprint_sha256(log),
                "validation_contract_sha256": contract_sha256(
                    list(find_module_files()), [ROOT / "shapes" / name for name in SHAPE_FILES]
                ),
            }
        ),
        encoding="utf-8",
    )
    assert load_canonical_validation_status(log.path, report_path)["status"] == "failed"
    log.append(make_event("ResolutionReviewQueued", {"reason": "test"}))
    assert load_canonical_validation_status(log.path, report_path)["status"] == "stale"


def test_location_object_types_survive_rdf_export_without_fabricated_name(tmp_path):
    from pyshacl import validate
    from rdflib import RDF, Graph, URIRef

    from foundry.assertions import assertion_to_rdf
    from foundry.namespaces import CORE_ONTOLOGY_NS

    event = make_event(
        "AssertionMade",
        {
            "assertion_id": "urn:test:assertion",
            "subject_id": "urn:test:subject",
            "predicate_iri": CORE_ONTOLOGY_NS + "locatedAt",
            "object": {"kind": "location", "value": "urn:test:coordinate"},
            "valid_from": "2026-01-01T00:00:00Z",
            "source_ids": [],
        },
    )
    graph = Graph()
    assertion_to_rdf(graph, event)
    coordinate = URIRef("urn:test:coordinate")
    assert (coordinate, RDF.type, URIRef(CORE_ONTOLOGY_NS + "Location")) in graph
    assert not list(graph.objects(coordinate, URIRef(CORE_ONTOLOGY_NS + "name")))
    shapes = Graph().parse(ROOT / "shapes" / "core_shapes.ttl")
    assert validate(graph, shacl_graph=shapes)[0]
    graph.add(
        (
            coordinate,
            RDF.type,
            URIRef(
                "https://damminhtien.github.io/ontology-research/ontology/middle/location#Country"
            ),
        )
    )
    assert not validate(graph, shacl_graph=shapes)[0]
