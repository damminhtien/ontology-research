"""Vehicle Reference ontology signatures and class separation contracts."""

from __future__ import annotations

from ontology_utils import find_module_files
from rdflib import OWL, RDF, RDFS, Graph, Namespace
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
            VEHICLE.VehicleModel,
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
