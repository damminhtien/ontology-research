"""Versioned Data Catalog REST API (/api/v1/catalog)."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from foundry.catalog.service import CatalogPathError, CatalogService
from foundry.console.api.provenance_access import ProvenanceScope, provenance_scope

router = APIRouter(prefix="/v1/catalog", tags=["catalog-v1"])


@lru_cache(maxsize=1)
def get_catalog_service() -> CatalogService:
    """Return singleton CatalogService instance (clearable in tests)."""
    return CatalogService()


@router.post("/refresh")
def catalog_refresh(force: bool = Query(default=True)) -> dict:
    """Trigger idempotent metadata refresh across all collectors."""
    return get_catalog_service().refresh(force=force)


@router.get("/assets")
def catalog_search_assets(
    q: str = Query(default="", max_length=200),
    asset_type: str | None = Query(default=None),
    data_layer: str | None = Query(default=None),
    source_id: str | None = Query(default=None),
    storage_backend: str | None = Query(default=None),
    data_format: str | None = Query(default=None),
    schema_version: str | None = Query(default=None),
    freshness_status: str | None = Query(default=None),
    quality_status: str | None = Query(default=None),
    min_records: int | None = Query(default=None, ge=0),
    max_records: int | None = Query(default=None, ge=0),
    min_size_bytes: int | None = Query(default=None, ge=0),
    max_size_bytes: int | None = Query(default=None, ge=0),
    updated_after: str | None = Query(default=None),
    updated_before: str | None = Query(default=None),
    sort_by: str = Query(default="name"),
    sort_dir: str = Query(default="asc", pattern="^(asc|desc)$"),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    """Feature 01 & 02: Search, filter, sort, and paginate catalog assets."""
    return get_catalog_service().search_assets(
        q=q,
        asset_type=asset_type,
        data_layer=data_layer,
        source_id=source_id,
        storage_backend=storage_backend,
        data_format=data_format,
        schema_version=schema_version,
        freshness_status=freshness_status,
        quality_status=quality_status,
        min_records=min_records,
        max_records=max_records,
        min_size_bytes=min_size_bytes,
        max_size_bytes=max_size_bytes,
        updated_after=updated_after,
        updated_before=updated_before,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=limit,
        offset=offset,
    )


@router.get("/assets/{asset_id:path}/detail")
def catalog_asset_detail(asset_id: str) -> dict:
    """Feature 03: Return 8-section metadata detail for a logical asset."""
    detail = get_catalog_service().get_asset_detail(asset_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Asset not found: {asset_id}")
    return detail


@router.post("/assets/{asset_id:path}/profile")
@router.get("/assets/{asset_id:path}/profile")
def catalog_asset_profile(
    asset_id: str,
    sample_limit: Annotated[int, Query(ge=10, le=500)] = 500,
    force: bool = Query(default=False),
) -> dict:
    """Feature 03: Compute or return cached dataset statistical profile."""
    try:
        return get_catalog_service().profile_dataset(
            asset_id, sample_limit=sample_limit, force=force
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Asset not found: {asset_id}") from exc


@router.get("/assets/{asset_id:path}/preview")
def catalog_asset_preview(
    asset_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    sort_by: str | None = Query(default=None),
    filter_col: str | None = Query(default=None),
    filter_val: str | None = Query(default=None),
) -> dict:
    """Feature 04: Bounded, provenance-aware, format-aware record preview."""
    try:
        return get_catalog_service().preview_dataset(
            asset_id,
            limit=limit,
            offset=offset,
            sort_by=sort_by,
            filter_col=filter_col,
            filter_val=filter_val,
            scope=scope,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Asset not found: {asset_id}") from exc
    except CatalogPathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/assets/{asset_id:path}/quality")
@router.get("/assets/{asset_id:path}/quality")
def catalog_asset_quality(asset_id: str) -> dict:
    """Feature 09: Evaluate physical, structural, and semantic quality checks."""
    try:
        return get_catalog_service().evaluate_quality(asset_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Asset not found: {asset_id}") from exc


@router.get("/assets/{asset_id:path}/lineage")
def catalog_asset_lineage(
    asset_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    direction: str = Query(default="both", pattern="^(upstream|downstream|both)$"),
    depth: Annotated[int, Query(ge=1, le=6)] = 3,
) -> dict:
    """Feature 10: Bounded upstream/downstream lineage traversal."""
    return get_catalog_service().get_lineage(
        asset_id, direction=direction, depth=depth, scope=scope
    )


@router.get("/sources")
def catalog_sources() -> dict:
    """Feature 05: List source contracts and ingestion status without secrets."""
    return get_catalog_service().list_sources()


@router.get("/storage")
def catalog_storage() -> dict:
    """Feature 06: Deduplicated physical storage breakdown and lake anomalies."""
    return get_catalog_service().storage_breakdown()


@router.get("/ontology-coverage")
def catalog_ontology_coverage(asset_id: str | None = Query(default=None)) -> dict:
    """Feature 07: Canonical ontology coverage and mapped terms."""
    return get_catalog_service().ontology_coverage(asset_id=asset_id)


@router.get("/snapshots/compare")
def catalog_snapshots_compare(
    left: str = Query(min_length=1),
    right: str = Query(min_length=1),
) -> dict:
    """Feature 08: Compare two dataset snapshots within resource limits."""
    try:
        return get_catalog_service().compare_snapshots(left, right)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Snapshot not found: {exc}") from exc
