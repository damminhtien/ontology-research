"""Versioned Data Catalog REST API (/api/v1/catalog)."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from foundry.catalog.service import CatalogPathError, CatalogService
from foundry.console.api.provenance_access import ProvenanceScope, provenance_scope

router = APIRouter(prefix="/v1/catalog", tags=["catalog-v1"])


class CatalogSearchResponse(BaseModel):
    """Paginated catalog inventory result."""

    api_version: Literal["v1"]
    total: int
    limit: int
    offset: int
    has_more: bool
    items: list[dict[str, Any]]


class CatalogPreviewResponse(BaseModel):
    """Bounded record preview with its filter and truncation scope."""

    api_version: Literal["v1"]
    asset_id: str
    data_format: str
    record_type: str | None
    limit: int
    offset: int
    returned: int
    total_available: int | None
    has_more: bool | None
    preview_status: str
    filter_scope: str
    filter_operator: str | None
    sort_scope: str
    selected_columns: list[str]
    truncated_by_byte_limit: bool
    records: list[dict[str, Any]]


class CatalogAssetDetailResponse(BaseModel):
    """Dataset metadata and linked inspection summaries."""

    asset: dict[str, Any]
    storage_objects: list[dict[str, Any]]
    profile: dict[str, Any] | None
    snapshots: list[dict[str, Any]]
    quality_history: list[dict[str, Any]]
    lineage: dict[str, Any]
    ontology_coverage: dict[str, Any]


class CatalogProfileResponse(BaseModel):
    """Cached exact, sampled, or estimated field profile."""

    asset_id: str
    profiled_at: str
    stat_mode: Literal["exact", "sampled", "estimated", "unavailable"]
    sample_size: int | None
    record_count: int | None
    dataset_version: str | None
    fields: list[dict[str, Any]]
    sampling_method: str = "not_recorded"
    sampling_offsets: list[int] = Field(default_factory=list)
    duplicate_count: int | None = None
    earliest_timestamp: str | None = None
    latest_timestamp: str | None = None


class CatalogQualityResponse(BaseModel):
    """Physical, structural, and semantic quality result."""

    asset_id: str
    evaluated_at: str
    overall_status: Literal["passed", "failed", "incomplete", "unknown", "not_evaluated"]
    checks: list[dict[str, Any]]
    policy_version: str = "legacy_unverified"


class CatalogSourcesResponse(BaseModel):
    """Source registry contract inventory."""

    total: int
    sources: list[dict[str, Any]]


class CatalogStorageResponse(BaseModel):
    """Deduplicated storage breakdown and bounded anomalies."""

    api_version: Literal["v1"]
    total_unique_objects: int
    total_registered_bytes: int | None
    unknown_size_objects: int
    unknown_registered_objects: int
    disk: dict[str, int | None]
    by_backend: dict[str, dict[str, Any]]
    by_layer: dict[str, dict[str, Any]]
    by_format: dict[str, dict[str, Any]]
    by_source: dict[str, dict[str, Any]]
    by_partition: dict[str, dict[str, Any]]
    by_dataset: dict[str, dict[str, Any]]
    by_snapshot: dict[str, dict[str, Any]]
    growth: dict[str, Any]
    anomalies: dict[str, Any]


class CatalogCoverageResponse(BaseModel):
    """Declared and observed ontology coverage evidence."""

    api_version: Literal["v1"]
    eligible_classes: int
    eligible_properties: int
    declared_mapped_classes: list[str]
    declared_mapped_properties: list[str]
    observed_classes: list[str]
    observed_properties: list[str]
    unknown_semantic_types: list[str]
    unknown_semantic_properties: list[str]
    unknown_semantic_terms_truncated: bool
    observed_class_counts: dict[str, int] | None
    observed_property_counts: dict[str, int] | None
    canonical_counts_status: str
    rdf_scan: dict[str, Any]
    rdf_dataset_count: int
    field_mappings: list[dict[str, Any]]
    field_mapping_count: int
    field_mappings_truncated: bool
    unmapped_fields: list[dict[str, Any]]
    unmapped_field_count: int
    unmapped_fields_truncated: bool
    coverage_asset_count: int
    required_property_coverage: dict[str, str]
    unused_class_count: int
    unused_property_count: int


class CatalogRefreshResponse(BaseModel):
    """Result of an idempotent catalog metadata refresh."""

    refreshed: bool
    last_refresh_at: str
    assets: int
    storage_objects: int
    snapshots: int
    lineage_edges: int


@lru_cache(maxsize=1)
def get_catalog_service() -> CatalogService:
    """Return singleton CatalogService instance (clearable in tests)."""
    return CatalogService()


@router.post("/refresh", response_model=CatalogRefreshResponse)
def catalog_refresh(
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    force: bool = Query(default=True),
) -> dict:
    """Trigger idempotent metadata refresh across all collectors."""
    if not scope.all_sources:
        raise HTTPException(status_code=403, detail="catalog refresh requires all-source access")
    return get_catalog_service().refresh(force=force)


@router.get("/assets", response_model=CatalogSearchResponse)
def catalog_search_assets(
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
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
    sort_by: str = Query(
        default="name", pattern="^(name|record_count|size_bytes|updated_at|asset_type|data_layer)$"
    ),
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
        scope=scope,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=limit,
        offset=offset,
    )


@router.get("/assets/{asset_id:path}/detail", response_model=CatalogAssetDetailResponse)
def catalog_asset_detail(
    asset_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
) -> dict:
    """Feature 03: Return 8-section metadata detail for a logical asset."""
    detail = get_catalog_service().get_asset_detail(asset_id, scope=scope)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Asset not found: {asset_id}")
    return detail


@router.post("/assets/{asset_id:path}/profile", response_model=CatalogProfileResponse)
@router.get("/assets/{asset_id:path}/profile", response_model=CatalogProfileResponse)
def catalog_asset_profile(
    asset_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    sample_limit: Annotated[int, Query(ge=10, le=500)] = 500,
    force: bool = Query(default=False),
) -> dict:
    """Feature 03: Compute or return cached dataset statistical profile."""
    try:
        return get_catalog_service().profile_dataset(
            asset_id, sample_limit=sample_limit, force=force, scope=scope
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Asset not found: {asset_id}") from exc
    except CatalogPathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/assets/{asset_id:path}/preview", response_model=CatalogPreviewResponse)
def catalog_asset_preview(
    asset_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0, le=10_000_000)] = 0,
    sort_by: str | None = Query(default=None, max_length=128),
    filter_col: str | None = Query(default=None, max_length=128),
    filter_val: str | None = Query(default=None, max_length=512),
    filter_operator: str = Query(default="contains", pattern="^(contains|eq|neq|gt|gte|lt|lte)$"),
    columns: str | None = Query(default=None, max_length=2048),
    record_type: str = Query(default="locations", pattern="^(locations|entities|assertions)$"),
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
            filter_operator=filter_operator,
            columns=columns.split(",") if columns else None,
            record_type=record_type,
            scope=scope,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Asset not found: {asset_id}") from exc
    except CatalogPathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/assets/{asset_id:path}/quality", response_model=CatalogQualityResponse)
@router.get("/assets/{asset_id:path}/quality", response_model=CatalogQualityResponse)
def catalog_asset_quality(
    asset_id: str,
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
) -> dict:
    """Feature 09: Evaluate physical, structural, and semantic quality checks."""
    try:
        return get_catalog_service().evaluate_quality(asset_id, scope=scope)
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
    try:
        return get_catalog_service().get_lineage(
            asset_id, direction=direction, depth=depth, scope=scope
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Asset not found") from exc


@router.get("/sources", response_model=CatalogSourcesResponse)
def catalog_sources(
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
) -> dict:
    """Feature 05: List source contracts and ingestion status without secrets."""
    return get_catalog_service().list_sources(scope=scope)


@router.get("/sources/runs")
def catalog_source_runs(
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    source_id: str = Query(min_length=1, max_length=256),
) -> dict:
    """Feature 05: Return the existing Crawl Control run history for one source."""
    try:
        return get_catalog_service().source_run_history(source_id, scope=scope)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Source not found") from exc


@router.get("/storage", response_model=CatalogStorageResponse)
def catalog_storage(
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
) -> dict:
    """Feature 06: Deduplicated physical storage breakdown and lake anomalies."""
    return get_catalog_service().storage_breakdown(scope=scope)


@router.get("/ontology-coverage", response_model=CatalogCoverageResponse)
def catalog_ontology_coverage(
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    asset_id: str | None = Query(default=None),
) -> dict:
    """Feature 07: Canonical ontology coverage and mapped terms."""
    return get_catalog_service().ontology_coverage(asset_id=asset_id, scope=scope)


@router.get("/snapshots/compare")
def catalog_snapshots_compare(
    scope: Annotated[ProvenanceScope, Depends(provenance_scope)],
    left: str = Query(min_length=1, max_length=512),
    right: str = Query(min_length=1, max_length=512),
) -> dict:
    """Feature 08: Compare two dataset snapshots within resource limits."""
    try:
        return get_catalog_service().compare_snapshots(left, right, scope=scope)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Snapshot not found: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
