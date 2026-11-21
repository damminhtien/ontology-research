"""Unit tests for Geofabrik extract metadata parsing."""

from __future__ import annotations

from io import BytesIO
from urllib.error import HTTPError

import import_osm_geofabrik as osm_import
from import_osm_geofabrik import _snapshot_key, _source_counts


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
