"""Read-only, independent case files for the console."""

from __future__ import annotations

import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from rdflib import DCTERMS, PROV, RDF, RDFS, Graph, Namespace, URIRef

from foundry import namespaces
from tools import replay_truong_sa, report_quang_nam, report_scarborough

router = APIRouter(prefix="/case-studies", tags=["case studies"])
FILES = {
    "scarborough-2024": report_scarborough.CASE / "incident.ttl",
    "quang-nam-2023": report_quang_nam.CASE / "rescue.ttl",
    "ts-17": replay_truong_sa.CASE / "water_delivery.ttl",
}
CORE = Namespace(namespaces.CORE_ONTOLOGY_NS)
MS = Namespace(namespaces.MULTISENSOR_DOMAIN_NS)
TR = Namespace(namespaces.TRACKING_DOMAIN_NS)
CLAIM = Namespace(namespaces.ASSERTION_MIDDLE_NS)


def _path(case_id: str) -> Path:
    if case_id not in FILES:
        raise HTTPException(404, "Unknown case study")
    return FILES[case_id]


def _key(node: URIRef) -> str:
    """Short key inside one fixture only. Preserve full IRIs in the API."""
    return str(node).rsplit("/", 1)[-1].rsplit(":", 1)[-1].rsplit("#", 1)[-1]


def _text(value) -> str:
    return "" if value is None else str(value)


def _records(g: Graph, simulated: bool) -> tuple[dict, dict]:
    sources = {}
    records = {}
    providers = set(g.subjects(MS.sourceId)) | set(g.subjects(RDF.type, CORE.Source))
    for provider in sorted(providers):
        sources[_key(provider)] = {
            "iri": str(provider),
            "name": str(g.value(provider, CORE.name)),
            "types": sorted(map(_key, g.objects(provider, RDF.type))),
            "issued": _text(g.value(provider, DCTERMS.issued)),
        }

    # Date-only references and the TS-17 roster are not timed observations.
    notes = set(g.objects(None, DCTERMS.references)) | set(g.subjects(RDF.type, CORE.Source))
    for item in sorted(notes | set(g.subjects(MS.reportedBy))):
        provider = g.value(item, MS.reportedBy)
        observed = provider is not None
        result = g.value(None, TR.resultOf, item) if observed else item
        if not observed:
            provider = item if item in providers else g.value(item, CORE.hasSource)
        link = g.value(item, DCTERMS.source) or g.value(provider, MS.sourceUri)
        asset = g.value(item, MS.hasAsset)
        author = g.value(result, PROV.wasAttributedTo)
        targets = g.objects(item, CORE.observes if observed else CORE.describes)
        metrics = g.objects(result, TR.measurement if observed else DCTERMS.hasPart)
        records[_key(item)] = {
            "iri": str(item),
            "source": _key(provider),
            "key": _text(g.value(item, MS.sourceRecordKey) or g.value(item, CORE.externalId)),
            "url": str(link) if not simulated and str(link).startswith("https://") else "",
            "kind": "observation" if observed else "reference",
            "status": _text(g.value(item, MS.interpretationStatus)),
            "time": _text(g.value(item, CORE.atTime)),
            "issued": _text(g.value(item, DCTERMS.issued) or g.value(provider, DCTERMS.issued)),
            "basis": _text(g.value(item, DCTERMS.type)),
            "date": _text(g.value(item, DCTERMS.date)),
            "recorded": _text(g.value(result, CORE.recordedAt)),
            "origin": _text(g.value(author, CORE.name)) if author else "",
            "originId": _key(author) if author else "",
            "description": _text(
                g.value(result, DCTERMS.description)
                or g.value(item, RDFS.comment)
                or (g.value(asset, RDFS.comment) if asset else None)
                or g.value(provider, DCTERMS.description)
            ),
            "entities": sorted(map(_key, targets)),
            "values": {
                str(g.value(m, TR.measurementName)): str(g.value(m, TR.measurementValue))
                for m in sorted(metrics, key=lambda m: str(g.value(m, TR.measurementName)))
            },
        }
    return sources, records


