"""Vehicle Reference ontology signatures and class separation contracts."""

from __future__ import annotations

from ontology_utils import find_module_files
from pyshacl import validate
from rdflib import OWL, RDF, RDFS, Graph, Literal, Namespace, URIRef
from rdflib.namespace import XSD

CORE = Namespace("https://damminhtien.github.io/ontology-research/ontology/core#")
VEHICLE = Namespace("https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#")
MARITIME = Namespace("https://damminhtien.github.io/ontology-research/ontology/domain/maritime#")
AVIATION = Namespace("https://damminhtien.github.io/ontology-research/ontology/domain/aviation#")
SKOS = Namespace("http://www.w3.org/2004/02/skos/core#")


def vehicle_ontology() -> Graph:
    graph = Graph()
    for path in find_module_files():
        graph.parse(path.as_posix(), format="turtle")
    return graph


def test_physical_vehicle_and_reference_resources_have_separate_roles():
    graph = vehicle_ontology()
    assert (VEHICLE.Vehicle, RDFS.subClassOf, CORE.Platform) in graph
    assert (MARITIME.Vessel, RDFS.subClassOf, VEHICLE.Vehicle) in graph
    assert (AVIATION.Aircraft, RDFS.subClassOf, VEHICLE.Vehicle) in graph

    for reference_class in (
        VEHICLE.VehicleModel,
        VEHICLE.VehicleFamily,
        VEHICLE.DesignClass,
        VEHICLE.TechnicalSpecification,
        VEHICLE.Crosswalk,
    ):
        assert (VEHICLE.Vehicle, OWL.disjointWith, reference_class) in graph
        assert (reference_class, RDFS.subClassOf, VEHICLE.Vehicle) not in graph

    for resource, scheme in (
        (MARITIME.aisShipTypes, SKOS.ConceptScheme),
        (AVIATION.aircraftTypeDesignators, SKOS.ConceptScheme),
    ):
        assert (resource, RDF.type, scheme) in graph


def test_vehicle_property_signatures_match_reference_cqs():
    graph = vehicle_ontology()
    signatures = {
        VEHICLE.hasModel: (RDFS.domain, VEHICLE.Vehicle, RDFS.range, VEHICLE.VehicleModel),
        VEHICLE.operatedBy: (RDFS.domain, VEHICLE.Vehicle, RDFS.range, CORE.Organization),
        VEHICLE.ownedBy: (RDFS.domain, VEHICLE.Vehicle, RDFS.range, CORE.Organization),
        VEHICLE.belongsToFamily: (
            RDFS.domain,
            VEHICLE.VehicleModel,
            RDFS.range,
            VEHICLE.VehicleFamily,
        ),
        VEHICLE.variantOf: (
            RDFS.domain,
            VEHICLE.VehicleModel,
            RDFS.range,
            VEHICLE.VehicleModel,
        ),
        VEHICLE.madeBy: (RDFS.domain, VEHICLE.VehicleModel, RDFS.range, CORE.Organization),
        VEHICLE.hasDesignClass: (RDFS.domain, VEHICLE.Vehicle, RDFS.range, VEHICLE.DesignClass),
        VEHICLE.hasFunctionalType: (RDFS.domain, VEHICLE.Vehicle, RDFS.range, SKOS.Concept),
        VEHICLE.hasSpecification: (
            RDFS.domain,
            CORE.Entity,
            RDFS.range,
            VEHICLE.TechnicalSpecification,
        ),
        VEHICLE.specificationKind: (
            RDFS.domain,
            VEHICLE.TechnicalSpecification,
            RDFS.range,
            XSD.string,
        ),
        VEHICLE.specificationValue: (
            RDFS.domain,
            VEHICLE.TechnicalSpecification,
            RDFS.range,
            XSD.decimal,
        ),
        VEHICLE.specificationUnit: (
            RDFS.domain,
            VEHICLE.TechnicalSpecification,
            RDFS.range,
            CORE.Entity,
        ),
        VEHICLE.sourceIdentifier: (
            RDFS.domain,
            VEHICLE.Crosswalk,
            RDFS.range,
            SKOS.Concept,
        ),
        VEHICLE.targetEntity: (RDFS.domain, VEHICLE.Crosswalk, RDFS.range, OWL.Thing),
        VEHICLE.matchStatus: (
            RDFS.domain,
            VEHICLE.Crosswalk,
            RDFS.range,
            XSD.string,
        ),
        VEHICLE.mappingBasis: (
            RDFS.domain,
            VEHICLE.Crosswalk,
            RDFS.range,
            XSD.string,
        ),
        VEHICLE.fromSource: (RDFS.domain, VEHICLE.Crosswalk, RDFS.range, CORE.Source),
        VEHICLE.toSource: (RDFS.domain, VEHICLE.Crosswalk, RDFS.range, CORE.Source),
    }
    for prop, (domain_predicate, domain, range_predicate, range_) in signatures.items():
        assert (prop, RDF.type, OWL.ObjectProperty) in graph or (
            prop,
            RDF.type,
            OWL.DatatypeProperty,
        ) in graph
        assert (prop, domain_predicate, domain) in graph
        assert (prop, range_predicate, range_) in graph


