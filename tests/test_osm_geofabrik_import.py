"""Unit tests for Geofabrik extract metadata parsing."""

from __future__ import annotations

from io import BytesIO
from urllib.error import HTTPError

import import_osm_geofabrik as osm_import
import pytest
from import_osm_geofabrik import (
    _snapshot_key,
    _source_count_totals,
    _source_counts,
    _validate_replication_headers,
    _write_report,
)


def test_source_counts_read_osmium_fileinfo_json() -> None:
    info = {
        "data": {
            "count": {"nodes": 12, "ways": 3, "relations": 2},
        }
    }

    assert _source_counts(info) == {"nodes": 12, "ways": 3, "relations": 2}


def test_source_counts_accept_zero_and_partial_counts() -> None:
    info = {"data": {"count": {"nodes": 0, "ways": 3}}}

    assert _source_counts(info) == {"nodes": 0, "ways": 3}


def test_source_count_totals_measure_overlap_before_osmium_merge() -> None:
    extracts = [
        {"counts": {"nodes": 10, "ways": 2, "relations": 1}},
        {"counts": {"nodes": 4, "ways": 3, "relations": 2}},
    ]

    assert _source_count_totals(extracts) == {"nodes": 14, "ways": 5, "relations": 3}


def test_snapshot_key_reads_replication_options_from_osmium_header() -> None:
    info = {
        "header": {
            "option": {
                "osmosis_replication_timestamp": "2026-11-20T00:00:00Z",
                "osmosis_replication_sequence_number": "123456",
            }
        }
    }

    assert _snapshot_key(info) == ("2026-11-20T00:00:00Z", 123456)


def test_replication_headers_allow_different_sequences_for_distinct_feeds() -> None:
    extracts = [
        {
            "slug": "china",
            "replication": {
                "base_url": "https://download.geofabrik.de/asia/china/updates",
                "timestamp": "2026-11-20T21:21:21Z",
                "sequence_number": 4976,
            },
        },
        {
            "slug": "taiwan",
            "replication": {
                "base_url": "https://download.geofabrik.de/asia/taiwan/updates",
                "timestamp": "2026-11-20T21:21:21Z",
                "sequence_number": 4976,
            },
        },
        {
            "slug": "sea",
            "replication": {
                "base_url": "https://download.geofabrik.de/asia/sea/updates",
                "timestamp": "2026-11-20T21:21:21Z",
                "sequence_number": 391,
            },
        },
    ]

    _validate_replication_headers(extracts)


def test_replication_headers_reject_different_timestamps() -> None:
    extracts = [
        {
            "slug": "china",
            "replication": {
                "base_url": "https://download.geofabrik.de/asia/china/updates",
                "timestamp": "2026-11-20T21:21:21Z",
                "sequence_number": 4976,
            },
        },
        {
            "slug": "sea",
            "replication": {
                "base_url": "https://download.geofabrik.de/asia/sea/updates",
                "timestamp": "2026-11-20T22:21:21Z",
                "sequence_number": 391,
            },
        },
    ]

    with pytest.raises(RuntimeError, match="replication timestamps differ"):
        _validate_replication_headers(extracts)


def test_replication_headers_reject_sequence_mismatch_within_one_feed() -> None:
    feed = "https://download.geofabrik.de/asia/china/updates"
    extracts = [
        {
            "slug": "china-north",
            "replication": {
                "base_url": feed,
                "timestamp": "2026-11-20T21:21:21Z",
                "sequence_number": 4976,
            },
        },
        {
            "slug": "china-south",
            "replication": {
                "base_url": feed,
                "timestamp": "2026-11-20T21:21:21Z",
                "sequence_number": 4977,
            },
        },
    ]

    with pytest.raises(RuntimeError, match="different sequence numbers"):
        _validate_replication_headers(extracts)