def _relationships(g: Graph, labels: dict) -> tuple[dict, list]:
    entities = {}
    for node, kind in g.subject_objects(RDF.type):
        if _key(kind) not in {
            "Organization",
            "Country",
            "Vessel",
            "Activity",
            "Event",
            "PhysicalObject",
            "Location",
            "Facility",
            "InformationObject",
        }:
            continue
        name = labels.get(_key(node)) or g.value(node, CORE.name) or g.value(node, CORE.externalId)
        if name:
            entities[_key(node)] = {
                "iri": str(node),
                "name": str(name),
                "type": _key(kind),
                "code": _text(g.value(node, CORE.externalId)),
                "aliases": sorted(map(str, g.objects(node, CORE.alias))),
                "sources": sorted(map(_key, g.objects(node, CORE.hasSource))),
            }
    edges = []
    for predicate in (
        CORE.operates,
        CORE.locatedAt,
        CORE.partOf,
        CORE.hasParticipant,
        CORE.describes,
    ):
        for a, b in sorted(g.subject_objects(predicate)):
            if _key(a) in entities and _key(b) in entities:
                edges.append({"from": _key(a), "relation": _key(predicate), "to": _key(b)})
    for claim in sorted(g.subjects(RDF.type, CLAIM.Assertion)):
        if str(g.value(claim, CLAIM.status)) == "asserted":
            edges.append(
                {
                    "from": _key(g.value(claim, CORE.describes)),
                    "relation": _key(g.value(claim, CLAIM.predicate)),
                    "to": _key(g.value(claim, CLAIM.hasObject)),
                    "recorded": str(g.value(claim, CORE.recordedAt)),
                }
            )
    return dict(sorted(entities.items())), edges


def _reviews(g: Graph) -> dict:
    reviews = {}
    for review in sorted(g.subjects(RDF.type, MS.FusionAssessment)):
        refs = set(g.objects(review, MS.usesObservation)) | set(
            g.objects(review, DCTERMS.references)
        )
        refs.update(s for s in g.objects(review, CORE.hasSource) if (s, RDF.type, CORE.Source) in g)
        reviews[_key(review)] = {
            "name": str(g.value(review, CORE.name)),
            "method": str(g.value(review, MS.fusionMethod)),
            "status": str(g.value(review, MS.assessmentStatus)),
            "finding": _text(g.value(review, DCTERMS.description)),
            "recorded": _text(g.value(review, CORE.recordedAt)),
            "records": sorted(map(_key, refs)),
        }
    return reviews


def _tables(case_id: str, graph: Graph) -> list[dict]:
    """Use the exact same comparisons and time cutoffs as the CLI reports."""
    if case_id == "scarborough-2024":
        return [
            {
                "title": "Hai chuyến tiếp tế theo BFAR",
                "headers": ["Chuyến", "Tàu cá", "Dầu (lít)", "Bản tin"],
                "rows": [
                    [str(r.name), int(r.boats), int(r.litres), int(r.reports)]
                    for r in report_scarborough.select(graph, "supplies")
                ],
            }
        ]
    if case_id == "quang-nam-2023":
        return [
            {
                "title": "Hai lần cứu người",
                "headers": ["Tàu gặp nạn", "Tàu ứng cứu", "Trên tàu", "Được cứu", "Mất tích"],
                "rows": [
                    [
                        str(r.lostBoat),
                        str(r.rescueBoat),
                        int(r.aboard),
                        int(r.rescued),
                        int(r.missing),
                    ]
                    for r in report_quang_nam.select(graph, "pairs")
                ],
            },
            {
                "title": "Người sống sót trên bảy tàu ngày 18/10",
                "headers": ["Tàu hỗ trợ", "Số người"],
                "rows": [
                    [str(r.boat), int(r.people)] for r in report_quang_nam.select(graph, "hosts")
                ],
            },
        ]
    tables = []
    for shift in replay_truong_sa.SHIFTS:
        cutoff = replay_truong_sa.cutoff_at(shift)
        rows, candidates = replay_truong_sa.snapshot(graph, cutoff)
        approved = sum(int(r.litres) for r in rows if str(r.status) == "corroborated")
        tables.append(
            {
                "clock": shift,
                "cutoff": str(cutoff),
                "candidates": [
                    {"team": str(r.team), "code": str(r.code), "alias": str(r.heard)}
                    for r in candidates
                    if any(row.lot == r.lot and str(row.status) == "unmatched" for row in rows)
                ],
                "title": f"Đã duyệt {approved} lít nước",
                "headers": ["Lô", "Phiếu", "Tàu nhận", "Lít", "Trạng thái"],
                "rows": [
                    [str(r.lot), _text(r.receipt), _text(r.recipient), int(r.litres), str(r.status)]
                    for r in rows
                ],
            }
        )
    return tables


