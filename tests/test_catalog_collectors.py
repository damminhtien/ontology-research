"""Metadata collectors preserve manifest authority and unknown states."""

from __future__ import annotations

import json

from foundry.catalog.collectors import ParquetLakeCollector, ReferenceSnapshotCollector


def test_parquet_collector_reports_empty_manifest_as_empty(monkeypatch, tmp_path):
    monkeypatch.setattr("foundry.catalog.collectors.default_lake_root", lambda: tmp_path)
    (tmp_path / "manifest.json").write_text('{"files": []}', encoding="utf-8")

    result = ParquetLakeCollector().collect("2026-11-30T00:00:00Z")

    asset = result.assets[0]
    assert asset.availability_status == "empty"
    assert asset.logical_record_count == 0
    assert asset.physical_size_bytes == 0
    assert asset.metadata["manifest_row_count"] == 0
    assert asset.metadata["last_verification_status"] == "metadata_size_match"


def test_parquet_collector_keeps_missing_and_corrupt_metrics_unknown(monkeypatch, tmp_path):
    monkeypatch.setattr("foundry.catalog.collectors.default_lake_root", lambda: tmp_path)
    (tmp_path / "manifest.json").write_text("{bad json", encoding="utf-8")
    orphan = tmp_path / "date=2026-11-30" / "unregistered.parquet"
    orphan.parent.mkdir()
    orphan.write_bytes(b"not a parquet file")

    result = ParquetLakeCollector().collect("2026-11-30T00:00:00Z")

    asset = result.assets[0]
    assert asset.availability_status == "unavailable"
    assert asset.logical_record_count is None
    assert asset.physical_size_bytes is None
    assert asset.metadata["manifest_corrupt"] is True
    assert asset.metadata["unregistered_files"] == 1
    assert len(result.storage_objects) == 1
    assert result.storage_objects[0].registered_in_manifest is False


def test_parquet_collector_uses_manifest_rows_and_detects_byte_mismatch(monkeypatch, tmp_path):
    monkeypatch.setattr("foundry.catalog.collectors.default_lake_root", lambda: tmp_path)
    part = tmp_path / "date=2026-11-30" / "events.parquet"
    part.parent.mkdir()
    part.write_bytes(b"actual bytes")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "files": [
                    {
                        "path": "date=2026-11-30/events.parquet",
                        "rows": 17,
                        "bytes": 999,
                        "min_occurred_at": "2026-11-30T00:00:00Z",
                        "max_occurred_at": "2026-11-30T01:00:00Z",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    result = ParquetLakeCollector().collect("2026-11-30T02:00:00Z")

    asset = result.assets[0]
    assert asset.logical_record_count == 17
    assert asset.physical_size_bytes == len(b"actual bytes")
    assert asset.metadata["manifest_size_bytes"] == 999
    assert asset.metadata["size_mismatches"] == 1
    assert asset.metadata["last_verification_status"] == "failed"


def test_parquet_collector_reads_journal_additions_without_fake_snapshots(monkeypatch, tmp_path):
    monkeypatch.setattr("foundry.catalog.collectors.default_lake_root", lambda: tmp_path)
    part = tmp_path / "event_date=2026-11-30" / "events.parquet"
    part.parent.mkdir()
    part.write_bytes(b"registered bytes")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "manifest_format": 2,
                "journal_file": "manifest.jsonl",
                "files": [],
            }
        ),
        encoding="utf-8",
    )
    journal_entry = {
        "path": "event_date=2026-11-30/events.parquet",
        "rows": 17,
        "bytes": len(b"registered bytes"),
        "min_occurred_at": "2026-11-30T00:00:00Z",
        "max_occurred_at": "2026-11-30T01:00:00Z",
        "written_at": "2026-11-30T02:00:00Z",
    }
    (tmp_path / "manifest.jsonl").write_text(
        json.dumps({"op": "add", "file": journal_entry}) + "\n",
        encoding="utf-8",
    )

    result = ParquetLakeCollector().collect("2026-11-30T03:00:00Z")

    assert result.assets[0].logical_record_count == 17
    assert result.storage_objects[0].registered_in_manifest is True
    assert result.snapshots == []


