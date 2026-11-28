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
from ontology_utils import find_module_files  # noqa: E402
from pyshacl import validate as shacl_validate  # noqa: E402
from rdflib import RDF, Graph, URIRef  # noqa: E402
from rdflib.namespace import OWL, RDFS, SH  # noqa: E402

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
    EVENT_TYPE_REVIEW_RESOLVED,
    EventLog,
    make_event,
)
from foundry.identity import IdentityEvidence, IdentityService  # noqa: E402
from foundry.lake import default_lake_root, persist_events  # noqa: E402
from foundry.merge import merge_entities, split_entities  # noqa: E402
from foundry.paths import production_event_log_path  # noqa: E402
from foundry.storage import identity_service_for_log  # noqa: E402
from foundry.target_identity import (  # noqa: E402
    TargetIdentityError,
    cached_target_identity,
)

router = APIRouter(prefix="/admin", tags=["admin"])

TOKEN_ENV = "FOUNDRY_CONSOLE_TOKEN"
LOG_ENV = "FOUNDRY_ADMIN_LOG"
DEFAULT_LOG = production_event_log_path()
ADMIN_EVENT_SEARCH_SCAN_LIMIT = 10_000


def _admin_log_path() -> Path:
    explicit = os.environ.get(LOG_ENV)
    if explicit:
        return Path(explicit)
    return DEFAULT_LOG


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
    queued: dict[str, dict] = {}
    if log.has_data():
        for event in log.iter_all():
            if event.event_type == EVENT_TYPE_REVIEW_QUEUED:
                queued[event.event_id] = {
                    "event_id": event.event_id,
                    "occurred_at": event.occurred_at,
                    **event.payload,
                }
            elif event.event_type == EVENT_TYPE_REVIEW_RESOLVED:
                queued.pop(event.payload.get("review_event_id"), None)
    items = list(queued.values())
    return {"count": len(items), "items": items}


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
    total, recent = log.recent_events(limit=limit, event_types=target_types)
    for event in recent:
        payload = dict(event.payload)
        can_rollback = event.event_type == EVENT_TYPE_ENTITY_MERGED
        summary = ""
        if event.event_type == EVENT_TYPE_ENTITY_MERGED:
            summary = f"Merged {payload.get('duplicate_id')} into {payload.get('survivor_id')}"
        elif event.event_type == EVENT_TYPE_ENTITY_SPLIT:
            summary = f"Split {payload.get('duplicate_id')} from {payload.get('survivor_id')}"
        elif event.event_type == EVENT_TYPE_EXTERNAL_ID_BOUND:
            src = payload.get("external_source")
            ext = payload.get("external_id")
            cid = payload.get("canonical_id")
            summary = f"Bound {src}:{ext} -> {cid}"
        elif event.event_type == EVENT_TYPE_REVIEW_QUEUED:
            summary = f"Queued {payload.get('reference_name')} ({payload.get('reason', '')})"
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
    return {"total": total, "items": events}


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
    if request.action not in {"dismiss", "resolve"}:
        raise HTTPException(
            status_code=422,
            detail="action must be dismiss, resolve, or cannot_link",
        )

    review_event = None
    dismissal = None
    for event in log.iter_all():
        if event.event_type == EVENT_TYPE_REVIEW_QUEUED and event.event_id == request.event_id:
            review_event = event
        elif (
            event.event_type == EVENT_TYPE_REVIEW_RESOLVED
            and event.payload.get("review_event_id") == request.event_id
        ):
            dismissal = event
    if review_event is None:
        raise HTTPException(status_code=404, detail="review event was not found")
    if dismissal is None:
        dismissal = make_event(
            EVENT_TYPE_REVIEW_RESOLVED,
            {
                "review_event_id": request.event_id,
                "action": request.action,
                "reason": request.reason,
                "actor": request.actor,
                "external_source": review_event.payload.get("external_source"),
            },
        )
        log.append(dismissal)
        lake_rows = _persist_to_lake([dismissal])
    else:
        lake_rows = 0
    return {
        "status": "resolved",
        "action": request.action,
        "event_id": dismissal.event_id,
        "lake_rows": lake_rows,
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
    if not search:
        event_types = (event_type,) if event_type else None
        total, recent = log.recent_events(limit=limit, event_types=event_types)
        events = recent
        has_more = total is not None and total > len(events)
        truncated = False
    else:
        events = []
        has_more = False
        truncated = False
        needle = search.lower()
        event_types = (event_type,) if event_type else None
        for scanned, event in enumerate(log.iter_recent_events(event_types=event_types), start=1):
            if scanned > ADMIN_EVENT_SEARCH_SCAN_LIMIT:
                truncated = True
                break
            payload_str = str(event.payload).lower()
            if needle not in event.event_id.lower() and needle not in payload_str:
                continue
            if len(events) == limit:
                has_more = True
                break
            events.append(event)
        total = None if has_more or truncated else len(events)

    items = [
        {
            "event_id": event.event_id,
            "event_type": event.event_type,
            "occurred_at": event.occurred_at,
            "payload": event.payload,
        }
        for event in events
    ]
    return {
        "total": total,
        "has_more": has_more,
        "truncated": truncated,
        "scan_limit": ADMIN_EVENT_SEARCH_SCAN_LIMIT if truncated else None,
        "items": items,
    }


@router.get("/geospatial/features")
def admin_geospatial_features(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
    limit: Annotated[int, Query(ge=1, le=5000)] = 2000,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
    west: Annotated[float | None, Query(ge=-180, le=180)] = None,
    south: Annotated[float | None, Query(ge=-90, le=90)] = None,
    east: Annotated[float | None, Query(ge=-180, le=180)] = None,
    north: Annotated[float | None, Query(ge=-90, le=90)] = None,
) -> dict:
    """Return paged source-backed point observations from the read projection."""
    _check_read_token(authorization, session_token, request)
    bounds = (west, south, east, north)
    if any(value is not None for value in bounds) and any(value is None for value in bounds):
        raise HTTPException(
            status_code=400,
            detail="west, south, east, and north are required together",
        )
    if south is not None and north is not None and south > north:
        raise HTTPException(status_code=400, detail="south must not exceed north")
    bbox = (west, south, east, north) if all(value is not None for value in bounds) else None
    page = _read_model().geospatial_positions_page(limit=limit, offset=offset, bbox=bbox)
    features = [
        {
            "type": "Feature",
            "id": f"{position['entity_id']}|{position['location_uri']}",
            "geometry": {
                "type": "Point",
                "coordinates": [position["longitude"], position["latitude"]],
            },
            "properties": {
                "entity_id": position["entity_id"],
                "name": position["name"],
                "entity_type": position["entity_type"],
                "category": "source-observation",
                "location_uri": position["location_uri"],
                "observed_at": position["observed_at"],
                "recorded_at": position["recorded_at"],
                "source_ids": position["source_ids"],
                "assertion_ids": position["assertion_ids"],
                "identity_reports": position.get("identity_reports", []),
                "location_conflict": position["location_conflict"],
            },
        }
        for position in page.items
    ]
    latest_observed_at = (
        features[0]["properties"]["observed_at"] if features and offset == 0 else None
    )
    return {
        "type": "FeatureCollection",
        "features": features,
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
        "has_more": page.has_more,
        "latest_observed_at": latest_observed_at,
        "bbox": dict(zip(("west", "south", "east", "north"), bbox, strict=True))
        if bbox is not None
        else None,
    }


@router.get("/geospatial/identity")
def admin_geospatial_identity(
    request: Request,
    entity_id: str = Query(min_length=1, max_length=500),
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Look up public identity metadata by an entity's exact external identifier."""
    _check_read_token(authorization, session_token, request)
    log = EventLog(_admin_log_path())
    identity, _apply_projection = _admin_identity(log)
    canonical_id = identity.merged_into(entity_id) or entity_id
    if not identity.knows(canonical_id):
        raise HTTPException(status_code=404, detail="entity identity is unavailable")

    _entity_type, _aliases, external_ids = identity.identity(canonical_id)
    supported = [
        (namespace, value)
        for namespace in (
            "icao24",
            "opensky-icao24",
            "adsb-lol-icao24",
            "adsb-fi-icao24",
            "ais-mmsi",
            "mmsi",
            "openwaters-mmsi",
            "openwaters-vessel-key",
        )
        for value in sorted(external_ids.get(namespace, ()))
    ]
    if not supported:
        return {"identity": None, "reason": "entity has no supported exact identifier"}

    # If a canonical entity has several IDs in a supported namespace, avoid
    # choosing a possibly stale or conflicting source identifier arbitrarily.
    namespace = supported[0][0]
    candidates = [item for item in supported if item[0] == namespace]
    if len(candidates) != 1:
        raise HTTPException(status_code=409, detail="entity has ambiguous external identifiers")
    try:
        target_identity = cached_target_identity(*candidates[0])
    except TargetIdentityError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if target_identity is None:
        raise HTTPException(status_code=404, detail="identity metadata was not found")
    return {"identity": target_identity}


def _ontology_graph_payload() -> dict:
    """Build graph nodes and links directly from the loaded ontology modules."""
    graph = Graph()
    module_paths = find_module_files()
    for module_path in module_paths:
        graph.parse(module_path.as_posix(), format="turtle")

    type_groups = {
        OWL.Class: "class",
        RDFS.Class: "class",
        OWL.ObjectProperty: "object_property",
        OWL.DatatypeProperty: "datatype_property",
        OWL.AnnotationProperty: "annotation_property",
        RDF.Property: "property",
    }
    relation_predicates = {
        RDFS.subClassOf,
        RDFS.subPropertyOf,
        RDFS.domain,
        RDFS.range,
        OWL.equivalentClass,
        OWL.inverseOf,
    }
    priority = {
        "class": 0,
        "object_property": 1,
        "datatype_property": 2,
        "annotation_property": 3,
        "property": 4,
    }
    groups: dict[URIRef, str] = {}
    for rdf_type, group in type_groups.items():
        for term in graph.subjects(RDF.type, rdf_type):
            if isinstance(term, URIRef):
                old_group = groups.get(term)
                if old_group is None or priority[group] < priority[old_group]:
                    groups[term] = group

    raw_links = []
    for predicate in relation_predicates:
        for subject, target in graph.subject_objects(predicate):
            if isinstance(subject, URIRef) and isinstance(target, URIRef):
                raw_links.append((subject, target, predicate))
                groups.setdefault(subject, "term")
                groups.setdefault(target, "term")

    def term_name(term: URIRef) -> str:
        labels = sorted(
            graph.objects(term, RDFS.label),
            key=lambda label: (getattr(label, "language", None) != "en", str(label)),
        )
        if labels:
            return str(labels[0])
        value = str(term)
        return value.rsplit("#", 1)[-1].rsplit("/", 1)[-1]

    def term_description(term: URIRef) -> str:
        comments = sorted(str(comment) for comment in graph.objects(term, RDFS.comment))
        return comments[0] if comments else ""

    degree: dict[URIRef, int] = {}
    for subject, target, _predicate in raw_links:
        degree[subject] = degree.get(subject, 0) + 1
        degree[target] = degree.get(target, 0) + 1

    sorted_terms = sorted(groups, key=str)
    max_nodes = 1000
    selected_terms = set(sorted_terms[:max_nodes])
    nodes = []
    colors = {
        "class": "#38bdf8",
        "object_property": "#a78bfa",
        "datatype_property": "#34d399",
        "annotation_property": "#fbbf24",
        "property": "#f472b6",
        "term": "#94a3b8",
    }
    for term in sorted_terms[:max_nodes]:
        group = groups[term]
        nodes.append(
            {
                "id": str(term),
                "name": term_name(term),
                "description": term_description(term),
                "group": group,
                "val": min(24, 8 + degree.get(term, 0)),
                "color": colors[group],
            }
        )
    links = [
        {
            "source": str(subject),
            "target": str(target),
            "type": str(predicate).rsplit("#", 1)[-1].rsplit("/", 1)[-1],
        }
        for subject, target, predicate in raw_links
        if subject in selected_terms and target in selected_terms
    ]
    return {
        "nodes": nodes,
        "links": links,
        "total_nodes": len(groups),
        "total_links": len(raw_links),
        "truncated": len(groups) > max_nodes,
        "modules": [path.name for path in module_paths],
    }


@router.get("/graph/3d")
def admin_graph_3d(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict:
    """Return nodes and links from declared ontology terms and axioms."""
    _check_read_token(authorization, session_token, request)
    return _ontology_graph_payload()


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
    """Run the registered competency queries and return per-query performance and pass/fail."""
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


@router.get("/analytics/timeseries")
def admin_analytics_timeseries(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
    limit: Annotated[int, Query(ge=10, le=1000)] = 500,
) -> dict:
    """Return indexed event timeseries, entity type breakdown, and geospatial coverage."""
    _check_read_token(authorization, session_token, request)
    log = EventLog(_admin_log_path())
    total_events, recent = log.recent_events(limit=limit)

    by_type: dict[str, int] = {}
    timeline_map: dict[str, dict] = {}
    for event in recent:
        etype = event.event_type
        by_type[etype] = by_type.get(etype, 0) + 1
        day = (event.occurred_at or "unknown")[:10]
        bucket = timeline_map.setdefault(day, {"date": day, "total": 0, "by_type": {}})
        bucket["total"] += 1
        bucket["by_type"][etype] = bucket["by_type"].get(etype, 0) + 1

    timeline = [timeline_map[day] for day in sorted(timeline_map)]

    model = _read_model()
    identity, _ = _admin_identity(log)
    stats = model.stats()
    entity_type_counts: dict[str, int] = {}
    for entity_id in identity.store.entity_ids():
        rec = identity.store.get(entity_id)
        if rec is None:
            continue
        entity_type_counts[rec.entity_type] = entity_type_counts.get(rec.entity_type, 0) + 1

    geo_page = model.geospatial_positions_page(limit=2000, offset=0)
    conflicts = sum(1 for item in geo_page.items if item.get("location_conflict"))
    sources = {src for item in geo_page.items for src in item.get("source_ids", ())}

    return {
        "total_events": total_events if total_events is not None else len(recent),
        "sampled_events": len(recent),
        "by_type": by_type,
        "timeline": timeline,
        "entity_types": [
            {"entity_type": etype, "count": count}
            for etype, count in sorted(
                entity_type_counts.items(), key=lambda pair: (-pair[1], pair[0])
            )
        ],
        "stats": stats,
        "geospatial_summary": {
            "total_located": geo_page.total,
            "conflicts": conflicts,
            "unique_sources": len(sources),
        },
    }


@router.get("/geospatial/heatmap")
def admin_geospatial_heatmap(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
    limit: Annotated[int, Query(ge=1, le=5000)] = 2000,
) -> dict:
    """Return weighted [lat, lon, intensity] points for the tactical heatmap layer."""
    _check_read_token(authorization, session_token, request)
    page = _read_model().geospatial_positions_page(limit=limit, offset=0)
    points = []
    conflicts = 0
    for pos in page.items:
        is_conflict = bool(pos.get("location_conflict"))
        if is_conflict:
            conflicts += 1
        points.append([pos["latitude"], pos["longitude"], 1.0 if is_conflict else 0.65])
    return {
        "count": len(points),
        "conflicts": conflicts,
        "points": points,
    }


@router.get("/entities/export")
def admin_entities_export(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
    format: Annotated[str, Query(pattern="^(json|geojson)$")] = "json",
    limit: Annotated[int, Query(ge=1, le=5000)] = 2000,
) -> dict:
    """Export projected entities or GeoJSON positions for offline analysis."""
    _check_read_token(authorization, session_token, request)
    model = _read_model()
    if format == "geojson":
        page = model.geospatial_positions_page(limit=limit, offset=0)
        features = [
            {
                "type": "Feature",
                "id": f"{pos['entity_id']}|{pos['location_uri']}",
                "geometry": {
                    "type": "Point",
                    "coordinates": [pos["longitude"], pos["latitude"]],
                },
                "properties": {
                    "entity_id": pos["entity_id"],
                    "name": pos["name"],
                    "entity_type": pos["entity_type"],
                    "observed_at": pos["observed_at"],
                    "source_ids": pos["source_ids"],
                    "location_conflict": pos["location_conflict"],
                },
            }
            for pos in page.items
        ]
        return {"type": "FeatureCollection", "total": len(features), "features": features}

    log = EventLog(_admin_log_path())
    identity, _ = _admin_identity(log)
    items = []
    for entity_id in identity.store.entity_ids():
        rec = identity.store.get(entity_id)
        if rec is None:
            continue
        loc = model.current_location(entity_id)
        items.append(
            {
                "entity_id": entity_id,
                "entity_type": rec.entity_type,
                "aliases": sorted(rec.aliases),
                "location_uri": loc.location_uri if loc else None,
            }
        )
        if len(items) >= limit:
            break
    return {"format": "json", "total": len(items), "items": items}