def _story(path: Path) -> dict:
    return json.loads(path.with_name("story.json").read_text(encoding="utf-8"))


def _timing(at: str, available: str) -> str:
    """Compare local civil days without inferring midnight for a day-only citation."""
    if not available:
        return "unknown"
    if len(at) == 10 or len(available) == 10:
        if len(at) > 10 and available == at[:10]:
            return "unknown"
        return "later" if available[:10] > at[:10] else "available"
    return (
        "later" if datetime.fromisoformat(available) > datetime.fromisoformat(at) else "available"
    )


def _frame(step: dict, records: dict, entities: dict, edges: list) -> dict:
    """Project just the cited records and adjacent RDF relations for one story beat."""
    at = step["at"]
    related = set(step["related"])
    subjects = set()
    links = []
    timing = {}
    for key in step["records"]:
        item = records[key]
        publication = item["time"] if item["basis"] == "publication" else item["issued"]
        timing[key] = _timing(at, item["recorded"] or publication)
        targets = [(node, "describes") for node in item["entities"]]
        if item["originId"]:
            targets.append((item["originId"], "attributedTo"))
        # A cited roster code does not by itself establish participation.
        for field in ("enteredCode", "recipientCode"):
            if code := item["values"].get(field):
                matches = [
                    node
                    for node, entity in entities.items()
                    if entity["type"] == "Vessel" and entity["code"] == code
                ]
                if len(matches) == 1:
                    targets.append((matches[0], field))
        if not targets:
            # TS-17's roster is a source of identity data, not a vessel observation.
            targets = [
                (node, "listed")
                for node in sorted(related)
                if item["source"] in entities[node]["sources"]
            ]
        for target, relation in targets:
            subjects.add(target)
            links.append({"record": key, "entity": target, "relation": relation})
    nodes = subjects | related
    relations = [
        edge
        for edge in edges
        if edge["from"] in nodes
        and edge["to"] in nodes
        and (not edge.get("recorded") or _timing(at, edge["recorded"]) == "available")
    ]
    return {"links": links, "relations": relations, "timing": timing}


@router.get("")
def list_cases() -> list[dict]:
    """List only curated cases without executing queries."""
    cases = []
    for key, path in FILES.items():
        story = _story(path)
        fields = ("name", "period", "simulated", "category")
        anchor = story["places"][story["anchor"]]
        cases.append({"id": key, "anchor": anchor, **{k: story[k] for k in fields}})
    return cases


@router.get("/{case_id}")
@lru_cache(maxsize=len(FILES))
def case_detail(case_id: str) -> dict:
    """Return a self-contained view built from one local RDF graph."""
    path = _path(case_id)
    story = _story(path)
    graph = Graph().parse(path)
    sources, records = _records(graph, story["simulated"])
    entities, edges = _relationships(graph, story.pop("labels", {}))
    for step in story["timeline"]:
        step["frame"] = _frame(step, records, entities, edges)
    story["anchor"] = story["places"][story["anchor"]]
    return {
        "id": case_id,
        **story,
        "sources": sources,
        "records": records,
        "reviews": _reviews(graph),
        "entities": entities,
        "edges": edges,
        "tables": _tables(case_id, graph),
        "triples": len(graph),
    }


@router.get("/{case_id}/rdf")
def case_rdf(case_id: str) -> FileResponse:
    """Download the original Turtle fixture without the editorial layer."""
    return FileResponse(_path(case_id), media_type="text/turtle", filename=f"{case_id}.ttl")
