"""Contracts for the multisensor source and fusion ontology module."""

from __future__ import annotations

import manage_ontology as mgmt
from conftest import REPO_ROOT, type_closure
from ontology_utils import find_module_files, materialize_type_closure
from pyshacl import validate
from rdflib import RDF, RDFS, Graph, URIRef
from rdflib.namespace import OWL

CORE = "https://damminhtien.github.io/ontology-research/ontology/core#"
ASSERTION = "https://damminhtien.github.io/ontology-research/ontology/middle/assertion#"
MULTISENSOR = "https://damminhtien.github.io/ontology-research/ontology/domain/multisensor#"
FIXTURE = REPO_ROOT / "benchmarks" / "datasets" / "multisensor_fusion.ttl"


def _load_modules() -> Graph:
    graph = Graph()
    for path in find_module_files():
        graph.parse(path.as_posix(), format="turtle")
    return graph


def _load_fixture() -> Graph:
    graph = _load_modules()
    graph.parse(FIXTURE.as_posix(), format="turtle")
    materialize_type_closure(graph)
    return graph


def _validate(graph: Graph, shape_name: str = "domain_shapes.ttl") -> tuple[bool, str]:
    shapes = Graph()
    shapes.parse((REPO_ROOT / "shapes" / shape_name).as_posix(), format="turtle")
    conforms, _results_graph, results_text = validate(
        data_graph=graph, shacl_graph=shapes, inference="none", advanced=True
    )
    return conforms, results_text


def test_module_header_and_version() -> None:
    path = REPO_ROOT / "ontology" / "domain" / "multisensor.ttl"
    iri, version = mgmt.module_identity(mgmt.load_graph(path))
    assert iri == MULTISENSOR.rstrip("#")
    assert version == "0.1.0"


def test_source_families_share_an_observation_source_parent() -> None:
    graph = _load_modules()
    source = URIRef("https://data.example/multisensor/source-copernicus")
    graph.add((source, RDF.type, URIRef(MULTISENSOR + "SatelliteImagerySource")))
    closed = type_closure(graph, source)

    for expected in (
        "SatelliteSource",
        "ImageSource",
        "ObservationSource",
        "Source",
        "InformationObject",
        "Entity",
    ):
        namespace = CORE if expected in {"Source", "InformationObject", "Entity"} else MULTISENSOR
        assert URIRef(namespace + expected) in closed


def test_observation_families_reach_core_observation_without_becoming_information() -> None:
    graph = _load_modules()
    observation = URIRef("https://data.example/multisensor/obs-sentinel-scene")
    graph.add((observation, RDF.type, URIRef(MULTISENSOR + "SatelliteImageryObservation")))
    closed = type_closure(graph, observation)

    assert URIRef(MULTISENSOR + "ImageObservation") in closed
    assert URIRef(MULTISENSOR + "MultisensorObservation") in closed
    assert URIRef(CORE + "Observation") in closed
    assert URIRef(CORE + "Event") in closed
    assert URIRef(CORE + "InformationObject") not in closed


def test_space_source_families_share_space_context_parent() -> None:
    graph = _load_modules()
    source = URIRef("https://data.example/multisensor/source-celestrak")
    graph.add((source, RDF.type, URIRef(MULTISENSOR + "OrbitalDataSource")))
    closed = type_closure(graph, source)

    assert URIRef(MULTISENSOR + "SpaceSource") in closed
    assert URIRef(MULTISENSOR + "ContextSource") in closed
    assert URIRef(CORE + "Source") in closed


def test_fusion_assessment_is_derived_information_and_links_observations() -> None:
    graph = _load_modules()
    assessment = URIRef("https://data.example/multisensor/cam-ranh-fusion-assessment")
    observation = URIRef("https://data.example/multisensor/obs-sentinel-scene")
    entity = URIRef("https://data.example/multisensor/cam-ranh-port")
    graph.add((assessment, RDF.type, URIRef(MULTISENSOR + "FusionAssessment")))
    graph.add((assessment, URIRef(MULTISENSOR + "usesObservation"), observation))
    graph.add((assessment, URIRef(MULTISENSOR + "aboutEntity"), entity))
    graph.add((entity, RDF.type, URIRef(CORE + "Facility")))
    closed = type_closure(graph, assessment)

    assert URIRef(CORE + "InformationObject") in closed
    assert URIRef(CORE + "Event") not in closed
    assert (
        URIRef(MULTISENSOR + "usesObservation"),
        RDFS.domain,
        URIRef(MULTISENSOR + "FusionAssessment"),
    ) in graph
    assert (
        URIRef(MULTISENSOR + "usesObservation"),
        RDFS.range,
        URIRef(CORE + "Observation"),
    ) in graph
    assert URIRef(MULTISENSOR + "FusionAssessment") not in type_closure(graph, entity)


def test_representative_multisensor_properties_have_complete_axioms() -> None:
    graph = _load_modules()
    expected = {
        "reportedBy": ("MultisensorObservation", "ObservationSource"),
        "hasFootprint": ("MultisensorObservation", "Location"),
        "usesObservation": ("FusionAssessment", "Observation"),
        "aboutEntity": ("FusionAssessment", "Entity"),
        "supportsAssertion": ("FusionAssessment", "Assertion"),
    }
    ranges = {
        "ObservationSource": MULTISENSOR,
        "MultisensorObservation": MULTISENSOR,
        "FusionAssessment": MULTISENSOR,
        "Location": CORE,
        "Observation": CORE,
        "Entity": CORE,
        "Assertion": ASSERTION,
    }
    for name, (domain_name, range_name) in expected.items():
        prop = URIRef(MULTISENSOR + name)
        assert (prop, RDF.type, OWL.ObjectProperty) in graph
        assert (prop, RDFS.domain, URIRef(ranges[domain_name] + domain_name)) in graph
        assert (prop, RDFS.range, URIRef(ranges[range_name] + range_name)) in graph


def test_multisensor_fixture_conforms_to_domain_and_core_shapes() -> None:
    graph = _load_fixture()
    conforms, report = _validate(graph)
    assert conforms, report
    conforms, report = _validate(graph, "core_shapes.ttl")
    assert conforms, report


def test_fusion_requires_multiple_observations() -> None:
    graph = _load_fixture()
    assessment = URIRef("https://data.example/multisensor/cam-ranh-fusion-assessment")
    observations = list(graph.objects(assessment, URIRef(MULTISENSOR + "usesObservation")))
    assert len(observations) >= 2
    for observation in observations[1:]:
        graph.remove((assessment, URIRef(MULTISENSOR + "usesObservation"), observation))
    conforms, _ = _validate(graph)
    assert not conforms


def test_observation_requires_specific_reporting_source() -> None:
    graph = _load_fixture()
    observation = URIRef("https://data.example/multisensor/obs-gnss-proxy")
    graph.remove((observation, URIRef(MULTISENSOR + "reportedBy"), None))
    conforms, _ = _validate(graph)
    assert not conforms
