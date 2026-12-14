"""Contract tests for the reusable platform and equipment modules."""

from __future__ import annotations

from conftest import REPO_ROOT, type_closure
from pyshacl import validate as shacl_validate
from rdflib import RDF, Graph, Literal, Namespace, URIRef
from rdflib.namespace import XSD

CORE = Namespace("https://damminhtien.github.io/ontology-research/ontology/core#")
EQUIPMENT = Namespace("https://damminhtien.github.io/ontology-research/ontology/middle/equipment#")
PLATFORM = Namespace("https://damminhtien.github.io/ontology-research/ontology/domain/platform#")
RDFS = Namespace("http://www.w3.org/2000/01/rdf-schema#")
OWL = Namespace("http://www.w3.org/2002/07/owl#")


def _graph() -> Graph:
    graph = Graph()
    for path in (
        REPO_ROOT / "ontology" / "middle" / "equipment.ttl",
        REPO_ROOT / "ontology" / "middle" / "vehicle.ttl",
        REPO_ROOT / "ontology" / "domain" / "aviation.ttl",
        REPO_ROOT / "ontology" / "domain" / "maritime.ttl",
        REPO_ROOT / "ontology" / "domain" / "platform.ttl",
    ):
        graph.parse(path.as_posix(), format="turtle")
    return graph


def test_product_levels_keep_models_distinct_from_physical_assets() -> None:
    graph = _graph()
    variant = URIRef("https://data.example/equipment/variant-1")
    graph.add((variant, RDF.type, EQUIPMENT.ProductVariant))

    closure = type_closure(graph, variant)

    assert EQUIPMENT.ProductModel in closure
    assert CORE.Entity in closure
    assert EQUIPMENT.PhysicalAsset not in closure
    assert CORE.PhysicalObject not in closure


def test_uav_combines_unmanned_and_aircraft_dimensions() -> None:
    graph = _graph()
    uav = URIRef("https://data.example/equipment/uav-1")
    graph.add((uav, RDF.type, PLATFORM.UAV))

    closure = type_closure(graph, uav)

    assert PLATFORM.UnmannedSystem in closure
    assert (
        URIRef("https://damminhtien.github.io/ontology-research/ontology/domain/aviation#Aircraft")
        in closure
    )
    assert EQUIPMENT.Equipment in closure
    assert CORE.Artifact in closure


def test_equipment_object_properties_have_domain_and_range() -> None:
    graph = _graph()
    properties = (
        EQUIPMENT.hasProductFamily,
        EQUIPMENT.hasProductModel,
        EQUIPMENT.hasProductVariant,
        EQUIPMENT.variantOf,
        EQUIPMENT.manufacturedBy,
        EQUIPMENT.hasClassification,
        EQUIPMENT.hasSourceRecord,
        EQUIPMENT.describes,
    )
    for prop in properties:
        assert (prop, RDF.type, OWL.ObjectProperty) in graph
        assert next(graph.objects(prop, RDFS.domain), None) is not None
        assert next(graph.objects(prop, RDFS.range), None) is not None


def test_source_record_shape_accepts_complete_provenance() -> None:
    graph = _graph()
    source = URIRef("https://data.example/source-record/1")
    graph.add((source, RDF.type, EQUIPMENT.SourceRecord))
    graph.add((source, EQUIPMENT.sourceVersion, Literal("v1")))
    graph.add((source, EQUIPMENT.licenseId, Literal("CC0-1.0")))
    graph.add(
        (
            source,
            EQUIPMENT.retrievedAt,
            Literal("2026-12-09T00:00:00+00:00", datatype=XSD.dateTime),
        )
    )

    shapes = Graph().parse(
        (REPO_ROOT / "shapes" / "equipment_shapes.ttl").as_posix(), format="turtle"
    )
    conforms, _, report = shacl_validate(graph, shacl_graph=shapes, inference="none")

    assert conforms, report
