"""Versioned Data Catalog API bounds and source visibility contracts."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from foundry.catalog.models import AssetDescriptor
from foundry.catalog.repository import CatalogRepository
from foundry.catalog.service import CatalogService
from foundry.console.api import catalog as catalog_api
from foundry.console.api import projection as projection_api
from foundry.console.app import app
from foundry.readmodel import ReadModel


def _service_with_assets(*assets: AssetDescriptor) -> CatalogService:
    repository = CatalogRepository()
    repository.replace_projection(
        assets=list(assets),
        storage_objects=[],
        snapshots=[],
        lineage_edges=[],
        refreshed_at="2026-12-01T00:00:00Z",
    )
    return CatalogService(repository, collectors=[])


def _asset(asset_id: str, *, source_id: str | None, asset_type: str = "parquet_dataset"):
    return AssetDescriptor(
        asset_id=asset_id,
        name=asset_id,
        description="Test catalog asset",
        asset_type=asset_type,
        data_layer="lake" if asset_type == "parquet_dataset" else "projection",
        source_id=source_id,
        storage_backend="parquet_lake" if asset_type == "parquet_dataset" else "postgres",
        data_format="parquet" if asset_type == "parquet_dataset" else "read_model",
        collected_at="2026-12-01T00:00:00Z",
    )


def test_search_hides_sources_without_grant_and_returns_scoped_assets(
    monkeypatch,
):
    service = _service_with_assets(
        _asset("dataset:ais", source_id="urn:source:ais"),
        _asset("dataset:radar", source_id="urn:source:radar"),
    )
    monkeypatch.setattr(catalog_api, "get_catalog_service", lambda: service)
    monkeypatch.setenv("FOUNDRY_PROVENANCE_TOKENS", '{"ais-reader":["ais"]}')

    with TestClient(app) as client:
        anonymous = client.get("/api/v1/catalog/assets")
        scoped = client.get(
            "/api/v1/catalog/assets", headers={"Authorization": "Bearer ais-reader"}
        )

    assert anonymous.status_code == 200
    assert anonymous.json()["total"] == 0
    assert scoped.status_code == 200
    assert [item["asset_id"] for item in scoped.json()["items"]] == ["dataset:ais"]


def test_refresh_requires_all_source_scope(monkeypatch):
    class RefreshService:
        def refresh(self, *, force: bool) -> dict:
            return {
                "refreshed": True,
                "last_refresh_at": "2026-12-01T00:00:00Z",
                "assets": 2,
                "storage_objects": 3,
                "snapshots": 1,
                "lineage_edges": 1,
            }

    monkeypatch.setattr(catalog_api, "get_catalog_service", RefreshService)
    monkeypatch.setenv("FOUNDRY_PROVENANCE_TOKENS", '{"admin":["*"]}')

    with TestClient(app) as client:
        anonymous = client.post("/api/v1/catalog/refresh")
        authorized = client.post(
            "/api/v1/catalog/refresh", headers={"Authorization": "Bearer admin"}
        )

    assert anonymous.status_code == 403
    assert authorized.status_code == 200
    assert authorized.json()["assets"] == 2


def test_search_and_preview_enforce_request_bounds(monkeypatch):
    service = _service_with_assets(_asset("dataset:ais", source_id="ais"))
    monkeypatch.setattr(catalog_api, "get_catalog_service", lambda: service)
    monkeypatch.setenv("FOUNDRY_PROVENANCE_TOKENS", '{"admin":["*"]}')

    with TestClient(app) as client:
        search = client.get(
            "/api/v1/catalog/assets?limit=201",
            headers={"Authorization": "Bearer admin"},
        )
        paged_preview = client.get(
            "/api/v1/catalog/assets/dataset%3Aais/preview?offset=100001",
            headers={"Authorization": "Bearer admin"},
        )
        preview = client.get(
            "/api/v1/catalog/assets/dataset%3Aais/preview?offset=10000001",
            headers={"Authorization": "Bearer admin"},
        )

    assert search.status_code == 422
    assert paged_preview.status_code == 200
    assert preview.status_code == 422


def test_read_model_preview_filters_before_pagination_and_reports_bad_values(
    monkeypatch,
):
    service = _service_with_assets(
        _asset("dataset:read-model", source_id=None, asset_type="read_model")
    )
    model = ReadModel()
    first_seen = datetime(2026, 11, 30, tzinfo=UTC)
    model.upsert_entity("entity:a", "Vessel", "Patrol Alpha", first_seen)
    model.upsert_entity("entity:b", "Vessel", "Patrol Bravo", first_seen)
    model.upsert_entity("entity:c", "Station", "Harbor Control", first_seen)
    monkeypatch.setattr(catalog_api, "get_catalog_service", lambda: service)
    monkeypatch.setattr(projection_api, "_read_model", lambda: model)
    monkeypatch.setenv("FOUNDRY_PROVENANCE_TOKENS", '{"admin":["*"]}')
    headers = {"Authorization": "Bearer admin"}

    with TestClient(app) as client:
        filtered = client.get(
            "/api/v1/catalog/assets/dataset%3Aread-model/preview",
            params={
                "record_type": "entities",
                "filter_col": "name",
                "filter_val": "patrol",
                "filter_operator": "contains",
                "sort_by": "name",
                "limit": 1,
                "offset": 1,
            },
            headers=headers,
        )
        invalid_filter = client.get(
            "/api/v1/catalog/assets/dataset%3Aread-model/preview",
            params={
                "record_type": "locations",
                "filter_col": "latitude",
                "filter_val": "not-a-number",
                "filter_operator": "gt",
            },
            headers=headers,
        )

    assert filtered.status_code == 200
    assert filtered.json()["total_available"] == 2
    assert filtered.json()["filter_scope"] == "read_model_index"
    assert filtered.json()["records"][0]["name"] == "Patrol Bravo"
    assert invalid_filter.status_code == 400


def test_quality_api_accepts_incomplete_and_profile_exposes_sampling_scope(monkeypatch):
    class Service:
        def evaluate_quality(self, asset_id, *, scope):
            return {
                "asset_id": asset_id,
                "evaluated_at": "2026-12-06T00:00:00Z",
                "overall_status": "incomplete",
                "checks": [],
            }

        def profile_dataset(self, asset_id, **_kwargs):
            return {
                "asset_id": asset_id,
                "profiled_at": "2026-12-06T00:00:00Z",
                "stat_mode": "sampled",
                "sample_size": 3,
                "record_count": 100,
                "dataset_version": "v1",
                "fields": [],
                "sampling_method": "head_middle_tail_windows_nonrepresentative",
                "sampling_offsets": [0, 50, 99],
            }

    monkeypatch.setattr(catalog_api, "get_catalog_service", Service)
    monkeypatch.setenv("FOUNDRY_PROVENANCE_TOKENS", '{"admin":["*"]}')
    headers = {"Authorization": "Bearer admin"}
    with TestClient(app) as client:
        quality = client.get("/api/v1/catalog/assets/dataset%3Atest/quality", headers=headers)
        profile = client.get("/api/v1/catalog/assets/dataset%3Atest/profile", headers=headers)
    assert quality.status_code == 200 and quality.json()["overall_status"] == "incomplete"
    assert profile.status_code == 200 and profile.json()["sampling_offsets"] == [0, 50, 99]