def test_read_url_retries_transient_service_unavailable(monkeypatch) -> None:
    class Response:
        def __init__(self) -> None:
            self.headers = {}
            self.status = 200

        def geturl(self) -> str:
            return "https://example.test/resource"

    attempts = 0

    def open_url(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise HTTPError("https://example.test/resource", 503, "unavailable", {}, BytesIO())
        return Response()

    monkeypatch.setattr(osm_import.urllib.request, "urlopen", open_url)
    monkeypatch.setattr(osm_import.time, "sleep", lambda _seconds: None)
    retries_before = osm_import._NETWORK_RETRIES

    url, response = osm_import._read_url("https://example.test/resource")

    assert url == "https://example.test/resource"
    assert response.status == 200
    assert attempts == 2
    assert retries_before + 1 == osm_import._NETWORK_RETRIES


def test_report_records_recovery_time_and_oxigraph_capacity(tmp_path) -> None:
    manifest = {
        "dataset_id": "geofabrik-scs-test",
        "region": "South China Sea",
        "snapshot_date": "261120",
        "created_at": "2026-11-21T05:00:00+00:00",
        "network_retry_count": 0,
        "extracts": [
            {
                "label": "South-East Asia",
                "actual_bytes": 100,
                "last_modified": "2026-11-21",
                "replication": {
                    "base_url": "https://example.test/updates",
                    "sequence_number": 7,
                    "timestamp": "2026-11-20T21:21:21Z",
                },
                "sha256": "abc123",
                "url": "https://example.test/sea.osm.pbf",
            }
        ],
        "merged_pbf": {"bytes": 100, "sha256": "def456", "path": "/data/merged.pbf"},
        "osmium_version": "osmium 1.19.1",
        "database_import": {
            "status": "complete",
            "database_name": "ontology_research",
            "schema": "osm",
            "tablespace_paths": {"foundry_osm_data": "/data/postgres"},
            "object_counts": {"nodes": 1, "ways": 0, "relations": 0},
            "tagged_object_counts": {"nodes": 1, "ways": 0, "relations": 0},
            "geometry_counts": {"N": 1, "W": 0, "R": 0},
            "invalid_geometry_counts": {"N": 0, "W": 0, "R": 0},
            "imported_schema_bytes": 1000,
            "database_bytes": 1100,
            "import_seconds": 30.0,
            "recovered_after_client_disconnect": True,
            "recovery_seconds": 10.0,
            "index_build_seconds": 8.0,
            "verified_at": "2026-11-21T06:00:00+00:00",
            "postgis_version": "PostGIS test",
            "osm2pgsql_version": "osm2pgsql test",
            "extent": "BOX(0 0,1 1)",
        },
        "recovery_note": "Recovered after the import client disconnected.",
        "oxigraph_assessment": {
            "pyoxigraph_version": "0.5.13",
            "sample_features": 10_700,
            "sample_quads": 112_700,
            "sample_store_bytes": 20_546_049,
            "estimated_full_rdf_bytes": 70_429_950_355,
            "estimated_full_store_bytes": 1_718_805_114_495,
            "estimated_full_quads": 9_428_057_745,
            "available_bytes_at_assessment": 854_612_430_848,
            "estimated_store_shortfall_bytes": 864_192_683_647,
            "decision": "deferred because the estimate exceeds available storage",
            "method": (
                "Stratified feature sample; estimate is indicative, not a full load measurement"
            ),
        },
    }

    report_path = _write_report(manifest, tmp_path / "manifest.json")
    report = report_path.read_text(encoding="utf-8")

    assert "osm2pgsql output log: `not recorded`." in report
    assert "Recovery and validation processing: 10.0 seconds; index creation: 8.0 seconds" in report
    assert "Combined import and recovery processing: 40.0 seconds" in report
    assert (
        "Elapsed from dataset preparation start to database verification: 3,600.0 seconds" in report
    )
    assert "Estimated compressed RDF output: 70,429,950,355 bytes (65.6 GiB)" in report
    assert "Estimated full store size: 1,718,805,114,495 bytes (1600.8 GiB)" in report
    assert "Estimated shortfall: 864,192,683,647 bytes" in report
    assert "Stratified feature sample; estimate is indicative" in report
    assert "Oxigraph load deferred by capacity assessment" in report
    assert "make osm-oxigraph-load OSM_MANIFEST" not in report
