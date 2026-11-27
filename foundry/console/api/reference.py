"""Source-backed vehicle reference query endpoints."""

from __future__ import annotations

import json
import os
import threading
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi import Path as PathParam

from foundry.console.api.provenance_access import ProvenanceScope, provenance_scope
from foundry.postgres import shared_database
from foundry.postgres_reference import PostgresVehicleReferenceReadModel
from foundry.query_service import DEFAULT_PAGE_SIZE, DEFAULT_TIMEOUT_MS, MAX_PAGE_SIZE, QueryService
from foundry.readmodel import ReadModel
from foundry.reference import (
    default_reference_root,
    read_reference_snapshot,
)
from foundry.reference_query import MemoryReferenceReadModel
from foundry.reference_sources.ais_types import AIS_GROUP_SCHEME_ID, AIS_SCHEME_ID
from foundry.reference_sources.icao_doc8643 import ICAO_SCHEME_ID
from foundry.reference_sources.wikidata_vehicles import WIKIDATA_ENTITY_SCHEME

router = APIRouter(prefix="/v1/reference", tags=["vehicle reference"])

MAX_IN_MEMORY_REFERENCE_RECORDS = 25_000
_reference_cache: MemoryReferenceReadModel | None = None
_reference_cache_key: tuple | None = None
_reference_lock = threading.Lock()
_SCHEME_ALIASES = {
    "ais": AIS_SCHEME_ID,
    "ais-groups": AIS_GROUP_SCHEME_ID,
    "icao": ICAO_SCHEME_ID,
    "wikidata": WIKIDATA_ENTITY_SCHEME,
}


def _memory_reference_model() -> MemoryReferenceReadModel:
    """Load latest normalized source snapshots and cache by manifest state."""
    global _reference_cache, _reference_cache_key
    root = default_reference_root().expanduser().resolve()
    manifests = tuple(sorted((root / "sources").glob("*/manifest.json")))
    key = tuple(
        (path.as_posix(), path.stat().st_mtime_ns, path.stat().st_size) for path in manifests
    )
    with _reference_lock:
        if _reference_cache is not None and _reference_cache_key == key:
            return _reference_cache
        snapshots = []
        total_records = 0
        for path in manifests:
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict) or not isinstance(
                    manifest.get("snapshots"), list
                ):
                    raise ValueError("manifest has no snapshot list")
                source_id = manifest["source_id"]
                latest_id = manifest.get("latest")
                latest = next(
                    (
                        entry
                        for entry in manifest["snapshots"]
                        if isinstance(entry, dict) and entry.get("id") == latest_id
                    ),
                    None,
                )
                if latest is None or not isinstance(latest.get("rows"), dict):
                    raise ValueError("manifest latest snapshot has no row counts")
                row_counts = [int(count) for count in latest["rows"].values()]
                if any(count < 0 for count in row_counts):
                    raise ValueError("manifest latest snapshot has a negative row count")
                total_records += sum(row_counts)
            except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
                raise RuntimeError(f"invalid reference snapshot manifest {path}: {exc}") from exc
            if total_records > MAX_IN_MEMORY_REFERENCE_RECORDS:
                raise RuntimeError(
                    "local in-memory reference API is limited to "
                    f"{MAX_IN_MEMORY_REFERENCE_RECORDS:,} records; set "
                    "FOUNDRY_DATABASE_URL to use the PostgreSQL read model"
                )
            try:
                snapshots.append(read_reference_snapshot(root, source_id))
            except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
                raise RuntimeError(f"invalid reference snapshot manifest {path}: {exc}") from exc
        _reference_cache = MemoryReferenceReadModel(snapshots)
        _reference_cache_key = key
        return _reference_cache


def reference_query_service() -> QueryService:
    """Bind the reference index to the shared, validated QueryService facade."""
    dsn = os.environ.get("FOUNDRY_DATABASE_URL")
    adapter = (
        PostgresVehicleReferenceReadModel(shared_database(dsn))
        if dsn
        else _memory_reference_model()
    )
    return QueryService(ReadModel(), adapter)


def visible_reference_provenance(value: object, scope: ProvenanceScope) -> object:
    """Remove source and evidence metadata outside the caller's grant."""
    if isinstance(value, list):
        return [visible_reference_provenance(item, scope) for item in value]
    if isinstance(value, tuple):
        return [visible_reference_provenance(item, scope) for item in value]
    if not isinstance(value, dict):
        return value
    source_id = value.get("source_id")
    result = {
        key: item
        for key, item in value.items()
        if not (
            key in _PROVENANCE_FIELDS and isinstance(source_id, str) and not scope.allows(source_id)
        )
    }
    for field in ("from_source", "to_source"):
        source = result.get(field)
        if isinstance(source, str) and not scope.allows(source):
            result.pop(field, None)
    return {key: visible_reference_provenance(item, scope) for key, item in result.items()}


_PROVENANCE_FIELDS = frozenset(
    {
        "source_id",
        "source_record_key",
        "source_version",
        "license_id",
        "license_url",
        "retrieved_at",
        "evidence_locator",
        "evidence_text",
    }
)


