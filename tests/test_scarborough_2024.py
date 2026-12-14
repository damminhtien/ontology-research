"""Evidence and time boundaries for the historical Scarborough case."""

from datetime import timedelta
from decimal import Decimal

import pytest
from rdflib import DCTERMS, RDF, Graph, Literal, Namespace

from foundry import namespaces
from tools.report_scarborough import CASE, select

SC = Namespace("urn:case:scarborough:2024-02:")
MS = Namespace(namespaces.MULTISENSOR_DOMAIN_NS)
TR = Namespace(namespaces.TRACKING_DOMAIN_NS)
CORE = Namespace(namespaces.CORE_ONTOLOGY_NS)


@pytest.fixture
def graph() -> Graph:
    return Graph().parse(CASE / "incident.ttl")


def measurements(graph, record):
    return {
        str(graph.value(metric, TR.measurementName)): graph.value(
            metric, TR.measurementValue
        ).toPython()
        for metric in graph.objects(record, TR.measurement)
    }


def test_all_sources_participate_and_each_review_cites_its_own_evidence(graph):
    rows = select(graph, "evidence")
    assert len({row.url for row in rows}) == len(set(graph.objects(None, MS.sourceId))) == 14
    assert {row.source for row in rows} == set(graph.subjects(MS.sourceUri, None))
    assert len({row.review for row in rows}) == 5
    for review in graph.subjects(RDF.type, MS.FusionAssessment):
        sources = {row.source for row in rows if row.review == review}
        assert sources == set(graph.objects(review, MS.usesSource))
        assert sources == set(graph.objects(review, CORE.hasSource))
    assert set(graph.subjects(MS.reportedBy, None)) == set(graph.objects(None, MS.usesObservation))


def test_opposing_statements_share_a_publication_but_keep_their_speakers(graph):
    rows = [r for r in select(graph, "evidence") if r.source == SC.scmp]
    assert len(rows) == 2
    assert {(str(r.origin), measurements(graph, r.record)["expulsionClaim"]) for r in rows} == {
        ("Hải cảnh Trung Quốc", True),
        ("Tuần duyên Philippines", False),
    }
    assert all(str(r.status) == "review_required" for r in rows)
    assert graph.value(SC.initial, MS.sourceRecordKey) != graph.value(SC.denial, MS.sourceRecordKey)
    assert str(graph.value(SC.sanday, CORE.externalId)) == "MMOV 3002"


def test_two_articles_do_not_double_the_delivery_or_absorb_the_previous_trip(graph):
    assert [
        (r.trip, int(r.boats), int(r.litres), int(r.reports)) for r in select(graph, "supplies")
    ] == [
        (SC.previous, 21, 14000, 1),
        (SC.mission, 44, 44900, 2),
    ]
    # A conflicting figure must remain a separate row for review.
    boats = next(
        m
        for m in graph.objects(SC.repeatDelivery, DCTERMS.hasPart)
        if str(graph.value(m, TR.measurementName)) == "boats"
    )
    graph.set((boats, TR.measurementValue, Literal(45)))
    current = [r for r in select(graph, "supplies") if r.trip == SC.mission]
    assert {(int(r.boats), int(r.reports)) for r in current} == {(44, 1), (45, 1)}


def test_only_same_event_evidence_supports_the_barrier(graph):
    assert set(graph.objects(SC.presence, MS.usesObservation)) == {SC.buoys, SC.image}
    assert str(graph.value(SC.presence, MS.assessmentStatus)) == "corroborated"
    assert str(graph.value(SC.image, DCTERMS.date)) == "2024-02-22"
    assert str(graph.value(SC.image, DCTERMS.type)) == "publication"
    assert graph.value(SC.image, CORE.atTime).toPython().day == 26
    assert str(graph.value(SC.coverage, MS.assessmentStatus)) == "rejected"
    assert measurements(graph, SC.radarResult)["coversReferencePoint"] is False
    assert (
        graph.value(SC.rain, CORE.endTime).toPython()
        < graph.value(SC.buoys, CORE.atTime).toPython()
    )


def test_signal_context_is_separate_from_the_reported_ais_interruption(graph):
    start = graph.value(SC.buoys, CORE.atTime).toPython()
    gap = graph.value(SC.ais, CORE.atTime).toPython()
    assert gap - start == timedelta(minutes=74)
    assert measurements(graph, SC.gnssResult) == {"count_good_aircraft": 2, "count_bad_aircraft": 0}
    assert measurements(graph, SC.weatherResult) == {"Kp": Decimal("1.667")}
    for obs in (SC.gnss, SC.weather):
        assert (
            graph.value(obs, CORE.atTime).toPython()
            <= gap
            < graph.value(obs, CORE.endTime).toPython()
        )
        assert str(graph.value(obs, MS.interpretationStatus)) == "context_only"
        assert graph.value(obs, CORE.observes) != SC.sanday
    assert str(graph.value(SC.signal, MS.assessmentStatus)) == "review_required"
