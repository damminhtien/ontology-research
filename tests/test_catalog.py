"""Core Data Catalog indexing, safety, and read-model preview behavior."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from foundry.catalog.collectors import CollectorResult, MetadataCollector
from foundry.catalog.models import AssetDescriptor, StorageObjectDescriptor
from foundry.catalog.repository import CatalogRepository
from foundry.catalog.service import CatalogPathError, CatalogService
from foundry.console.api import ontology as ontology_api
from foundry.console.api import projection as projection_api
from foundry.console.api.provenance_access import ProvenanceScope
from foundry.namespaces import CORE_LOCATED_AT
from foundry.readmodel import ReadModel


def _asset(
    asset_id: str,
    name: str,
    *,
    source_id: str | None = None,
    metadata: dict | None = None,
) -> AssetDescriptor:
    return AssetDescriptor(
        asset_id=asset_id,
        name=name,
        description=f"{name} metadata",
        asset_type="parquet_dataset",
        data_layer="lake",
        source_id=source_id,
        storage_backend="parquet_lake",
        data_format="parquet",
        logical_record_count=12,
        physical_size_bytes=2048,
        collected_at="2026-11-30T00:00:00Z",
        tags=("reference",),
        schema_fields=({"name": "vessel_name", "physical_type": "string"},),
        metadata=metadata or {},
    )


class _FixtureCollector(MetadataCollector):
    collector_id = "fixture"

    def __init__(self, assets: list[AssetDescriptor]) -> None:
        self.assets = assets

    def collect(self, now_iso: str) -> CollectorResult:
        return CollectorResult(assets=self.assets)


class _FailingCollector(MetadataCollector):
    collector_id = "failure"

    def collect(self, now_iso: str) -> CollectorResult:
        raise RuntimeError("collector failed")


def test_search_uses_indexed_query_and_scope_before_pagination():
    repository = CatalogRepository()
    repository.replace_projection(
        assets=[
            _asset("dataset:ais:a", "Patrol Vessel Alpha", source_id="ais"),
            _asset("dataset:ais:b", "Patrol Vessel Bravo", source_id="ais"),
            _asset("dataset:radar:c", "Patrol Vessel Charlie", source_id="radar"),
        ],
        storage_objects=[],
        snapshots=[],
        lineage_edges=[],
        refreshed_at="2026-11-30T00:00:00Z",
    )

    total, page = repository.search_assets(
        q="patrol vessel",
        visible_source_ids=("ais",),
        sort_by="name",
        limit=1,
        offset=1,
    )

    assert total == 2
    assert [asset["asset_id"] for asset in page] == ["dataset:ais:b"]


def test_filtered_search_treats_like_wildcards_as_literal_text():
    repository = CatalogRepository()
    repository.replace_projection(
        assets=[
            _asset("dataset:ais:literal", "Coverage 100% actual", source_id="ais"),
            _asset("dataset:ais:other", "Coverage 1000 actual", source_id="ais"),
        ],
        storage_objects=[],
        snapshots=[],
        lineage_edges=[],
        refreshed_at="2026-11-30T00:00:00Z",
    )

    total, page = repository.search_assets(q="100%", source_id="ais")

    assert total == 1
    assert [asset["asset_id"] for asset in page] == ["dataset:ais:literal"]


def test_asset_detail_loads_ontology_coverage_from_the_console_model(
    monkeypatch: pytest.MonkeyPatch,
):
    vessel_iri = "https://example.test/ontology#Vessel"
    name_iri = "https://example.test/ontology#name"
    asset = AssetDescriptor(
        asset_id="dataset:ais:vessels",
        name="AIS vessels",
        description="Vessel source data.",
        asset_type="parquet_dataset",
        data_layer="lake",
        source_id="urn:source:ais",
        storage_backend="parquet_lake",
        data_format="parquet",
        collected_at="2026-11-30T00:00:00Z",
        ontology_classes=(vessel_iri,),
        ontology_properties=(name_iri,),
        schema_fields=(
            {"name": "vessel_name", "physical_type": "string", "mapped_iri": name_iri},
            {"name": "unmapped_code", "physical_type": "string"},
        ),
    )
    repository = CatalogRepository()
    repository.replace_projection(
        assets=[asset],
        storage_objects=[],
        snapshots=[],
        lineage_edges=[],
        refreshed_at="2026-11-30T00:00:00Z",
    )
    service = CatalogService(repository, collectors=[])

    class Counts:
        def catalog_semantic_counts(self):
            return {
                "entity_types": {vessel_iri: 3},
                "assertion_predicates": {name_iri: 7},
            }

    monkeypatch.setattr(
        ontology_api,
        "get_model",
        lambda: {
            "classes": {vessel_iri: {"label": "Vessel"}},
            "properties": [{"iri": name_iri, "kind": "datatype"}],
        },
    )
    monkeypatch.setattr(projection_api, "_read_model", lambda: Counts())

    detail = service.get_asset_detail(
        asset.asset_id,
        scope=ProvenanceScope(all_sources=True),
    )

    assert detail is not None
    coverage = detail["ontology_coverage"]
    assert coverage["declared_mapped_classes"] == [vessel_iri]
    assert coverage["declared_mapped_properties"] == [name_iri]
    assert coverage["observed_class_counts"] is None
    assert coverage["canonical_counts_status"] == "not_evaluated_for_asset"
    aggregate = service.ontology_coverage(scope=ProvenanceScope(all_sources=True))
    assert aggregate["observed_class_counts"] == {vessel_iri: 3}
    assert coverage["field_mapping_count"] == 1
    assert coverage["unmapped_field_count"] == 1
    assert coverage["required_property_coverage"]["status"] == "unknown"


def test_public_asset_and_storage_metadata_hide_credentials_and_paths():
    repository = CatalogRepository()
    asset = _asset(
        "dataset:private",
        "Private source",
        source_id="ais",
        metadata={
            "api_key": "key-value",
            "nested": {"token": "token-value", "path": "/private/source.json"},
            "location_uri": "catalog://lake/ais/data.parquet",
        },
    )
    obj = StorageObjectDescriptor(
        object_id="object:private",
        asset_id=asset.asset_id,
        storage_backend="local_fs",
        data_layer="raw",
        data_format="jsonl",
        location_key="file:///private/source.json",
        size_bytes=42,
        metadata={"password": "pw", "keep": "public"},
    )
    repository.replace_projection(
        assets=[asset],
        storage_objects=[obj],
        snapshots=[],
        lineage_edges=[],
        refreshed_at="2026-11-30T00:00:00Z",
    )

    public_asset = repository.get_asset(asset.asset_id)
    storage_object = repository.get_storage_objects(asset.asset_id)[0]

    assert public_asset is not None
    assert public_asset["metadata"] == {
        "nested": {},
        "location_uri": "catalog://lake/ais/data.parquet",
    }
    assert "key-value" not in repr(public_asset)
    assert "token-value" not in repr(public_asset)
    assert storage_object["location_key"] == "catalog-object://object:private"
    assert storage_object["metadata"] == {"keep": "public"}
    assert "file:///private/source.json" not in repr(storage_object)


def test_provenance_redaction_filters_nested_source_arrays_and_evidence():
    scope = ProvenanceScope(source_ids=frozenset({"ais"}))

    payload = CatalogService._redact_provenance(
        {
            "source_id": "urn:source:ais",
            "source_ids": ["urn:source:ais", "urn:source:radar"],
            "details": {
                "evidence": [
                    {"source_id": "urn:source:ais", "locator": "visible"},
                    {"source_id": "urn:source:radar", "locator": "restricted"},
                    {"locator": "unattributed"},
                ]
            },
        },
        scope,
    )

    assert payload == {
        "source_id": "urn:source:ais",
        "source_ids": ["urn:source:ais"],
        "details": {"evidence": [{"source_id": "urn:source:ais", "locator": "visible"}]},
    }


def test_refresh_keeps_last_complete_projection_when_collector_fails():
    repository = CatalogRepository()
    service = CatalogService(repository, [_FixtureCollector([_asset("dataset:old", "Old")])])
    first = service.refresh()
    service.collectors = [_FailingCollector()]

    with pytest.raises(RuntimeError, match="collector failed"):
        service.refresh(force=True)

    assert first["assets"] == 1
    assert repository.get_asset("dataset:old") is not None
    assert repository.get_asset("dataset:new") is None


@pytest.mark.parametrize(
    "location",
    [
        "file:///etc/passwd",
        "catalog://reference/../outside.json",
        "catalog://reference/%2e%2e/outside.json",
        "catalog://unknown/data.json",
        "catalog://reference/data.json?download=1",
    ],
)
def test_preview_location_resolver_rejects_unregistered_paths(location: str):
    with pytest.raises(CatalogPathError):
        CatalogService._resolve_location_uri(location)


def test_read_model_entity_filter_is_applied_before_offset_and_page_limit():
    model = ReadModel()
    first_seen = datetime(2026, 11, 1, tzinfo=UTC)
    model.upsert_entity("entity:a", "Vessel", "Patrol Alpha", first_seen)
    model.upsert_entity("entity:b", "Vessel", "Patrol Bravo", first_seen)
    model.upsert_entity("entity:c", "Station", "Harbor Control", first_seen)

    page = model.catalog_entities_page(
        limit=1,
        offset=1,
        filter_col="name",
        filter_val="patrol",
        filter_operator="contains",
        sort_by="name",
    )

    assert page.total == 2
    assert [item.name for item in page.items] == ["Patrol Bravo"]
    assert page.has_more is False


def test_read_model_location_preview_filters_typed_values_before_paging():
    model = ReadModel()
    source_id = "urn:source:ais"
    seen_at = datetime(2026, 11, 30, tzinfo=UTC)
    entities = [
        ("entity:low", 9.5, 1.0),
        ("entity:a", 10.5, 2.0),
        ("entity:b", 12.5, 3.0),
    ]
    for entity_id, latitude, longitude in entities:
        model.upsert_entity(entity_id, "Vessel", entity_id, seen_at)
        model.add_assertion(
            {
                "assertion_id": f"assertion:{entity_id}",
                "subject_id": entity_id,
                "predicate_iri": CORE_LOCATED_AT,
                "object": {
                    "kind": "location",
                    "value": f"urn:osint:crs84:{latitude}:{longitude}",
                },
                "valid_from": "2026-11-30T00:00:00Z",
                "source_ids": [source_id],
                "evidence": [],
                "recorded_at": "2026-11-30T00:00:00Z",
            }
        )

    page = model.geospatial_positions_page(
        limit=1,
        offset=1,
        filter_col="latitude",
        filter_val="10",
        filter_operator="gt",
        sort_by="latitude",
    )

    assert page.total == 2
    assert page.items[0]["latitude"] == 12.5
    assert page.has_more is False


def test_parquet_preview_jumps_to_row_group_for_large_offset(monkeypatch, tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    lake_root = tmp_path / "lake"
    lake_root.mkdir()
    parquet_path = lake_root / "many-rows.parquet"
    nested_payload = json.dumps(
        {
            "source_id": "urn:source:radar",
            "evidence": [{"locator": "restricted"}],
            "value": "visible observation",
        }
    )
    pq.write_table(
        pa.table(
            {
                "record_id": list(range(1_000)),
                "unused": ["x"] * 1_000,
                "payload_json": [nested_payload] * 1_000,
            }
        ),
        parquet_path,
        row_group_size=100,
    )
    monkeypatch.setattr("foundry.catalog.service.default_lake_root", lambda: lake_root)
    repository = CatalogRepository()
    asset = AssetDescriptor(
        asset_id="dataset:large-parquet",
        name="Large Parquet dataset",
        description="Many rows for offset preview.",
        asset_type="parquet_dataset",
        data_layer="lake",
        source_id="ais",
        storage_backend="parquet_lake",
        data_format="parquet",
        logical_record_count=1_000,
        collected_at="2026-11-30T00:00:00Z",
    )
    storage_object = StorageObjectDescriptor(
        object_id="object:large-parquet",
        asset_id=asset.asset_id,
        storage_backend="parquet_lake",
        data_layer="lake",
        data_format="parquet",
        location_key="catalog://lake/many-rows.parquet",
        size_bytes=parquet_path.stat().st_size,
        row_count=1_000,
        exists_on_disk=True,
        registered_in_manifest=True,
    )
    repository.replace_projection(
        assets=[asset],
        storage_objects=[storage_object],
        snapshots=[],
        lineage_edges=[],
        refreshed_at="2026-11-30T00:00:00Z",
    )

    preview = CatalogService(repository, collectors=[]).preview_dataset(
        asset.asset_id,
        limit=5,
        offset=990,
        columns=["record_id", "payload"],
        scope=ProvenanceScope(source_ids=frozenset({"urn:source:ais"})),
    )

    assert preview["total_available"] == 1_000
    assert preview["has_more"] is True
    assert preview["selected_columns"] == ["record_id", "payload"]
    assert [row["record_id"] for row in preview["records"]] == [990, 991, 992, 993, 994]
    assert preview["records"][0]["payload"] == {
        "source_id": "[redacted]",
        "value": "visible observation",
    }


def test_quality_reports_incomplete_and_detects_bad_file_checksum(monkeypatch, tmp_path):
    from hashlib import sha256

    reference_root = tmp_path / "reference"
    reference_root.mkdir()
    content = reference_root / "part.parquet"
    content.write_bytes(b"wrong bytes")
    monkeypatch.setattr("foundry.catalog.service.reference_path", lambda: reference_root)
    asset = _asset("dataset:test:quality", "Quality test")
    obj = StorageObjectDescriptor(
        object_id="object:quality",
        asset_id=asset.asset_id,
        storage_backend="local_fs",
        data_layer="reference",
        data_format="parquet",
        location_key="catalog://reference/part.parquet",
        size_bytes=content.stat().st_size,
        checksum=sha256(b"correct data").hexdigest(),
        exists_on_disk=True,
        metadata={"checksum_scope": "file_sha256"},
    )
    repository = CatalogRepository()
    repository.replace_projection(
        assets=[asset],
        storage_objects=[obj],
        snapshots=[],
        lineage_edges=[],
        refreshed_at="2026-12-06T00:00:00Z",
    )
    service = CatalogService(repository, collectors=[])
    monkeypatch.setattr(
        service,
        "preview_dataset",
        lambda *_a, **_kw: {
            "records": [{"vessel_name": "Test"}],
            "total_available": 1,
            "preview_status": "available",
            "has_more": False,
        },
    )
    report = service.evaluate_quality(asset.asset_id, scope=ProvenanceScope(all_sources=True))
    assert report["overall_status"] == "failed"
    assert next(c for c in report["checks"] if c["check_id"] == "PHY-003")["status"] == "failed"
    content.write_bytes(b"correct data")
    report = service.evaluate_quality(asset.asset_id, scope=ProvenanceScope(all_sources=True))
    assert report["overall_status"] == "incomplete"
    assert (
        next(c for c in report["checks"] if c["check_id"] == "SEM-001")["status"] == "not_evaluated"
    )


def test_empty_dataset_does_not_pass_quality(monkeypatch):
    from dataclasses import replace

    asset = replace(_asset("dataset:test:empty", "Empty"), availability_status="empty")
    repository = CatalogRepository()
    repository.replace_projection(
        assets=[asset],
        storage_objects=[],
        snapshots=[],
        lineage_edges=[],
        refreshed_at="2026-12-06T00:00:00Z",
    )
    service = CatalogService(repository, collectors=[])
    monkeypatch.setattr(
        service,
        "preview_dataset",
        lambda *_a, **_kw: {
            "records": [],
            "total_available": 0,
            "preview_status": "available",
            "has_more": False,
        },
    )
    report = service.evaluate_quality(asset.asset_id, scope=ProvenanceScope(all_sources=True))
    assert report["overall_status"] == "not_evaluated"


def test_profile_discloses_stratified_nonrepresentative_windows(monkeypatch):
    from dataclasses import replace

    asset = replace(_asset("dataset:test:profile", "Profile"), logical_record_count=300)
    repository = CatalogRepository()
    repository.replace_projection(
        assets=[asset],
        storage_objects=[],
        snapshots=[],
        lineage_edges=[],
        refreshed_at="2026-12-06T00:00:00Z",
    )
    service = CatalogService(repository, collectors=[])

    def preview(_asset_id, *, limit, offset, **_kwargs):
        return {
            "records": [{"value": index} for index in range(offset, min(offset + limit, 300))],
            "total_available": 300,
            "preview_status": "available",
            "has_more": offset + limit < 300,
        }

    monkeypatch.setattr(service, "preview_dataset", preview)
    profile = service.profile_dataset(
        asset.asset_id, sample_limit=30, scope=ProvenanceScope(all_sources=True)
    )
    assert profile["sampling_method"] == "head_middle_tail_windows_nonrepresentative"
    assert tuple(profile["sampling_offsets"]) == (0, 145, 290)
    assert profile["sample_size"] == 30
    assert profile["stat_mode"] == "sampled"


def test_reference_snapshot_logical_hash_detects_tampering(monkeypatch, tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    from foundry.catalog.collectors import ReferenceSnapshotCollector
    from foundry.provenance import stable_source_record_key
    from foundry.reference import ReferenceConcept, ReferenceLabel, write_reference_snapshot

    source = "wikidata"
    concept = ReferenceConcept(
        concept_id="urn:test:concept",
        scheme_id="urn:test:scheme",
        code="80",
        labels=(ReferenceLabel("en", "Example"),),
        broader_ids=(),
        source_record_key=stable_source_record_key(source, "80"),
        source_id=source,
        source_version="v1",
        license_id="CC0-1.0",
        license_url="https://example.org/license",
        retrieved_at="2026-12-06T00:00:00Z",
    )
    info = write_reference_snapshot([concept], root=tmp_path)
    monkeypatch.setattr("foundry.catalog.collectors.reference_path", lambda: tmp_path)
    monkeypatch.setattr("foundry.catalog.service.reference_path", lambda: tmp_path)
    service = CatalogService(CatalogRepository(), collectors=[ReferenceSnapshotCollector()])
    service.refresh()
    asset = service.search_assets(scope=ProvenanceScope(all_sources=True))["items"][0]
    report = service.evaluate_quality(asset["asset_id"], scope=ProvenanceScope(all_sources=True))
    check = next(c for c in report["checks"] if c["check_id"] == "PHY-004")
    assert check["status"] == "passed"
    parquet = tmp_path / info.paths["concepts"]
    table = pq.read_table(parquet)
    table = table.set_column(table.schema.get_field_index("code"), "code", pa.array(["81"]))
    pq.write_table(table, parquet)
    report = service.evaluate_quality(asset["asset_id"], scope=ProvenanceScope(all_sources=True))
    assert report["overall_status"] == "failed"
    assert next(c for c in report["checks"] if c["check_id"] == "PHY-004")["status"] == "failed"


def test_observed_event_log_checkpoints_survive_catalog_refresh():
    from foundry.catalog.models import DatasetSnapshot

    asset = _asset("dataset:event_log:production", "Event log")
    repository = CatalogRepository()
    for index in (1, 2):
        snapshot = DatasetSnapshot(
            snapshot_id=f"snap:log:{index}",
            asset_id=asset.asset_id,
            parent_snapshot_id=None,
            created_at=f"2026-12-0{index}T00:00:00Z",
            event_watermark=str(index),
            availability_status="unknown",
            metadata={"snapshot_kind": "observed_log_checkpoint"},
        )
        repository.replace_projection(
            assets=[asset],
            storage_objects=[],
            snapshots=[snapshot],
            lineage_edges=[],
            refreshed_at=snapshot.created_at,
        )
    assert {item["event_watermark"] for item in repository.get_snapshots(asset.asset_id)} == {
        "1",
        "2",
    }


def test_legacy_quality_reports_are_labeled_for_reevaluation():
    from foundry.catalog.models import QualityReport

    repository = CatalogRepository()
    repository.save_quality_report(
        QualityReport(
            asset_id="dataset:test",
            evaluated_at="2026-12-01T00:00:00Z",
            overall_status="passed",
        )
    )
    legacy = {
        "asset_id": "dataset:test",
        "evaluated_at": "2026-12-01T00:00:00Z",
        "overall_status": "passed",
        "checks": [],
    }
    repository._conn.execute("UPDATE quality_reports SET report_json = ?", (json.dumps(legacy),))
    history = repository.get_quality_history("dataset:test")
    assert history[0]["policy_version"] == "legacy_unverified"


def test_profile_does_not_call_unknown_pagination_complete(monkeypatch):
    from dataclasses import replace

    asset = replace(_asset("dataset:test:unknown", "Unknown"), logical_record_count=1)
    repository = CatalogRepository()
    repository.replace_projection(
        assets=[asset],
        storage_objects=[],
        snapshots=[],
        lineage_edges=[],
        refreshed_at="2026-12-06T00:00:00Z",
    )
    service = CatalogService(repository, collectors=[])
    monkeypatch.setattr(
        service,
        "preview_dataset",
        lambda *_a, **_kw: {
            "records": [{"vessel_name": "one"}],
            "total_available": 1,
            "preview_status": "available",
            "has_more": None,
        },
    )
    profile = service.profile_dataset(asset.asset_id, scope=ProvenanceScope(all_sources=True))
    assert profile["stat_mode"] == "sampled"
    assert profile["sampling_method"] == "prefix_nonrepresentative"