def _design_class_specification_graph(*, typed_specification: bool) -> tuple[Graph, Graph]:
    data = Graph()
    shapes = Graph().parse("shapes/vehicle_reference_shapes.ttl", format="turtle")
    design_class = URIRef("urn:test:design-class")
    source = URIRef("urn:test:source")
    specification = URIRef("urn:test:specification")
    data.add((design_class, RDF.type, VEHICLE.DesignClass))
    data.add((design_class, CORE.name, Literal("Example class", datatype=XSD.string)))
    data.add((design_class, CORE.hasSource, source))
    data.add((source, RDF.type, CORE.Source))
    data.add((design_class, VEHICLE.hasSpecification, specification))
    if typed_specification:
        data.add((specification, RDF.type, VEHICLE.TechnicalSpecification))
        data.add((specification, VEHICLE.specificationKind, Literal("length")))
        data.add((specification, VEHICLE.specificationValue, Literal("210", datatype=XSD.decimal)))
        data.add((specification, VEHICLE.specificationUnit, URIRef("urn:unit:metre")))
    return data, shapes


def test_design_class_can_have_a_typed_source_backed_specification():
    data, shapes = _design_class_specification_graph(typed_specification=True)

    conforms, _, report = validate(data, shacl_graph=shapes)

    assert conforms, report


def test_design_class_specification_rejects_an_untyped_target():
    data, shapes = _design_class_specification_graph(typed_specification=False)

    conforms, _, report = validate(data, shacl_graph=shapes)

    assert not conforms
    assert "TechnicalSpecification" in report


def _vehicle_relationship_graph(*, organization_type: URIRef) -> tuple[Graph, Graph]:
    data = Graph()
    shapes = Graph().parse("shapes/vehicle_reference_shapes.ttl", format="turtle")
    vehicle = URIRef("urn:test:vehicle")
    source = URIRef("urn:test:vehicle-source")
    organization = URIRef("urn:test:organization")
    data.add((vehicle, RDF.type, VEHICLE.Vehicle))
    data.add((vehicle, CORE.hasSource, source))
    data.add((source, RDF.type, CORE.Source))
    data.add((organization, RDF.type, organization_type))
    data.add((vehicle, VEHICLE.operatedBy, organization))
    data.add((vehicle, VEHICLE.ownedBy, organization))
    return data, shapes


def test_vehicle_operator_and_owner_relations_require_organizations():
    valid_data, shapes = _vehicle_relationship_graph(organization_type=CORE.Organization)
    conforms, _, report = validate(valid_data, shacl_graph=shapes)
    assert conforms, report

    invalid_data, shapes = _vehicle_relationship_graph(organization_type=CORE.Entity)
    conforms, _, report = validate(invalid_data, shacl_graph=shapes)
    assert not conforms
    assert "Organization" in report
