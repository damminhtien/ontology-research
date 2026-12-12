"""Offline contract for the fictional TS-17 handovers."""

from __future__ import annotations

import hashlib

import pytest
from ontology_utils import find_module_files, materialize_type_closure
from rdflib import OWL, RDF, RDFS, Graph, Literal, Namespace

from foundry import namespaces
from tools.replay_truong_sa import CASE, cutoff_at, select, snapshot
from tools.validate import load

TS = Namespace("https://data.example/truong-sa/ts17/")
CORE = Namespace(namespaces.CORE_ONTOLOGY_NS)
MS = Namespace(namespaces.MULTISENSOR_DOMAIN_NS)
TR = Namespace(namespaces.TRACKING_DOMAIN_NS)
MAR = Namespace(namespaces.MARITIME_DOMAIN_NS)


@pytest.fixture
def graph() -> Graph:
    return Graph().parse(CASE / "water_delivery.ttl")


def test_sources_and_evidence_are_scoped_to_each_review(graph):
    graph += load(find_module_files())
    materialize_type_closure(graph)
    assert len(set(graph.subjects(RDF.type, CORE.Organization))) == 3
    assert len(set(graph.subjects(RDF.type, MAR.Vessel))) == 6
    assert len(set(graph.subjects(RDF.type, CORE.Source))) == 10
    assert not list(graph.triples((None, OWL.sameAs, None)))
    observations = set(graph.subjects(RDF.type, MS.MultisensorObservation))
    assert len(observations) == 14
    assert observations == set(graph.objects(None, MS.usesObservation))
    for review in graph.subjects(RDF.type, MS.FusionAssessment):
        used = set(graph.objects(review, MS.usesObservation))
        sources = {graph.value(obs, MS.reportedBy) for obs in used}
        assert sources == set(graph.objects(review, MS.usesSource))
        assert sources | {TS.roster} == set(graph.objects(review, CORE.hasSource))
        for obs in used:
            result = graph.value(predicate=TR.resultOf, object=obs, any=False)
            assert result is not None
            recorded = graph.value(result, CORE.recordedAt)
            assert graph.value(obs, CORE.atTime) <= recorded <= graph.value(review, CORE.recordedAt)
    assets = set(graph.objects(None, MS.hasAsset))
    assert len(assets) == 3
    for asset in assets:
        text = str(graph.value(asset, RDFS.comment))
        assert hashlib.sha256(text.encode()).hexdigest() == str(graph.value(asset, MS.contentHash))


def test_morning_call_leaves_two_candidates_and_no_recipient(graph):
    rows, candidates = snapshot(graph, cutoff_at("10:00"))
    assert [(str(c.entered), str(c.code)) for c in candidates] == [
        ("BM-02", "BM-02"),
        ("BM-02", "LH-02"),
    ]
    assert [str(row.lot) for row in rows] == ["TS17-A", "TS17-B"]
    assert str(rows[0].recipient) == "BM-01"
    assert str(rows[0].status) == "corroborated"
    assert rows[1].receipt is None and rows[1].recipient is None
    assert (TS.openB, MS.supportsAssertion, None) not in graph
    assert (TS.bm02, CORE.participatesIn, TS.handoverB) not in graph


@pytest.mark.parametrize(
    ("clock", "status", "litres"),
    [
        ("13:39", "unmatched", 240),
        ("13:40", "review_required", 240),
        ("14:04", "review_required", 240),
        ("14:05", "corroborated", 400),
    ],
)
def test_receipt_and_approval_have_distinct_recorded_times(graph, clock, status, litres):
    rows, _ = snapshot(graph, cutoff_at(clock))
    assert len(rows) == 2
    assert str(rows[1].status) == status
    if status != "unmatched":
        assert str(rows[1].receipt) == "PL/09"
        assert str(rows[1].recipient) == "LH-02"
        assert str(rows[1].team) == "Khảo sát Lam Hải"
    assert sum(int(r.litres) for r in rows if str(r.status) == "corroborated") == litres


@pytest.mark.parametrize(
    ("field", "value", "status"),
    [
        ("canCount", 7, "unmatched"),
        ("seal", "N-999", "unmatched"),
        ("recipientCode", "BM-02", "review_required"),
    ],
)
def test_changed_receipt_cannot_reuse_the_recorded_approval(graph, field, value, status):
    measurement = next(
        m
        for m in graph.objects(TS.inBResult, TR.measurement)
        if (m, TR.measurementName, Literal(field)) in graph
    )
    graph.set((measurement, TR.measurementValue, Literal(value)))
    rows, _ = snapshot(graph, cutoff_at("14:05"))
    assert str(rows[1].status) == status


def test_conflicting_roster_code_keeps_lot_unresolved(graph):
    graph.set((TS.bm02, CORE.externalId, Literal("LH-02")))
    rows, _ = snapshot(graph, cutoff_at("14:05"))
    assert len(rows) == 2
    assert rows[1].recipient is None
    assert str(rows[1].status) == "unmatched"


def test_second_receipt_for_one_seal_only_blocks_from_its_arrival(graph):
    graph.add((TS.extra, MS.reportedBy, TS.receipts))
    graph.add((TS.extra, CORE.observes, TS.run))
    graph.add((TS.extraResult, TR.resultOf, TS.extra))
    graph.add((TS.extraResult, CORE.recordedAt, cutoff_at("14:06")))
    for field in graph.objects(TS.inBResult, TR.measurement):
        graph.add((TS.extraResult, TR.measurement, field))
    assert str(select(graph, "deliveries", cutoff_at("14:05"))[1].status) == "corroborated"
    assert str(select(graph, "deliveries", cutoff_at("14:06"))[1].status) == "unmatched"


def test_ledger_orders_records_by_arrival_and_covers_all_ten_sources(graph):
    before = select(graph, "evidence", cutoff_at("13:39"))
    after = select(graph, "evidence", cutoff_at("13:40"))
    assert len(after) == 15  # One roster and fourteen observations.
    assert len({r.source for r in after}) == 10
    assert before == after[:-1]
    assert str(after[-1].key) == "PL/09"
    assert after[-1].observed == cutoff_at("09:12")
    assert after[-1].available == cutoff_at("13:40")
