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
