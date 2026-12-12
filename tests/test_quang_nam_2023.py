"""Check the historical rescue record separately from the TS-17 simulation."""

from __future__ import annotations

import pytest
from rdflib import RDF, Graph, Namespace

from foundry import namespaces
from tools.report_quang_nam import CASE, select

QN = Namespace("urn:case:quang-nam:2023-10:")
CORE = Namespace(namespaces.CORE_ONTOLOGY_NS)
MS = Namespace(namespaces.MULTISENSOR_DOMAIN_NS)


@pytest.fixture
def graph() -> Graph:
    return Graph().parse(CASE / "rescue.ttl")


def test_reports_have_traceable_evidence_and_distinct_local_keys(graph):
    sources = set(graph.subjects(RDF.type, MS.ObservationSource))
    assert len(sources) == len(set(graph.objects(None, MS.sourceUri))) == 10
    observations = set(graph.subjects(RDF.type, MS.MultisensorObservation))
    assert len(observations) == len(set(graph.objects(None, MS.sourceRecordKey))) == 22
    assert len({row.url for row in select(graph, "counts")}) == 11
    assert observations == set(graph.objects(None, MS.usesObservation))
    assert sources == set(graph.objects(None, MS.reportedBy))
    for review in graph.subjects(RDF.type, MS.FusionAssessment):
        inputs = graph.objects(review, MS.usesObservation)
        assert {graph.value(obs, MS.reportedBy) for obs in inputs} == set(
            graph.objects(review, MS.usesSource)
        )


def test_sinking_rescue_and_hosting_counts_are_different_views(graph):
    pairs = select(graph, "pairs")
    assert [(str(r.lostBoat), str(r.rescueBoat), int(r.aboard), int(r.rescued)) for r in pairs] == [
        ("QNa 90129 TS", "QNa 90039 TS", 54, 40),
        ("QNa 90927 TS", "QNa 91782 TS", 39, 38),
    ]
    hosts = select(graph, "hosts")
    assert len(hosts) == len({row.boat for row in hosts}) == 7
    assert sum(int(r.people) for r in hosts) == sum(int(r.rescued) for r in pairs) == 78
    assert sum(int(r.missing) for r in pairs) == 13


def test_preliminary_counts_cannot_overwrite_handover_or_missing_person_reports(graph):
    rows = select(graph, "counts")
    values = {(str(r.key), str(r.metric)): r.value.toPython() for r in rows}
    assert len(values) == len(rows)
    assert values["mrcc/early", "survivors"] == 77
    assert values["mrcc/early2", "survivors"] == 37
    assert values["pctt/crew2", "survivors"] == 38
    assert values["vgp/firstPickup", "otherPassengers"] == 3
    for key, second in (("vov/interim", 38), ("sggp/portReport", 40)):
        assert values[key, "firstGroup"] == 43
        assert values[key, "secondGroup"] == second
    assert values["vov/interim", "reportedPassengers"] == 81
    for key in ("sggp/portReport", "vgp/portCheck"):
        assert values[key, "passengers"] == 83
        assert values[key, "otherPassengers"] == 5
        assert values[key, "survivors"] == 78
        assert values[key, "deceased"] == 2
    assert values["tt/endReport", "missing"] == values["vtv/endCheck", "missing"] == 13
    assert values["nd/recount", "missing"] == 13
    for review in (QN.discrepancy, QN.transferReview):
        assert str(graph.value(review, MS.assessmentStatus)) == "review_required"


def test_planned_transport_does_not_become_an_actual_landing(graph):
    assert (QN.plan, CORE.describes, QN.csb8002) in graph
    assert set(graph.objects(QN.landing, CORE.hasParticipant)) == {QN.v467}
    assert (QN.csb8002, CORE.participatesIn, QN.landing) not in graph
