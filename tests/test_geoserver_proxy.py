"""Authenticated and bounded GeoServer proxy contract tests."""

from __future__ import annotations

from fastapi.testclient import TestClient

from foundry.console.api import geoserver
from foundry.console.app import create_app

TOKEN = "test-geoserver-token"
LAYER = "foundry_osm:ontology_features"
OVERVIEW_LAYER = "foundry_osm:ontology_overview"
COMBINED_LAYERS = f"{OVERVIEW_LAYER},{LAYER}"
COMBINED_STYLES = "ontology_overview,ontology_osm"


class FakeResponse:
    """Small context manager that behaves like a urllib response."""

    status = 200

    def __init__(self, body: bytes, content_type: str = "image/png") -> None:
        """Store a response body and its content type."""
        self.body = body
        self.headers = {"Content-Type": content_type}

    def __enter__(self) -> FakeResponse:
        """Return this response in a with statement."""
        return self

    def __exit__(self, *_args) -> None:
        """Close the fake response without suppressing errors."""
        return None

    def read(self, _limit: int = -1) -> bytes:
        """Return the configured body."""
        return self.body


def client(monkeypatch) -> TestClient:
    monkeypatch.setenv("FOUNDRY_CONSOLE_TOKEN", TOKEN)
    return TestClient(create_app())


def tile_params(**overrides: str) -> dict[str, str]:
    """Return one permitted Web Mercator tile request."""
    params = {
        "service": "WMS",
        "request": "GetMap",
        "version": "1.1.1",
        "layers": LAYER,
        "styles": "ontology_osm",
        "format": "image/png",
        "transparent": "true",
        "srs": "EPSG:3857",
        "bbox": "12000000,1500000,12080000,1580000",
        "width": "256",
        "height": "256",
    }
    params.update(overrides)
    return params


def test_proxy_requires_authentication(monkeypatch) -> None:
    app_client = client(monkeypatch)
    response = app_client.get("/api/geoserver/wms", params=tile_params())
    assert response.status_code == 401


def test_proxy_forwards_permitted_tile_with_bearer_token(monkeypatch) -> None:
    app_client = client(monkeypatch)
    received = []

    def fake_urlopen(request, timeout):
        received.append((request.full_url, timeout))
        return FakeResponse(b"png-bytes")

    monkeypatch.setattr(geoserver, "urlopen", fake_urlopen)
    response = app_client.get(
        "/api/geoserver/wms", params=tile_params(), headers={"Authorization": f"Bearer {TOKEN}"}
    )

    assert response.status_code == 200
    assert response.content == b"png-bytes"
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "private, max-age=60"
    assert len(received) == 1
    assert "LAYERS=foundry_osm%3Aontology_features" in received[0][0]


def test_proxy_forwards_overview_and_detail_layers_as_one_map(monkeypatch) -> None:
    app_client = client(monkeypatch)
    received = []

    def fake_urlopen(request, timeout):
        received.append(request.full_url)
        return FakeResponse(b"png-bytes")

    monkeypatch.setattr(geoserver, "urlopen", fake_urlopen)
    response = app_client.get(
        "/api/geoserver/wms",
        params=tile_params(layers=COMBINED_LAYERS, styles=COMBINED_STYLES),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )

    assert response.status_code == 200
    assert "LAYERS=foundry_osm%3Aontology_overview%2Cfoundry_osm%3Aontology_features" in received[0]
    assert "STYLES=ontology_overview%2Contology_osm" in received[0]


def test_proxy_allows_a_bounded_zoom_six_tile(monkeypatch) -> None:
    app_client = client(monkeypatch)
    monkeypatch.setattr(geoserver, "urlopen", lambda _request, timeout: FakeResponse(b"png"))
    response = app_client.get(
        "/api/geoserver/wms",
        params=tile_params(bbox="11897270.5785,1252344.2714,12523442.7142,1878516.4071"),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200


def test_proxy_rejects_large_bbox_before_upstream(monkeypatch) -> None:
    app_client = client(monkeypatch)
    called = False

    def fake_urlopen(_request, timeout):
        nonlocal called
        called = True
        return FakeResponse(b"png-bytes")

    monkeypatch.setattr(geoserver, "urlopen", fake_urlopen)
    response = app_client.get(
        "/api/geoserver/wms",
        params=tile_params(bbox="-20000000,-20000000,20000000,20000000"),
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 400
    assert called is False


def test_feature_info_accepts_zero_pixel_and_limits_image_size(monkeypatch) -> None:
    app_client = client(monkeypatch)
    calls = 0

    def fake_urlopen(_request, timeout):
        nonlocal calls
        calls += 1
        return FakeResponse(b'{"type":"FeatureCollection","features":[]}', "application/json")

    monkeypatch.setattr(geoserver, "urlopen", fake_urlopen)
    params = tile_params(
        request="GetFeatureInfo",
        query_layers=LAYER,
        info_format="application/json",
        width="256",
        height="256",
        x="0",
        y="0",
    )
    response = app_client.get(
        "/api/geoserver/wms", params=params, headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert response.status_code == 200
    assert response.json()["features"] == []

    oversized = app_client.get(
        "/api/geoserver/wms",
        params={**params, "width": "2048", "height": "2048"},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert oversized.status_code == 400
    assert calls == 1


def test_status_reports_published_layer(monkeypatch) -> None:
    app_client = client(monkeypatch)
    monkeypatch.setattr(
        geoserver,
        "urlopen",
        lambda _request, timeout: FakeResponse(
            f"<Layer>{LAYER}</Layer><Layer>{OVERVIEW_LAYER}</Layer>".encode("ascii"),
            "application/xml",
        ),
    )
    response = app_client.get("/api/geoserver/status", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    assert response.json()["available"] is True
    assert response.json()["layer"] == LAYER
    assert response.json()["overview_layer"] == OVERVIEW_LAYER
    assert response.json()["overview_zoom"] == "6-11"
    assert response.json()["detail_zoom"] == "12"
