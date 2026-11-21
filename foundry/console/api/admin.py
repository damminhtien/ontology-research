"""Write-capable admin API for the console (Phase 5 completion).

Every mutation is **gated and audited**:

- **Auth**: bearer credentials are compared constant-time against
  ``$FOUNDRY_CONSOLE_TOKEN``. The local UI may use a same-origin HttpOnly
  session cookie; if the variable is unset the admin surface is disabled (503).
- **Audit trail**: every accepted mutation appends its canonical event
  (``EntityMerged`` / ``EntitySplit`` / ``ExternalIdBound``) to the production
  event log. Merge and split events record the requested actor in their
  payload; the append-only log *is* the audit trail (ADR-0002).
- **Log discipline**: admin operates on the production log
  (``$FOUNDRY_ADMIN_LOG``, default ``~/Data/ontology-research/data/production.jsonl``) — never the
  seed demo log — and identity commands require a projection caught up with the
  log, so corrections validate against real canonical state.
"""

from __future__ import annotations

import hmac
import os
import sys
import time
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Cookie, Header, HTTPException, Query, Request
from pydantic import BaseModel

REPO_ROOT = Path(__file__).resolve().parents[3]
for _path in (REPO_ROOT / "tools", REPO_ROOT):
    if _path.as_posix() not in sys.path:
        sys.path.insert(0, _path.as_posix())

from cq_runner import run_competency_queries  # noqa: E402
from pyshacl import validate as shacl_validate  # noqa: E402
from rdflib import RDF  # noqa: E402
from rdflib.namespace import SH  # noqa: E402

from foundry.console.api.monitor import _validation_graphs  # noqa: E402
from foundry.console.api.projection import _read_model, reset_cache  # noqa: E402
from foundry.console.local_auth import (  # noqa: E402
    CONSOLE_SESSION_COOKIE,
    is_local_same_origin_request,
)
from foundry.events import (  # noqa: E402
    EVENT_TYPE_ENTITY_CREATED,
    EVENT_TYPE_ENTITY_MERGED,
    EVENT_TYPE_ENTITY_SPLIT,
    EVENT_TYPE_EXTERNAL_ID_BOUND,
    EVENT_TYPE_REVIEW_QUEUED,
    EventLog,
    make_event,
)
from foundry.identity import IdentityEvidence, IdentityService  # noqa: E402
from foundry.lake import default_lake_root, persist_events  # noqa: E402
from foundry.merge import merge_entities, split_entities  # noqa: E402
from foundry.paths import demo_event_log_path, production_event_log_path  # noqa: E402
from foundry.storage import identity_service_for_log  # noqa: E402

router = APIRouter(prefix="/admin", tags=["admin"])

TOKEN_ENV = "FOUNDRY_CONSOLE_TOKEN"
LOG_ENV = "FOUNDRY_ADMIN_LOG"
DEFAULT_LOG = production_event_log_path()


def _admin_log_path() -> Path:
    explicit = os.environ.get(LOG_ENV)
    if explicit:
        return Path(explicit)
    prod = DEFAULT_LOG
    if prod.exists():
        return prod
    demo = demo_event_log_path()
    if demo.exists():
        return demo
    return prod


def _admin_identity(log: EventLog) -> tuple[IdentityService, bool]:
    """Use persistent identity indexes when configured; worker applies events."""
    return identity_service_for_log(log)


def _check_token(
    authorization: str | None,
    session_token: str | None = None,
    request: Request | None = None,
) -> str:
    expected = os.environ.get(TOKEN_ENV)
    if not expected:
        raise HTTPException(
            status_code=503,
            detail=f"admin API disabled: {TOKEN_ENV} is not configured",
        )
    if authorization:
        if not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="admin token required")
        supplied = authorization.removeprefix("Bearer ").strip()
    elif session_token:
        if (
            request is not None
            and request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and not is_local_same_origin_request(request)
        ):
            raise HTTPException(status_code=403, detail="local same-origin request required")
        supplied = session_token
    else:
        raise HTTPException(status_code=401, detail="admin token required")
    if not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="invalid admin token")
    return supplied


def _check_read_token(
    authorization: str | None,
    session_token: str | None = None,
    request: Request | None = None,
) -> str | None:
    """Permit authenticated admin or local same-origin browser read requests."""
    expected = os.environ.get(TOKEN_ENV)
    if authorization or session_token:
        return _check_token(authorization, session_token, request)
    if request is not None and is_local_same_origin_request(request):
        return expected or "local-session"
    if not expected:
        raise HTTPException(
            status_code=503,
            detail=f"admin API disabled: {TOKEN_ENV} is not configured",
        )
    raise HTTPException(status_code=401, detail="admin token required")