def test_reference_collector_uses_real_source_and_latest_snapshot_state(monkeypatch, tmp_path):
    monkeypatch.setattr("foundry.catalog.collectors.reference_path", lambda: tmp_path)
    latest_file = tmp_path / "snapshots" / "current.parquet"
    latest_file.parent.mkdir()
    latest_file.write_bytes(b"current")
    manifest = tmp_path / "snapshots" / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "source_id": "urn:source:wikidata",
                "schema_version": "reference-v2",
                "snapshots": [
                    {"id": "old", "path": "snapshots/missing.parquet", "rows": 3},
                    {
                        "id": "current",
                        "path": "snapshots/current.parquet",
                        "rows": 5,
                        "created_at": "2026-11-30T00:00:00Z",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    result = ReferenceSnapshotCollector().collect("2026-11-30T02:00:00Z")

    asset = result.assets[0]
    assert asset.source_id == "urn:source:wikidata"
    assert asset.logical_record_count == 5
    assert asset.availability_status == "available"
    assert [snapshot.availability_status for snapshot in result.snapshots] == [
        "unavailable",
        "available",
    ]
    assert result.storage_objects[0].exists_on_disk is False
    assert result.storage_objects[1].exists_on_disk is True


def test_reference_collector_does_not_invent_source_for_unowned_manifest(monkeypatch, tmp_path):
    monkeypatch.setattr("foundry.catalog.collectors.reference_path", lambda: tmp_path)
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"snapshots": [{"id": "v1", "rows": 10}]}', encoding="utf-8")

    result = ReferenceSnapshotCollector().collect("2026-11-30T00:00:00Z")

    assert result.assets == []
    assert result.snapshots == []


def test_event_log_collector_counts_rotated_segments_and_records_checkpoints(monkeypatch, tmp_path):
    from foundry.catalog.collectors import EventLogCollector
    from foundry.events import EventLog, make_event

    path = tmp_path / "production.jsonl"
    log = EventLog(path, max_segment_bytes=1)
    log.extend([make_event("EntityCreated", {"n": i}) for i in range(3)])
    monkeypatch.setattr("foundry.catalog.collectors.production_event_log_path", lambda: path)
    monkeypatch.setattr(
        "foundry.catalog.collectors.demo_event_log_path", lambda: tmp_path / "absent.jsonl"
    )
    result = EventLogCollector().collect("2026-12-06T00:00:00Z")
    asset = result.assets[0]
    assert asset.physical_size_bytes == sum(size for _, size, _ in log.fingerprint())
    assert asset.logical_record_count == 3
    assert asset.freshness_status == "unknown"
    assert result.snapshots[0].event_watermark == "3"
    assert result.snapshots[0].metadata["snapshot_kind"] == "observed_log_checkpoint"


def test_readmodel_collector_marks_projection_behind_log_as_stale(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from foundry.catalog.collectors import ReadModelCollector
    from foundry.events import EventLog, make_event

    log_path = tmp_path / "production.jsonl"
    EventLog(log_path).extend([make_event("EntityCreated", {"n": i}) for i in range(5)])
    model = SimpleNamespace(checkpoint_sequence=3, stats=lambda: {"entities": 0, "assertions": 0})
    monkeypatch.setattr("foundry.console.api.monitor.event_log_path", lambda: log_path)
    monkeypatch.setattr("foundry.console.api.projection._read_model", lambda: model)
    result = ReadModelCollector().collect("2026-12-06T00:00:00Z")
    assert result.assets[0].freshness_status == "stale"


def test_truncated_reference_inventory_propagates_unknown_storage(monkeypatch, tmp_path):
    from foundry.catalog.repository import CatalogRepository
    from foundry.catalog.service import CatalogService
    from foundry.console.api.provenance_access import ProvenanceScope

    monkeypatch.setattr("foundry.catalog.collectors.reference_path", lambda: tmp_path)
    monkeypatch.setattr(
        ReferenceSnapshotCollector, "_manifest_paths", classmethod(lambda _cls, _root: ([], True))
    )
    service = CatalogService(CatalogRepository(), collectors=[ReferenceSnapshotCollector()])
    service.refresh()
    storage = service.storage_breakdown(scope=ProvenanceScope(all_sources=True))
    assert storage["total_registered_bytes"] is None
    assert storage["unknown_registered_objects"] == 1


def test_truncated_raw_archive_inventory_has_explicit_gap(monkeypatch, tmp_path):
    from foundry.catalog.collectors import RawArchiveCollector

    root = tmp_path / "osint-vietnam-scs"
    (root / "run1" / "raw").mkdir(parents=True)
    (root / "run2" / "raw").mkdir(parents=True)
    monkeypatch.setattr("foundry.catalog.collectors.crawl_path", lambda: tmp_path)
    monkeypatch.setattr(RawArchiveCollector, "MAX_RUNS", 1)
    result = RawArchiveCollector().collect("2026-12-06T00:00:00Z")
    assert any(asset.asset_type == "inventory_gap" for asset in result.assets)
    assert result.storage_objects[0].size_bytes is None


def test_osm_artifacts_count_nested_files_and_flag_symlink_gaps(monkeypatch, tmp_path):
    import os

    from foundry.catalog.collectors import OSMArtifactCollector

    root = tmp_path / "data" / "osm" / "geofabrik" / "snapshot"
    (root / "source").mkdir(parents=True)
    pbf = root / "source" / "extract.pbf"
    pbf.write_bytes(b"12345")
    (root / "flat-nodes.bin").write_bytes(b"1234567")
    (root / "source" / "point #1?.pbf").write_bytes(b"9")
    os.link(pbf, root / "source" / "extract-hardlink.pbf")
    monkeypatch.delenv("FOUNDRY_OXIGRAPH_SNAPSHOT_ROOT", raising=False)
    monkeypatch.setattr("foundry.catalog.collectors.data_root", lambda: tmp_path)
    collector = OSMArtifactCollector()
    result = collector.collect("2026-12-06T00:00:00Z")
    assert result.assets[0].physical_size_bytes == 13
    assert result.assets[0].metadata["file_count"] == 3
    assert all(obj.location_key.startswith("catalog://osm/") for obj in result.storage_objects)
    assert any(
        "%23" in obj.location_key and "%3F" in obj.location_key for obj in result.storage_objects
    )
    (root / "external-link").symlink_to(tmp_path / "elsewhere")
    result = collector.collect("2026-12-06T00:00:00Z")
    assert result.assets[0].physical_size_bytes is None
    assert any(obj.size_bytes is None for obj in result.storage_objects)
