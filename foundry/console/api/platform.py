"""Semantic Data Management Platform API.

Powers the 10-feature platform workspaces by reusing the existing semantic core
(Parquet lake manifest, ReadModel, IdentityService, RDFLib, pyshacl, and
append-only EventLog).
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel
from pyshacl import validate as shacl_validate
from rdflib import Graph

REPO_ROOT = Path(__file__).resolve().parents[3]
for _path in (REPO_ROOT / "tools", REPO_ROOT):
    if _path.as_posix() not in sys.path:
        sys.path.insert(0, _path.as_posix())

import manage_ontology as mgmt  # noqa: E402
from cq_runner import run_competency_queries  # noqa: E402
from ontology_utils import describe_classes, describe_properties  # noqa: E402

from foundry.console.api.admin import (  # noqa: E402
    _admin_identity,
    _admin_log_path,
    _check_read_token,
    _check_token,
    _persist_to_lake,
)
from foundry.console.api.monitor import _validation_graphs  # noqa: E402
from foundry.console.api.projection import _read_model, reset_cache  # noqa: E402
from foundry.console.api.provenance_access import (  # noqa: E402
    ProvenanceScope,
    provenance_scope,
    visible_source_ids,
)
from foundry.console.local_auth import CONSOLE_SESSION_COOKIE  # noqa: E402
from foundry.events import (  # noqa: E402
    EVENT_TYPE_ENTITY_CREATED,
    EVENT_TYPE_REVIEW_QUEUED,
    EVENT_TYPE_REVIEW_RESOLVED,
    EventLog,
    make_event,
)
from foundry.lake import MANIFEST_NAME, LakeError, LakeWriter, default_lake_root  # noqa: E402
from foundry.paths import data_root  # noqa: E402
from foundry.production_validation import load_canonical_validation_status  # noqa: E402
from foundry.readmodel import ReadModelStore  # noqa: E402

router = APIRouter(prefix="/platform", tags=["platform"])
GEOSPATIAL_QUALITY_PAGE_SIZE = 2000


class DraftValidateRequest(BaseModel):
    """Request payload for validating a Turtle/SHACL ontology draft."""

    turtle: str
    validate_shacl: bool = True


class CurationAssertRequest(BaseModel):
    """Request payload for committing a curated entity and assertion."""

    entity_name: str
    entity_type: str = "Platform"
    predicate: str = "core:relatedTo"
    object_value: str
    source_id: str = "console-curation"
    evidence: str = ""
    valid_from: str = ""
    actor: str = "console-curator"


class MappingDryRunRequest(BaseModel):
    """Request payload for dry-run validating source field mappings."""

    target_class: str
    mappings: list[dict[str, str]]
    sample_rows: list[dict[str, str]]


class QueryBuilderRequest(BaseModel):
    """Request payload for executing a structured visual semantic query."""

    entity_type: str = ""
    name_contains: str = ""
    source_id: str = ""
    limit: int = 50
    offset: int = 0


@router.get("/catalog")
def platform_catalog(include_checksum: bool = False) -> dict:
    """Feature 01: Data Catalog & Lake Explorer (metadata projection, no full lake scan)."""
    lake_root = default_lake_root()
    manifest_file = lake_root / MANIFEST_NAME
    partitions: list[dict] = []
    parquet_bytes: int | None = None
    total_lake_rows: int | None = None

    if manifest_file.exists():
        try:
            entries = LakeWriter(lake_root).read_manifest_metadata()
            parquet_bytes, total_lake_rows = 0, 0
            for lake_file in entries:
                entry = lake_file.to_dict()
                row_count = int(entry.get("rows", 0))
                byte_count = int(entry.get("bytes", 0))
                parquet_bytes += byte_count
                total_lake_rows += row_count
                rel_path = str(entry.get("path", ""))
                part = rel_path.split("/")[0] if "/" in rel_path else "default"
                partitions.append(
                    {
                        "partition": part,
                        "path": rel_path,
                        "rows": row_count,
                        "bytes": byte_count,
                        "min_occurred_at": entry.get("min_occurred_at"),
                        "max_occurred_at": entry.get("max_occurred_at"),
                        "written_at": entry.get("written_at"),
                    }
                )
        except (LakeError, OSError, ValueError, TypeError):
            partitions = []
            parquet_bytes, total_lake_rows = None, None

    log_path = _admin_log_path()
    log = EventLog(log_path)
    raw_bytes = sum(size for _path, size, _mtime in log.fingerprint())
    total_events, recent = log.recent_events(limit=25)
    model = _read_model()
    stats = model.stats()
    geo_page = model.geospatial_positions_page(limit=500, offset=0)

    sources_map: dict[str, dict] = {}
    for pos in geo_page.items:
        for src in pos.get("source_ids", ()):
            bucket = sources_map.setdefault(
                src,
                {"source_id": src, "records": 0, "latest_observed_at": pos.get("observed_at")},
            )
            bucket["records"] += 1

    checksum = log.content_sha256() if include_checksum else None

    return {
        "datasets": [
            {
                "id": "canonical-event-log",
                "name": "Canonical Event Log (JSONL)",
                "format": "jsonl",
                "records": total_events,
                "bytes": raw_bytes,
                "path": log_path.as_posix(),
                "status": "active" if total_events else "empty" if total_events == 0 else "unknown",
            },
            {
                "id": "parquet-lake",
                "name": "Parquet Columnar Lake (zstd)",
                "format": "parquet",
                "records": total_lake_rows,
                "bytes": parquet_bytes,
                "path": lake_root.as_posix(),
                "status": (
                    "unknown" if parquet_bytes is None else "active" if partitions else "empty"
                ),
            },
            {
                "id": "read-model-projection",
                "name": "CQRS Read-Model Projection",
                "format": "postgresql" if hasattr(model, "database") else "memory",
                "records": stats.get("entities", 0),
                "bytes": None,
                "path": "projection://read-model",
                "status": "active",
            },
        ],
        "partitions": partitions[:100],
        "sources": sorted(sources_map.values(), key=lambda s: -s["records"]),
        "sources_scope": {
            "kind": "geospatial_first_page",
            "sample_size": len(geo_page.items),
            "total_positions": geo_page.total,
        },
        "summary": {
            "total_entities": stats.get("entities", 0),
            "total_assertions": stats.get("assertions", 0),
            "total_locations": geo_page.total,
            "raw_bytes": raw_bytes,
            "parquet_bytes": parquet_bytes,
            "snapshot_checksum": checksum["sha256"] if checksum else None,
            "snapshot_checksum_scope": "committed event-log bytes" if checksum else "not_evaluated",
            "snapshot_checksum_sequence": checksum["last_sequence"] if checksum else None,
        },
        "preview_events": [
            {
                "event_id": e.event_id,
                "event_type": e.event_type,
                "occurred_at": e.occurred_at,
                "payload_keys": sorted(e.payload.keys()),
            }
            for e in recent[:10]
        ],
    }


def _geospatial_quality_counts(model: ReadModelStore) -> tuple[int, int, int, list[dict]]:
    """Count provenance and conflicts across every located observation."""
    offset = 0
    evaluated = 0
    with_sources = 0
    conflicts = 0
    conflict_examples = []

    while True:
        page = model.geospatial_positions_page(
            limit=GEOSPATIAL_QUALITY_PAGE_SIZE,
            offset=offset,
        )
        for position in page.items:
            evaluated += 1
            if position.get("source_ids"):
                with_sources += 1
            if position.get("location_conflict"):
                conflicts += 1
                if len(conflict_examples) < 50:
                    conflict_examples.append(position)

        if not page.has_more or not page.items:
            break
        offset += len(page.items)

    return evaluated, with_sources, conflicts, conflict_examples


@router.get("/quality")
def platform_quality() -> dict:
    """Feature 02: Production Data Quality Center with explicit formula denominators."""
    log = EventLog(_admin_log_path())
    identity, _ = _admin_identity(log)
    model = _read_model()
    stats = model.stats()
    located_count, _, conflict_count, conflicts = _geospatial_quality_counts(model)

    entity_ids = list(identity.store.entity_ids())
    total_entities = len(entity_ids)
    with_aliases = 0
    with_external_ids = 0
    assertion_summary = model.quality_assertion_summary()
    linked_ids = assertion_summary["linked_entity_ids"]
    isolated_entities = []

    for eid in entity_ids:
        rec = identity.store.get(eid)
        if rec is None:
            continue
        if rec.aliases:
            with_aliases += 1
        if any(rec.external_ids.values()):
            with_external_ids += 1
        if eid not in linked_ids:
            isolated_entities.append({"entity_id": eid, "entity_type": rec.entity_type})

    total_assertions = max(int(stats.get("assertions", 0)), 0)
    data_graph, shapes_graph, _data_files, _shapes_files = _validation_graphs()
    conforms, _report_graph, _report_text = shacl_validate(
        data_graph, shacl_graph=shapes_graph, inference="rdfs"
    )
    cq_results = run_competency_queries()
    cq_passed = sum(1 for r in cq_results if r.get("passed"))

    queued = set()
    for event in log.iter_all():
        if event.event_type == EVENT_TYPE_REVIEW_QUEUED:
            queued.add(event.event_id)
        elif event.event_type == EVENT_TYPE_REVIEW_RESOLVED:
            queued.discard(event.payload.get("review_event_id"))

    def _ratio(num: int, den: int) -> float | None:
        return round(num / den, 4) if den > 0 else None

    metrics = [
        {
            "key": "completeness",
            "label": "Entity Name Coverage",
            "value": _ratio(with_aliases, total_entities),
            "numerator": with_aliases,
            "denominator": total_entities,
            "formula": "Entities with canonical name/alias / Total entities",
        },
        {
            "key": "conformance",
            "label": "Fixture SHACL Conformance",
            "value": 1.0 if conforms else 0.0,
            "numerator": 1 if conforms else 0,
            "denominator": 1,
            "formula": "SHACL validation gate status",
        },
        {
            "key": "provenance",
            "label": "Provenance Coverage",
            "value": _ratio(assertion_summary["with_sources"], assertion_summary["assertions"]),
            "numerator": assertion_summary["with_sources"],
            "denominator": assertion_summary["assertions"],
            "formula": "Active assertions with source_ids / All active assertions",
        },
        {
            "key": "identity_resolution",
            "label": "Identity Binding Rate",
            "value": _ratio(with_external_ids, total_entities),
            "numerator": with_external_ids,
            "denominator": total_entities,
            "formula": "Entities with external IDs / Total entities",
        },
        {
            "key": "contradiction",
            "label": "Location Contradiction Rate",
            "value": round(conflict_count / located_count, 4) if located_count else None,
            "numerator": conflict_count,
            "denominator": located_count,
            "formula": "Conflicting locations / All located observations",
        },
        {
            "key": "cq_pass_rate",
            "label": "CQ Pass Rate",
            "value": _ratio(cq_passed, len(cq_results)),
            "numerator": cq_passed,
            "denominator": len(cq_results),
            "formula": "CQ passed / CQ executed",
        },
    ]

    projection_sequence = model.checkpoint_sequence
    event_log_head = log.last_sequence
    canonical = load_canonical_validation_status(
        _admin_log_path(), data_root() / "quality" / "canonical-shacl.json"
    )
    production_status = (
        "failed"
        if canonical["status"] == "failed"
        else "incomplete"
        if canonical["status"] == "passed"
        else "not_evaluated"
    )
    return {
        "overall_conforms": False if production_status == "failed" else None,
        "projection": {
            "checkpoint_sequence": projection_sequence,
            "event_log_head": event_log_head,
            "status": (
                "unknown"
                if projection_sequence is None
                else "current"
                if projection_sequence == event_log_head
                else "stale"
                if projection_sequence < event_log_head
                else "inconsistent"
            ),
        },
        "validation": {
            "schema": {"status": "not_evaluated"},
            "fixtures": {"status": "passed" if conforms else "failed"},
            "production": {"status": production_status, "canonical_event_log": canonical},
        },
        "metrics": metrics,
        "issues": {
            "location_conflicts": conflicts[:50],
            "location_conflict_count": conflict_count,
            "isolated_entities": isolated_entities[:50],
            "isolated_entity_count": len(isolated_entities),
            "review_backlog": len(queued),
        },
        "summary": {
            "total_entities": total_entities,
            "total_assertions": total_assertions,
            "located_entities": located_count,
        },
    }


@router.get("/graph/explore")
def platform_graph_explore(
    entity_id: str = Query(default="", max_length=500),
    limit: Annotated[int, Query(ge=5, le=200)] = 60,
) -> dict:
    """Feature 03: Knowledge Graph Explorer with lazy node/edge expansion."""
    log = EventLog(_admin_log_path())
    identity, _ = _admin_identity(log)
    model = _read_model()

    nodes: list[dict] = []
    links: list[dict] = []
    seen_nodes: set[str] = set()

    def _add_node(nid: str, label: str, group: str) -> None:
        if nid in seen_nodes:
            return
        seen_nodes.add(nid)
        nodes.append({"id": nid, "label": label, "group": group})

    entity_ids = list(identity.store.entity_ids())
    seeds = [entity_id] if entity_id and identity.knows(entity_id) else entity_ids[: min(limit, 25)]

    for eid in seeds:
        rec = identity.store.get(eid)
        if rec is None:
            continue
        label = sorted(rec.aliases)[0] if rec.aliases else eid
        _add_node(eid, label, rec.entity_type)

        loc = model.current_location(eid)
        if loc:
            _add_node(loc.location_uri, loc.location_uri.split(":")[-1], "Location")
            links.append(
                {
                    "source": eid,
                    "target": loc.location_uri,
                    "predicate": "locatedAt",
                    "kind": "asserted",
                }
            )
        for src, ext_vals in rec.external_ids.items():
            for ext in sorted(ext_vals)[:3]:
                ext_node = f"ext:{src}:{ext}"
                _add_node(ext_node, f"{src}:{ext}", "ExternalID")
                links.append(
                    {
                        "source": eid,
                        "target": ext_node,
                        "predicate": "externalIdBound",
                        "kind": "inferred",
                    }
                )
        if len(nodes) >= limit:
            break

    return {"nodes": nodes, "links": links, "total_entities": len(entity_ids)}


@router.get("/studio/schema")
def platform_studio_schema() -> dict:
    """Feature 04: Ontology Studio schema & module Turtle loader."""
    modules = []
    for status in mgmt.collect_version_status():
        path = REPO_ROOT / status["file"]
        graph = mgmt.load_graph(path)
        modules.append(
            {
                "name": status["module"],
                "file": status["file"],
                "version": status["declared_version"],
                "classes": len(describe_classes(graph)),
                "properties": len(describe_properties(graph)),
                "turtle": path.read_text(encoding="utf-8") if path.exists() else "",
            }
        )
    return {"modules": modules}


@router.post("/studio/validate-draft")
def platform_studio_validate_draft(request: DraftValidateRequest) -> dict:
    """Feature 04: Parse Turtle draft and validate against active SHACL shapes."""
    start = time.perf_counter()
    draft_graph = Graph()
    try:
        draft_graph.parse(data=request.turtle, format="turtle")
    except Exception as exc:
        return {
            "syntax_valid": False,
            "conforms": False,
            "triples": 0,
            "error": str(exc),
            "duration_ms": round((time.perf_counter() - start) * 1000, 2),
        }

    conforms = True
    summary = "Turtle syntax valid."
    if request.validate_shacl:
        _data_graph, shapes_graph, _df, _sf = _validation_graphs()
        conforms, _rg, report_text = shacl_validate(
            draft_graph, shacl_graph=shapes_graph, inference="rdfs"
        )
        summary = "SHACL conformant." if conforms else report_text

    return {
        "syntax_valid": True,
        "conforms": conforms,
        "triples": len(draft_graph),
        "classes": len(describe_classes(draft_graph)),
        "properties": len(describe_properties(draft_graph)),
        "summary": summary,
        "duration_ms": round((time.perf_counter() - start) * 1000, 2),
    }


@router.get("/lineage/{entity_id:path}")
def platform_lineage(
    entity_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
) -> dict:
    """Feature 05: Data Lineage Explorer (Source -> Record -> Identity -> Event -> Projection)."""
    log = EventLog(_admin_log_path())
    identity, _ = _admin_identity(log)
    model = _read_model()
    canonical_id = identity.merged_into(entity_id) or entity_id

    if not identity.knows(canonical_id):
        raise HTTPException(status_code=404, detail=f"Entity not found: {entity_id}")

    rec = identity.store.get(canonical_id)
    loc = model.current_location(canonical_id)
    _, recent = log.recent_events(limit=100)
    related_events = []
    for event in recent:
        if canonical_id not in json.dumps(event.payload):
            continue
        payload = _visible_lineage_payload(event.payload, scope)
        if payload is None:
            continue
        related_events.append(
            {
                "event_id": event.event_id,
                "event_type": event.event_type,
                "occurred_at": event.occurred_at,
                "payload": payload,
            }
        )
        if len(related_events) == 20:
            break

    return {
        "entity_id": canonical_id,
        "entity_type": rec.entity_type if rec else "Unknown",
        "aliases": sorted(rec.aliases) if rec else [],
        "external_ids": [
            {"source": s, "external_id": v}
            for s, vals in (rec.external_ids.items() if rec else ())
            for v in sorted(vals)
        ],
        "projection": {
            "location_uri": loc.location_uri if loc else None,
            "observed_at": loc.valid_from if loc else None,
        },
        "events": related_events,
    }


def _visible_lineage_payload(payload: dict, scope: ProvenanceScope) -> dict | None:
    """Redact event provenance unless the caller is scoped to its source."""
    visible = dict(payload)
    source_id = visible.get("source_id")
    if source_id is not None and not scope.allows(source_id):
        return None

    raw_source_ids = visible.get("source_ids")
    if raw_source_ids is not None:
        permitted_source_ids = visible_source_ids(raw_source_ids, scope)
        if raw_source_ids and not permitted_source_ids:
            return None
        visible["source_ids"] = permitted_source_ids

    evidence = visible.get("evidence")
    if isinstance(evidence, list):
        visible["evidence"] = [
            item
            for item in evidence
            if isinstance(item, dict) and scope.allows(item.get("source_id", item.get("source")))
        ]
    elif isinstance(evidence, dict):
        evidence_source = evidence.get("source_id", evidence.get("source"))
        if not scope.allows(evidence_source):
            if not visible.get("source_ids"):
                return None
            visible.pop("evidence")
    elif evidence is not None:
        visible.pop("evidence")

    return visible


@router.get("/resolution/compare")
def platform_resolution_compare(
    request: Request,
    left: str = Query(min_length=1),
    right: str = Query(min_length=1),
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Feature 06: Side-by-side Entity Resolution comparison."""
    _check_read_token(authorization, session_token, request)
    log = EventLog(_admin_log_path())
    identity, _ = _admin_identity(log)
    model = _read_model()

    def _side(eid: str) -> dict:
        canonical = identity.merged_into(eid) or eid
        rec = identity.store.get(canonical)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Entity not found: {eid}")
        loc = model.current_location(canonical)
        return {
            "entity_id": canonical,
            "entity_type": rec.entity_type,
            "aliases": sorted(rec.aliases),
            "external_ids": [
                {"source": s, "external_id": v}
                for s, vals in rec.external_ids.items()
                for v in sorted(vals)
            ],
            "location_uri": loc.location_uri if loc else None,
        }

    left_data = _side(left)
    right_data = _side(right)
    shared_aliases = sorted(set(left_data["aliases"]) & set(right_data["aliases"]))
    same_type = left_data["entity_type"] == right_data["entity_type"]

    return {
        "left": left_data,
        "right": right_data,
        "matching_evidence": {
            "same_entity_type": same_type,
            "shared_aliases": shared_aliases,
            "score": 0.85 if shared_aliases else (0.55 if same_type else 0.15),
        },
    }