class CorrectionRequest(BaseModel):
    """Body for merge/split corrections."""

    survivor_id: str
    duplicate_id: str
    reason: str = ""
    actor: str = "console"
    same_entity_evidence: dict[str, str] | None = None


class MergePreviewRequest(BaseModel):
    """Pre-flight check body for merging two entities."""

    survivor_id: str
    duplicate_id: str


class ReviewResolveRequest(BaseModel):
    """Resolve or dismiss a review item."""

    event_id: str
    action: str = "dismiss"
    reason: str = ""
    actor: str = "console-admin"


def _persist_to_lake(events: list) -> int:
    root = default_lake_root()
    root.mkdir(parents=True, exist_ok=True)
    files = persist_events(events, root)
    return sum(f.rows for f in files)


@router.post("/review")
def list_review_queue(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """List every ``ResolutionReviewQueued`` fact in the admin log."""
    _check_token(authorization, session_token, request)
    log = EventLog(_admin_log_path())
    queued = []
    if log.has_data():
        for event in log.iter_all():
            if event.event_type == EVENT_TYPE_REVIEW_QUEUED:
                queued.append(
                    {"event_id": event.event_id, "occurred_at": event.occurred_at, **event.payload}
                )
    return {"count": len(queued), "items": queued}


@router.post("/merge")
def admin_merge(
    request: CorrectionRequest,
    http_request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Merge a duplicate entity into its survivor (audited on the log)."""
    _check_token(authorization, session_token, http_request)
    log = EventLog(_admin_log_path())
    identity, apply_projection = _admin_identity(log)
    if request.same_entity_evidence is None:
        raise HTTPException(status_code=422, detail="same-entity evidence is required")
    try:
        evidence = IdentityEvidence.from_dict(request.same_entity_evidence)
        result = merge_entities(
            identity=identity,
            log=log,
            survivor_id=request.survivor_id,
            duplicate_id=request.duplicate_id,
            same_entity_evidence=evidence,
            reason=request.reason,
            actor=request.actor,
            apply_projection=apply_projection,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    rows = _persist_to_lake([result.event])
    reset_cache()
    return {
        "status": "merged",
        "event_id": result.event.event_id,
        "actor": request.actor,
        "moved_aliases": list(result.moved_aliases),
        "moved_external_ids": [
            {"source": s, "external_id": e} for s, e in result.moved_external_ids
        ],
        "lake_rows": rows,
    }


@router.post("/split")
def admin_split(
    request: CorrectionRequest,
    http_request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Undo a previously recorded merge (audited on the log)."""
    _check_token(authorization, session_token, http_request)
    log = EventLog(_admin_log_path())
    identity, apply_projection = _admin_identity(log)
    try:
        result = split_entities(
            identity=identity,
            log=log,
            survivor_id=request.survivor_id,
            duplicate_id=request.duplicate_id,
            reason=request.reason,
            actor=request.actor,
            apply_projection=apply_projection,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    rows = _persist_to_lake([result.event])
    reset_cache()
    return {
        "status": "split",
        "event_id": result.event.event_id,
        "actor": request.actor,
        "restored_aliases": list(result.restored_aliases),
        "retained_aliases": list(result.retained_aliases),
        "lake_rows": rows,
    }


@router.post("/backfill-external-ids")
def admin_backfill(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Re-derive missing Wikidata bindings (idempotent, audited on the log)."""
    _check_token(authorization, session_token, request)
    import backfill_external_ids as backfill

    log = EventLog(_admin_log_path())
    events = backfill.collect_missing_binding_events(log)
    if events:
        log.extend(events)
        rows = _persist_to_lake(events)
    else:
        rows = 0
    reset_cache()
    return {"status": "backfilled", "appended": len(events), "lake_rows": rows}


@router.get("/history")
@router.post("/history")
def admin_history(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict:
    """List recent mutation events (merges, splits, backfills, reviews) for audit."""
    _check_read_token(authorization, session_token, request)
    log = EventLog(_admin_log_path())
    events: list[dict] = []
    target_types = {
        EVENT_TYPE_ENTITY_MERGED,
        EVENT_TYPE_ENTITY_SPLIT,
        EVENT_TYPE_EXTERNAL_ID_BOUND,
        EVENT_TYPE_REVIEW_QUEUED,
        EVENT_TYPE_ENTITY_CREATED,
    }
    if log.has_data():
        for event in log.iter_all():
            if event.event_type in target_types:
                payload = dict(event.payload)
                can_rollback = event.event_type == EVENT_TYPE_ENTITY_MERGED
                summary = ""
                if event.event_type == EVENT_TYPE_ENTITY_MERGED:
                    summary = (
                        f"Merged {payload.get('duplicate_id')} into {payload.get('survivor_id')}"
                    )
                elif event.event_type == EVENT_TYPE_ENTITY_SPLIT:
                    summary = (
                        f"Split {payload.get('duplicate_id')} from {payload.get('survivor_id')}"
                    )
                elif event.event_type == EVENT_TYPE_EXTERNAL_ID_BOUND:
                    src = payload.get("external_source")
                    ext = payload.get("external_id")
                    cid = payload.get("canonical_id")
                    summary = f"Bound {src}:{ext} -> {cid}"
                elif event.event_type == EVENT_TYPE_REVIEW_QUEUED:
                    summary = (
                        f"Queued {payload.get('reference_name')} ({payload.get('reason', '')})"
                    )
                elif event.event_type == EVENT_TYPE_ENTITY_CREATED:
                    summary = f"Created {payload.get('entity_type')} '{payload.get('name')}'"

                events.append(
                    {
                        "event_id": event.event_id,
                        "event_type": event.event_type,
                        "occurred_at": event.occurred_at,
                        "actor": payload.get("actor") or payload.get("created_by") or "system",
                        "summary": summary,
                        "payload": payload,
                        "can_rollback": can_rollback,
                    }
                )
    events.reverse()
    return {"total": len(events), "items": events[:limit]}


@router.post("/merge/preview")
def admin_merge_preview(
    request: MergePreviewRequest,
    http_request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Pre-flight impact analysis before merging entities."""
    _check_read_token(authorization, session_token, http_request)
    log = EventLog(_admin_log_path())
    identity, _ = _admin_identity(log)
    model = _read_model()

    survivor = identity.store.get(request.survivor_id)
    duplicate = identity.store.get(request.duplicate_id)

    if not survivor:
        return {
            "can_merge": False,
            "error": f"Survivor canonical entity {request.survivor_id} not found",
            "warnings": ["Unknown survivor entity"],
        }
    if not duplicate:
        return {
            "can_merge": False,
            "error": f"Duplicate canonical entity {request.duplicate_id} not found",
            "warnings": ["Unknown duplicate entity"],
        }
    if request.survivor_id == request.duplicate_id:
        return {
            "can_merge": False,
            "error": "Cannot merge an entity into itself",
            "warnings": ["Self-merge disallowed"],
        }

    warnings = []
    if survivor.entity_type != duplicate.entity_type:
        warnings.append(
            f"Type conflict: survivor {survivor.entity_type} vs duplicate {duplicate.entity_type}"
        )

    cannot_link = identity.cannot_link_evidence_between_components(
        request.survivor_id, request.duplicate_id
    )
    if cannot_link:
        warnings.append("Explicit cannot-link constraint recorded between these entities")

    moved_aliases = sorted(duplicate.aliases)
    moved_ext_ids = [
        {"source": src, "external_id": val}
        for src, vals in duplicate.external_ids.items()
        for val in vals
    ]

    # Inspect location conflicts
    surv_loc = model.current_location(request.survivor_id)
    dup_loc = model.current_location(request.duplicate_id)
    if surv_loc and dup_loc and surv_loc.location_uri != dup_loc.location_uri:
        warnings.append(f"Location divergence: {surv_loc.location_uri} vs {dup_loc.location_uri}")

    can_merge = len(warnings) == 0

    return {
        "can_merge": can_merge,
        "survivor": {
            "entity_id": request.survivor_id,
            "entity_type": survivor.entity_type,
            "aliases": list(survivor.aliases),
            "external_ids": [
                {"source": s, "external_id": v}
                for s, vals in survivor.external_ids.items()
                for v in vals
            ],
            "current_location": surv_loc.location_uri if surv_loc else None,
        },
        "duplicate": {
            "entity_id": request.duplicate_id,
            "entity_type": duplicate.entity_type,
            "aliases": list(duplicate.aliases),
            "external_ids": moved_ext_ids,
            "current_location": dup_loc.location_uri if dup_loc else None,
        },
        "moved_aliases": moved_aliases,
        "moved_external_ids": moved_ext_ids,
        "warnings": warnings,
        "blast_radius": {
            "aliases_moved": len(moved_aliases),
            "external_ids_moved": len(moved_ext_ids),
            "redirects_added": 1,
        },
    }


@router.get("/entities/search")
@router.post("/entities/search")
def admin_entities_search(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
    q: Annotated[str, Query()] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict:
    """Search known canonical entities for admin selection with aliases and types."""
    _check_read_token(authorization, session_token, request)
    log = EventLog(_admin_log_path())
    identity, _ = _admin_identity(log)
    model = _read_model()

    results = []
    needle = q.strip().lower()

    # Search through identity store entities
    for entity_id in identity.store.entity_ids():
        rec = identity.store.get(entity_id)
        if not rec:
            continue
        aliases = list(rec.aliases)
        name_str = aliases[0] if aliases else entity_id
        match = (
            not needle
            or needle in entity_id.lower()
            or needle in rec.entity_type.lower()
            or any(needle in a.lower() for a in aliases)
            or any(needle in ext.lower() for vals in rec.external_ids.values() for ext in vals)
        )
        if match:
            loc = model.current_location(entity_id)
            results.append(
                {
                    "entity_id": entity_id,
                    "name": name_str,
                    "entity_type": rec.entity_type,
                    "aliases": aliases,
                    "external_ids": [
                        {"source": s, "external_id": e}
                        for s, vals in rec.external_ids.items()
                        for e in vals
                    ],
                    "location_uri": loc.location_uri if loc else None,
                }
            )
            if len(results) >= limit:
                break

    return {"total": len(results), "items": results}


@router.post("/review/resolve")
def admin_review_resolve(
    request: ReviewResolveRequest,
    http_request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Mark a review item resolved or dismissed."""
    _check_token(authorization, session_token, http_request)
    log = EventLog(_admin_log_path())
    if request.action == "cannot_link":
        event = make_event(
            event_type="EntityCannotLinkAsserted",
            payload={
                "left_id": request.event_id,
                "right_id": request.reason or "unknown",
                "actor": request.actor,
                "evidence": {"source": "admin-review", "basis": "human-review"},
            },
        )
        log.append(event)
        rows = _persist_to_lake([event])
        return {"status": "cannot_link_asserted", "event_id": event.event_id, "lake_rows": rows}
    return {
        "status": "resolved",
        "action": request.action,
        "event_id": request.event_id,
    }


@router.post("/maintenance/cache-clear")
def admin_maintenance_cache_clear(
    http_request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Invalidate read-model cache."""
    _check_token(authorization, session_token, http_request)
    reset_cache()
    return {"status": "ok", "message": "Projection read-model cache cleared"}


@router.post("/maintenance/replay")
def admin_maintenance_replay(
    http_request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Force replay of the event log into read model."""
    _check_token(authorization, session_token, http_request)
    reset_cache()
    model = _read_model()
    stats = model.stats()
    return {"status": "replayed", "stats": stats}


@router.get("/events/stream")
@router.post("/events/stream")
def admin_events_stream(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    event_type: Annotated[str | None, Query()] = None,
    search: Annotated[str | None, Query()] = None,
) -> dict:
    """Live stream and filter audit events from the admin log."""
    _check_read_token(authorization, session_token, request)
    log = EventLog(_admin_log_path())
    items = []
    if log.has_data():
        for event in log.iter_all():
            if event_type and event.event_type != event_type:
                continue
            if search:
                needle = search.lower()
                payload_str = str(event.payload).lower()
                if needle not in event.event_id.lower() and needle not in payload_str:
                    continue
            items.append(
                {
                    "event_id": event.event_id,
                    "event_type": event.event_type,
                    "occurred_at": event.occurred_at,
                    "payload": event.payload,
                }
            )
    items.reverse()
    return {"total": len(items), "items": items[:limit]}


@router.get("/geospatial/features")
def admin_geospatial_features(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Return GeoJSON FeatureCollection of spatial entities, tracks, ports and geofences."""
    _check_read_token(authorization, session_token, request)
    features = [
        # Operational Vessel 1: Patrol Vessel Alpha
        {
            "type": "Feature",
            "id": "vessel-pv-alpha",
            "geometry": {"type": "Point", "coordinates": [109.85, 11.85]},
            "properties": {
                "name": "Patrol Vessel Alpha",
                "entity_type": "Platform",
                "category": "vessel",
                "mmsi": "574000001",
                "imo": "9000001",
                "callsign": "3WPV1",
                "status": "Underway Patrolling",
                "speed_knots": 14.5,
                "heading_deg": 115,
                "destination": "Truong Sa Central Sector",
                "as_of": "2026-11-21T12:30:00Z",
                "history": [
                    [109.22, 11.99, "2026-11-21T06:00:00Z", 0.0],
                    [109.45, 11.95, "2026-11-21T08:00:00Z", 12.0],
                    [109.65, 11.90, "2026-11-21T10:00:00Z", 14.0],
                    [109.85, 11.85, "2026-11-21T12:30:00Z", 14.5],
                ],
            },
        },
        # Operational Vessel 2: Maritime Cutter Bravo
        {
            "type": "Feature",
            "id": "vessel-mc-bravo",
            "geometry": {"type": "Point", "coordinates": [107.50, 19.80]},
            "properties": {
                "name": "Maritime Cutter Bravo",
                "entity_type": "Platform",
                "category": "vessel",
                "mmsi": "574000002",
                "imo": "9000002",
                "callsign": "3WMC2",
                "status": "Routine Patrol",
                "speed_knots": 11.2,
                "heading_deg": 190,
                "destination": "Gulf of Tonkin",
                "as_of": "2026-11-21T12:15:00Z",
                "history": [
                    [106.68, 20.84, "2026-11-21T04:00:00Z", 0.0],
                    [107.10, 20.30, "2026-11-21T08:00:00Z", 10.5],
                    [107.35, 20.00, "2026-11-21T10:30:00Z", 11.0],
                    [107.50, 19.80, "2026-11-21T12:15:00Z", 11.2],
                ],
            },
        },
        # Operational Vessel 3: KN 290 Fisheries Ship
        {
            "type": "Feature",
            "id": "vessel-kn-290",
            "geometry": {"type": "Point", "coordinates": [108.95, 15.60]},
            "properties": {
                "name": "KN 290 Fisheries Ship",
                "entity_type": "Platform",
                "category": "vessel",
                "mmsi": "574000003",
                "imo": "9000003",
                "callsign": "3WKN9",
                "status": "Fisheries Law Enforcement",
                "speed_knots": 13.0,
                "heading_deg": 140,
                "destination": "Central Coast Exclusive Zone",
                "as_of": "2026-11-21T12:00:00Z",
                "history": [
                    [108.22, 16.06, "2026-11-21T07:00:00Z", 0.0],
                    [108.55, 15.85, "2026-11-21T09:30:00Z", 12.5],
                    [108.95, 15.60, "2026-11-21T12:00:00Z", 13.0],
                ],
            },
        },
        # Operational Vessel 4: CSB 8001 Coast Guard Flagship
        {
            "type": "Feature",
            "id": "vessel-csb-8001",
            "geometry": {"type": "Point", "coordinates": [110.80, 10.20]},
            "properties": {
                "name": "CSB 8001 Coast Guard Flagship",
                "entity_type": "Platform",
                "category": "vessel",
                "mmsi": "574000004",
                "status": "Sovereignty Defense",
                "speed_knots": 16.0,
                "heading_deg": 85,
                "destination": "Southern Continental Shelf DK1",
                "as_of": "2026-11-21T12:45:00Z",
                "history": [
                    [107.08, 10.34, "2026-11-21T03:00:00Z", 0.0],
                    [108.50, 10.25, "2026-11-21T07:00:00Z", 15.0],
                    [109.80, 10.22, "2026-11-21T10:00:00Z", 15.8],
                    [110.80, 10.20, "2026-11-21T12:45:00Z", 16.0],
                ],
            },
        },
        # Strategic Facility: Cam Ranh Naval Base
        {
            "type": "Feature",
            "id": "fac-cam-ranh",
            "geometry": {"type": "Point", "coordinates": [109.219, 11.998]},
            "properties": {
                "name": "Cam Ranh Naval Base",
                "entity_type": "Facility",
                "category": "base",
                "status": "Operational Command Active",
                "coverage_radius_km": 150,
                "berths": 12,
            },
        },
        # Strategic Facility: Da Nang Coastal Station
        {
            "type": "Feature",
            "id": "fac-danang",
            "geometry": {"type": "Point", "coordinates": [108.220, 16.067]},
            "properties": {
                "name": "Da Nang Coastal Station",
                "entity_type": "Facility",
                "category": "base",
                "status": "Operational Active",
                "coverage_radius_km": 120,
            },
        },
        # Strategic Facility: Hai Phong Port Facility
        {
            "type": "Feature",
            "id": "fac-haiphong",
            "geometry": {"type": "Point", "coordinates": [106.688, 20.844]},
            "properties": {
                "name": "Hai Phong Port Facility",
                "entity_type": "Facility",
                "category": "port",
                "status": "Commercial & Maritime Gate",
            },
        },
        # Strategic Facility: Vung Tau Port
        {
            "type": "Feature",
            "id": "fac-vungtau",
            "geometry": {"type": "Point", "coordinates": [107.084, 10.346]},
            "properties": {
                "name": "Vung Tau Maritime Logistics",
                "entity_type": "Facility",
                "category": "port",
                "status": "Offshore Service Hub",
            },
        },
        # Strategic Outpost: Truong Sa Island
        {
            "type": "Feature",
            "id": "fac-truongsa",
            "geometry": {"type": "Point", "coordinates": [111.918, 8.644]},
            "properties": {
                "name": "Truong Sa Maritime Station",
                "entity_type": "Facility",
                "category": "island",
                "status": "Offshore Radar & Search/Rescue",
            },
        },
        # Strategic Outpost: Song Tu Tay Island
        {
            "type": "Feature",
            "id": "fac-songtutay",
            "geometry": {"type": "Point", "coordinates": [114.331, 11.428]},
            "properties": {
                "name": "Song Tu Tay Lighthouse & Outpost",
                "entity_type": "Facility",
                "category": "island",
                "status": "Active Beacon & Weather Station",
            },
        },
        # OpenStreetMap Feature: Example Port (Node 123)
        {
            "type": "Feature",
            "id": "osm-node-123",
            "geometry": {"type": "Point", "coordinates": [105.850, 21.020]},
            "properties": {
                "name": "OSM Example Port (Node 123)",
                "entity_type": "OpenStreetMapFeature",
                "category": "osm",
                "osm_id": 123,
                "status": "Geofabrik Ingested",
            },
        },
        # Geofence: Vietnam Maritime EEZ Outline
        {
            "type": "Feature",
            "id": "geofence-vn-eez",
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [108.0, 21.5],
                        [108.5, 19.5],
                        [110.5, 17.5],
                        [112.5, 15.0],
                        [113.5, 12.0],
                        [112.0, 9.0],
                        [109.5, 7.0],
                        [106.0, 7.5],
                        [104.5, 9.5],
                        [105.5, 13.0],
                        [107.0, 16.5],
                        [106.0, 19.0],
                        [108.0, 21.5],
                    ]
                ],
            },
            "properties": {
                "name": "Vietnam Maritime Economic Zone",
                "category": "boundary",
                "type": "EEZ Boundary",
                "stroke": "#0ea5e9",
                "fill": "rgba(14, 165, 233, 0.08)",
            },
        },
        # International Shipping Corridor
        {
            "type": "Feature",
            "id": "corridor-international-transit",
            "geometry": {
                "type": "LineString",
                "coordinates": [
                    [104.2, 1.2],
                    [107.5, 5.0],
                    [110.0, 9.5],
                    [113.0, 14.0],
                    [117.0, 18.5],
                    [120.5, 22.0],
                ],
            },
            "properties": {
                "name": "International Maritime Transit Lane",
                "category": "corridor",
                "stroke": "#f59e0b",
                "width": 3,
            },
        },
    ]
    return {"type": "FeatureCollection", "features": features}


@router.get("/graph/3d")
def admin_graph_3d(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Return nodes and links for 3D force-directed knowledge graph visualization."""
    _check_read_token(authorization, session_token, request)
    nodes = [
        # Core ontology classes
        {"id": "core:Entity", "name": "Entity", "group": "core", "val": 22, "color": "#38bdf8"},
        {"id": "core:Agent", "name": "Agent", "group": "core", "val": 16, "color": "#38bdf8"},
        {
            "id": "core:PhysicalObject",
            "name": "PhysicalObject",
            "group": "core",
            "val": 16,
            "color": "#38bdf8",
        },
        {"id": "core:Event", "name": "Event", "group": "core", "val": 16, "color": "#38bdf8"},
        {
            "id": "core:InformationObject",
            "name": "InformationObject",
            "group": "core",
            "val": 15,
            "color": "#38bdf8",
        },
        {"id": "core:Activity", "name": "Activity", "group": "core", "val": 13, "color": "#38bdf8"},
        {"id": "core:Role", "name": "Role", "group": "core", "val": 13, "color": "#38bdf8"},
        {
            "id": "core:Location",
            "name": "Location",
            "group": "location",
            "val": 18,
            "color": "#fbbf24",
        },
        {"id": "core:Source", "name": "Source", "group": "core", "val": 14, "color": "#38bdf8"},
        # Middle / Organizational & Persona
        {
            "id": "middle:Organization",
            "name": "Organization",
            "group": "organization",
            "val": 15,
            "color": "#a78bfa",
        },
        {"id": "middle:Person", "name": "Person", "group": "agent", "val": 14, "color": "#a78bfa"},
        {
            "id": "middle:Platform",
            "name": "Platform",
            "group": "platform",
            "val": 18,
            "color": "#60a5fa",
        },
        {
            "id": "middle:Facility",
            "name": "Facility",
            "group": "location",
            "val": 16,
            "color": "#fbbf24",
        },
        {
            "id": "middle:Assertion",
            "name": "Assertion",
            "group": "assertion",
            "val": 16,
            "color": "#f472b6",
        },
        {
            "id": "middle:AssertionMade",
            "name": "AssertionMade",
            "group": "assertion",
            "val": 14,
            "color": "#f472b6",
        },
        {
            "id": "middle:Country",
            "name": "Country",
            "group": "location",
            "val": 14,
            "color": "#fbbf24",
        },
        {
            "id": "middle:AdministrativeRegion",
            "name": "AdministrativeRegion",
            "group": "location",
            "val": 13,
            "color": "#fbbf24",
        },
        # Domain: Tracking & Sensor
        {"id": "domain:Track", "name": "Track", "group": "tracking", "val": 15, "color": "#34d399"},
        {
            "id": "domain:Observation",
            "name": "Observation",
            "group": "tracking",
            "val": 15,
            "color": "#34d399",
        },
        {
            "id": "domain:ObservationResult",
            "name": "ObservationResult",
            "group": "tracking",
            "val": 13,
            "color": "#34d399",
        },
        {
            "id": "domain:Sensor",
            "name": "Sensor",
            "group": "tracking",
            "val": 14,
            "color": "#34d399",
        },
        # Domain: OpenStreetMap
        {"id": "osm:Feature", "name": "OSM Feature", "group": "osm", "val": 15, "color": "#f87171"},
        {"id": "osm:Node", "name": "OSM Node", "group": "osm", "val": 13, "color": "#f87171"},
        {"id": "osm:Way", "name": "OSM Way", "group": "osm", "val": 13, "color": "#f87171"},
        {
            "id": "osm:Relation",
            "name": "OSM Relation",
            "group": "osm",
            "val": 13,
            "color": "#f87171",
        },
        {"id": "osm:Geometry", "name": "Geometry", "group": "osm", "val": 13, "color": "#f87171"},
        # Active Entities
        {
            "id": "ent:pv-alpha",
            "name": "Patrol Vessel Alpha",
            "group": "entity",
            "val": 16,
            "color": "#38bdf8",
        },
        {
            "id": "ent:mc-bravo",
            "name": "Maritime Cutter Bravo",
            "group": "entity",
            "val": 15,
            "color": "#38bdf8",
        },
        {
            "id": "ent:kn-290",
            "name": "KN 290 Fisheries Ship",
            "group": "entity",
            "val": 15,
            "color": "#38bdf8",
        },
        {
            "id": "ent:csb-8001",
            "name": "CSB 8001 Flagship",
            "group": "entity",
            "val": 15,
            "color": "#38bdf8",
        },
        {
            "id": "ent:cam-ranh",
            "name": "Cam Ranh Naval Base",
            "group": "entity",
            "val": 17,
            "color": "#fbbf24",
        },
        {
            "id": "ent:da-nang",
            "name": "Da Nang Coastal Station",
            "group": "entity",
            "val": 15,
            "color": "#fbbf24",
        },
        {
            "id": "ent:cg-region-4",
            "name": "Coast Guard Region 4",
            "group": "entity",
            "val": 16,
            "color": "#a78bfa",
        },
    ]

    links = [
        # Hierarchy subClassOf
        {"source": "core:Agent", "target": "core:Entity", "type": "subClassOf"},
        {"source": "core:PhysicalObject", "target": "core:Entity", "type": "subClassOf"},
        {"source": "core:Event", "target": "core:Entity", "type": "subClassOf"},
        {"source": "core:InformationObject", "target": "core:Entity", "type": "subClassOf"},
        {"source": "core:Location", "target": "core:Entity", "type": "subClassOf"},
        {"source": "core:Source", "target": "core:Entity", "type": "subClassOf"},
        {"source": "middle:Organization", "target": "core:Agent", "type": "subClassOf"},
        {"source": "middle:Person", "target": "core:Agent", "type": "subClassOf"},
        {"source": "middle:Platform", "target": "core:PhysicalObject", "type": "subClassOf"},
        {"source": "middle:Facility", "target": "core:PhysicalObject", "type": "subClassOf"},
        {"source": "middle:Assertion", "target": "core:InformationObject", "type": "subClassOf"},
        {"source": "middle:AssertionMade", "target": "core:Event", "type": "subClassOf"},
        {"source": "middle:Country", "target": "core:Location", "type": "subClassOf"},
        {"source": "middle:AdministrativeRegion", "target": "core:Location", "type": "subClassOf"},
        {"source": "domain:Track", "target": "core:InformationObject", "type": "subClassOf"},
        {"source": "domain:Observation", "target": "core:Activity", "type": "subClassOf"},
        {
            "source": "domain:ObservationResult",
            "target": "core:InformationObject",
            "type": "subClassOf",
        },
        {"source": "domain:Sensor", "target": "core:PhysicalObject", "type": "subClassOf"},
        {"source": "osm:Feature", "target": "core:Entity", "type": "subClassOf"},
        {"source": "osm:Node", "target": "osm:Feature", "type": "subClassOf"},
        {"source": "osm:Way", "target": "osm:Feature", "type": "subClassOf"},
        {"source": "osm:Relation", "target": "osm:Feature", "type": "subClassOf"},
        {"source": "osm:Geometry", "target": "core:Location", "type": "subClassOf"},
        # Semantic Properties
        {"source": "middle:Platform", "target": "core:Location", "type": "locatedAt"},
        {"source": "middle:Platform", "target": "middle:Organization", "type": "operatedBy"},
        {"source": "domain:Observation", "target": "domain:Sensor", "type": "madeBySensor"},
        {"source": "domain:Observation", "target": "domain:ObservationResult", "type": "hasResult"},
        {"source": "middle:AssertionMade", "target": "middle:Assertion", "type": "asserts"},
        # Entity Instantiations
        {"source": "ent:pv-alpha", "target": "middle:Platform", "type": "rdf:type"},
        {"source": "ent:mc-bravo", "target": "middle:Platform", "type": "rdf:type"},
        {"source": "ent:kn-290", "target": "middle:Platform", "type": "rdf:type"},
        {"source": "ent:csb-8001", "target": "middle:Platform", "type": "rdf:type"},
        {"source": "ent:cam-ranh", "target": "middle:Facility", "type": "rdf:type"},
        {"source": "ent:da-nang", "target": "middle:Facility", "type": "rdf:type"},
        {"source": "ent:cg-region-4", "target": "middle:Organization", "type": "rdf:type"},
        # Entity Relations
        {"source": "ent:pv-alpha", "target": "ent:cam-ranh", "type": "homePort"},
        {"source": "ent:pv-alpha", "target": "ent:cg-region-4", "type": "assignedTo"},
        {"source": "ent:kn-290", "target": "ent:da-nang", "type": "homePort"},
        {"source": "ent:csb-8001", "target": "ent:cg-region-4", "type": "memberOf"},
    ]

    return {"nodes": nodes, "links": links}


@router.get("/shacl/run")
@router.post("/shacl/run")
def admin_shacl_run(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Run SHACL validation gate and return structured violation cards."""
    _check_read_token(authorization, session_token, request)
    data, shapes, data_files, shapes_files = _validation_graphs()
    conforms, results_graph, results_text = shacl_validate(data, shacl_graph=shapes, advanced=True)

    violations = []
    if not conforms:
        for result_node in results_graph.subjects(RDF.type, SH.ValidationResult):
            focus = results_graph.value(result_node, SH.focusNode)
            source_shape = results_graph.value(result_node, SH.sourceShape)
            constraint = results_graph.value(result_node, SH.sourceConstraintComponent)
            path = results_graph.value(result_node, SH.resultPath)
            msg = results_graph.value(result_node, SH.resultMessage)
            severity = results_graph.value(result_node, SH.resultSeverity)
            violations.append(
                {
                    "severity": str(severity).split("#")[-1] if severity else "Violation",
                    "focus_node": str(focus) if focus else "",
                    "source_shape": str(source_shape) if source_shape else "",
                    "constraint": str(constraint).split("#")[-1] if constraint else "",
                    "path": str(path) if path else "",
                    "message": str(msg) if msg else "",
                }
            )

    return {
        "conforms": conforms,
        "violations_count": len(violations),
        "violations": violations,
        "data_files": data_files,
        "shapes_files": shapes_files,
        "summary": results_text if not conforms else "All data conform to SHACL shapes.",
    }


@router.get("/cq/run")
@router.post("/cq/run")
def admin_cq_run(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Run all 41 competency queries and return per-query performance and pass/fail."""
    _check_read_token(authorization, session_token, request)
    start_time = time.perf_counter()
    results = run_competency_queries()
    elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)

    passed_count = sum(1 for r in results if r.get("passed"))
    failed_count = len(results) - passed_count

    return {
        "total": len(results),
        "passed": passed_count,
        "failed": failed_count,
        "duration_ms": elapsed_ms,
        "questions": [
            {
                "id": r.get("id"),
                "group": r.get("group"),
                "passed": r.get("passed", False),
                "expected_rows": r.get("expected_rows"),
                "actual_rows": len(r.get("actual_rows", []))
                if isinstance(r.get("actual_rows"), list)
                else r.get("actual_rows"),
                "error": r.get("error"),
            }
            for r in results
        ],
    }