def _query_error(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


def _page_body(page, key: str, scope: ProvenanceScope) -> dict:
    return {
        key: [visible_reference_provenance(item, scope) for item in page.items],
        "total": page.total,
        "limit": page.limit,
        "offset": page.offset,
        "has_more": page.has_more,
        "truncated": page.truncated,
    }


@router.get("/vehicle-types")
def get_vehicle_types(
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    scheme_id: Annotated[str | None, Query(max_length=2000)] = None,
    code: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    timeout_ms: Annotated[int, Query(ge=10, le=5_000)] = DEFAULT_TIMEOUT_MS,
) -> dict:
    """List classification concepts or find an exact code in one scheme."""
    try:
        page = reference_query_service().vehicle_types(
            scheme_id=scheme_id,
            code=code,
            limit=limit,
            offset=offset,
            timeout_ms=timeout_ms,
        )
    except ValueError as exc:
        raise _query_error(exc) from exc
    return _page_body(page, "vehicle_types", scope)


@router.get("/identifiers/{scheme}/{code}")
def get_vehicle_identifier(
    scheme: Annotated[str, PathParam(min_length=1, max_length=2000)],
    code: Annotated[str, PathParam(min_length=1, max_length=500)],
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    timeout_ms: Annotated[int, Query(ge=10, le=5_000)] = DEFAULT_TIMEOUT_MS,
) -> dict:
    """Resolve one code without looking for equal strings in other schemes."""
    scheme_id = _SCHEME_ALIASES.get(scheme, scheme)
    try:
        result = reference_query_service().vehicle_identifier(
            scheme_id, code, timeout_ms=timeout_ms
        )
    except ValueError as exc:
        raise _query_error(exc) from exc
    return visible_reference_provenance(result, scope)


@router.get("/identifiers")
def get_vehicle_identifier_by_scheme_id(
    scheme_id: Annotated[str, Query(min_length=1, max_length=2000)],
    code: Annotated[str, Query(min_length=1, max_length=500)],
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    timeout_ms: Annotated[int, Query(ge=10, le=5_000)] = DEFAULT_TIMEOUT_MS,
) -> dict:
    """Look up a code when its full IRI scheme is not a path-safe slug."""
    try:
        result = reference_query_service().vehicle_identifier(
            scheme_id, code, timeout_ms=timeout_ms
        )
    except ValueError as exc:
        raise _query_error(exc) from exc
    return visible_reference_provenance(result, scope)


@router.get("/models/{model_id}")
def get_vehicle_model(
    model_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    timeout_ms: Annotated[int, Query(ge=10, le=5_000)] = DEFAULT_TIMEOUT_MS,
) -> dict:
    """Return one reference model, its source records, identifiers and relations."""
    try:
        model = reference_query_service().vehicle_model(model_id, timeout_ms=timeout_ms)
    except ValueError as exc:
        raise _query_error(exc) from exc
    if model is None:
        raise HTTPException(status_code=404, detail=f"unknown vehicle model {model_id}")
    return {"model": visible_reference_provenance(model, scope)}


@router.get("/models/{model_id}/variants")
def get_vehicle_model_variants(
    model_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    timeout_ms: Annotated[int, Query(ge=10, le=5_000)] = DEFAULT_TIMEOUT_MS,
) -> dict:
    """List variants only where the source asserts a direct variant relation."""
    try:
        page = reference_query_service().vehicle_model_variants(
            model_id, limit=limit, offset=offset, timeout_ms=timeout_ms
        )
    except ValueError as exc:
        raise _query_error(exc) from exc
    return _page_body(page, "variants", scope)


@router.get("/models/{model_id}/specifications")
def get_vehicle_model_specifications(
    model_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    timeout_ms: Annotated[int, Query(ge=10, le=5_000)] = DEFAULT_TIMEOUT_MS,
) -> dict:
    """List direct model and linked specification assertions with evidence."""
    try:
        page = reference_query_service().vehicle_model_specifications(
            model_id, limit=limit, offset=offset, timeout_ms=timeout_ms
        )
    except ValueError as exc:
        raise _query_error(exc) from exc
    return _page_body(page, "specifications", scope)


@router.get("/design-classes/{design_class_id}/specifications")
def get_vehicle_design_class_specifications(
    design_class_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    timeout_ms: Annotated[int, Query(ge=10, le=5_000)] = DEFAULT_TIMEOUT_MS,
) -> dict:
    """List source-backed specifications attached to a vehicle design class."""
    try:
        page = reference_query_service().vehicle_reference_specifications(
            design_class_id, limit=limit, offset=offset, timeout_ms=timeout_ms
        )
    except ValueError as exc:
        raise _query_error(exc) from exc
    return _page_body(page, "specifications", scope)


@router.get("/models/{model_id}/evidence")
def get_vehicle_model_evidence(
    model_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    timeout_ms: Annotated[int, Query(ge=10, le=5_000)] = DEFAULT_TIMEOUT_MS,
) -> dict:
    """List source records, assertions and crosswalk candidates for a model."""
    try:
        page = reference_query_service().vehicle_model_evidence(
            model_id, limit=limit, offset=offset, timeout_ms=timeout_ms
        )
    except ValueError as exc:
        raise _query_error(exc) from exc
    return _page_body(page, "evidence", scope)


@router.get("/crosswalks")
def get_vehicle_crosswalks(
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    status: Annotated[str | None, Query(max_length=80)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    timeout_ms: Annotated[int, Query(ge=10, le=5_000)] = DEFAULT_TIMEOUT_MS,
) -> dict:
    """List reference mappings and their candidate or adjudicated status."""
    try:
        page = reference_query_service().vehicle_crosswalks(
            status=status,
            limit=limit,
            offset=offset,
            timeout_ms=timeout_ms,
        )
    except ValueError as exc:
        raise _query_error(exc) from exc
    return _page_body(page, "crosswalks", scope)


def reset_reference_cache() -> None:
    """Clear the local snapshot cache between tests or offline refreshes."""
    global _reference_cache, _reference_cache_key
    with _reference_lock:
        _reference_cache = None
        _reference_cache_key = None