@router.post("/curation/assert")
def platform_curation_assert(
    request_body: CurationAssertRequest,
    http_request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Feature 07: Knowledge Curation Studio (append audited entity/assertion event)."""
    _check_token(authorization, session_token, http_request)
    log = EventLog(_admin_log_path())
    entity_hash = hashlib.md5(request_body.entity_name.encode()).hexdigest()
    entity_id = f"urn:world:entity:{entity_hash}"
    event = make_event(
        event_type=EVENT_TYPE_ENTITY_CREATED,
        payload={
            "entity_id": entity_id,
            "entity_type": request_body.entity_type,
            "name": request_body.entity_name,
            "predicate": request_body.predicate,
            "object_value": request_body.object_value,
            "source_id": request_body.source_id,
            "evidence": request_body.evidence,
            "valid_from": request_body.valid_from,
            "actor": request_body.actor,
        },
    )
    log.append(event)
    lake_rows = _persist_to_lake([event])
    reset_cache()
    return {
        "status": "curated",
        "event_id": event.event_id,
        "entity_id": entity_id,
        "lake_rows": lake_rows,
    }


@router.get("/mapping/templates")
def platform_mapping_templates() -> dict:
    """Feature 08: Ontology Mapping Studio source schema templates."""
    return {
        "templates": [
            {
                "id": "ais-vessel-csv",
                "name": "AIS Vessel Telemetry (CSV/JSON)",
                "target_class": "maritime:Vessel",
                "fields": ["mmsi", "vessel_name", "lat", "lon", "sog", "cog", "flag"],
                "suggested_mappings": [
                    {"source": "mmsi", "property": "maritime:mmsi", "transform": "string"},
                    {"source": "vessel_name", "property": "core:name", "transform": "trim"},
                    {"source": "lat", "property": "geo:lat", "transform": "float"},
                    {"source": "lon", "property": "geo:long", "transform": "float"},
                ],
            },
            {
                "id": "osint-facility-json",
                "name": "OSINT Port & Facility Feed (JSON)",
                "target_class": "core:Facility",
                "fields": ["facility_id", "title", "country", "wkt_point", "source_url"],
                "suggested_mappings": [
                    {"source": "title", "property": "core:name", "transform": "trim"},
                    {"source": "wkt_point", "property": "geo:asWKT", "transform": "wkt"},
                    {"source": "source_url", "property": "dcterms:source", "transform": "uri"},
                ],
            },
        ]
    }


@router.post("/mapping/dry-run")
def platform_mapping_dry_run(body: MappingDryRunRequest) -> dict:
    """Feature 08: Validate mapped rows against target class & field completeness."""
    preview = []
    errors = []
    for idx, row in enumerate(body.sample_rows[:25]):
        mapped_obj = {"@type": body.target_class}
        for rule in body.mappings:
            src = rule.get("source", "")
            prop = rule.get("property", "")
            if not src or not prop:
                continue
            val = row.get(src)
            if val is None or val == "":
                errors.append(f"Row {idx + 1}: missing source field '{src}' -> '{prop}'")
            else:
                mapped_obj[prop] = val
        preview.append(mapped_obj)
    return {
        "valid": len(errors) == 0,
        "rows_evaluated": len(preview),
        "errors": errors,
        "preview": preview,
    }


@router.post("/query/execute")
def platform_query_execute(body: QueryBuilderRequest) -> dict:
    """Feature 09: Visual Semantic Query Builder with live SPARQL preview and pagination."""
    log = EventLog(_admin_log_path())
    identity, _ = _admin_identity(log)
    model = _read_model()

    matches = []
    type_needle = body.entity_type.strip().lower()
    name_needle = body.name_contains.strip().lower()
    src_needle = body.source_id.strip().lower()

    for eid in identity.store.entity_ids():
        rec = identity.store.get(eid)
        if rec is None:
            continue
        aliases = sorted(rec.aliases)
        name = aliases[0] if aliases else eid
        if type_needle and type_needle not in rec.entity_type.lower():
            continue
        if name_needle and name_needle not in name.lower() and name_needle not in eid.lower():
            continue
        if src_needle and not any(src_needle in s.lower() for s in rec.external_ids):
            continue
        loc = model.current_location(eid)
        matches.append(
            {
                "entity_id": eid,
                "name": name,
                "entity_type": rec.entity_type,
                "aliases": aliases,
                "location_uri": loc.location_uri if loc else None,
            }
        )

    total = len(matches)
    page = matches[body.offset : body.offset + body.limit]
    type_clause = f"?s a <{body.entity_type}> ." if body.entity_type else "?s a ?type ."
    filter_clause = (
        f'FILTER(CONTAINS(LCASE(STR(?name)), "{body.name_contains.lower()}"))'
        if body.name_contains
        else ""
    )
    sparql_preview = (
        "PREFIX core: <https://damminhtien.github.io/ontology-research/ontology/core#>\n"
        "SELECT ?s ?name ?type ?loc WHERE {\n"
        f"  {type_clause}\n"
        "  OPTIONAL { ?s core:name ?name . }\n"
        "  OPTIONAL { ?s core:locatedAt ?loc . }\n"
        f"  {filter_clause}\n"
        f"}} LIMIT {body.limit} OFFSET {body.offset}"
    )
    return {
        "total": total,
        "limit": body.limit,
        "offset": body.offset,
        "sparql_preview": sparql_preview,
        "items": page,
    }


@router.get("/temporal/as-of")
def platform_temporal_as_of(
    as_of: str = Query(default=""),
    compare_to: str = Query(default=""),
    limit: Annotated[int, Query(ge=5, le=200)] = 50,
) -> dict:
    """Feature 10: Temporal Knowledge Explorer (As-Of query & snapshot comparison)."""
    log = EventLog(_admin_log_path())
    snap_a: dict[str, dict] = {}
    snap_b: dict[str, dict] | None = {} if compare_to else None
    cutoffs = [(as_of, snap_a)]
    if snap_b is not None:
        cutoffs.append((compare_to, snap_b))

    for event in log.iter_all():
        payload = event.payload
        entity_id = (
            payload.get("entity_id") or payload.get("survivor_id") or payload.get("subject_id")
        )
        if not isinstance(entity_id, str) or not entity_id:
            continue

        for cutoff, snapshot in cutoffs:
            if cutoff and event.occurred_at > cutoff:
                continue
            record = snapshot.setdefault(
                entity_id,
                {"entity_id": entity_id, "name": entity_id, "entity_type": "Entity"},
            )
            name = payload.get("name") or payload.get("entity_name")
            entity_type = payload.get("entity_type")
            if isinstance(name, str) and name:
                record["name"] = name
            if isinstance(entity_type, str) and entity_type:
                record["entity_type"] = entity_type
            record["event_type"] = event.event_type
            record["occurred_at"] = event.occurred_at

    items = list(snap_a.values())[:limit]

    diff = None
    if snap_b is not None:
        added = [v for k, v in snap_b.items() if k not in snap_a]
        removed = [v for k, v in snap_a.items() if k not in snap_b]
        changed = [
            {"before": snap_a[k], "after": snap_b[k]}
            for k in snap_a.keys() & snap_b.keys()
            if snap_a[k]["occurred_at"] != snap_b[k]["occurred_at"]
        ]
        diff = {
            "as_of": as_of or "latest",
            "compare_to": compare_to,
            "added": added[:25],
            "removed": removed[:25],
            "changed": changed[:25],
        }

    return {"as_of": as_of or "latest", "total": len(snap_a), "items": items, "diff": diff}
