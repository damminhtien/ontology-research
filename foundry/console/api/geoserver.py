"""Authenticated, bounded WMS access to the local GeoServer instance."""

from __future__ import annotations

import math
import os
from typing import Annotated
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request as URLRequest
from urllib.request import urlopen

from fastapi import APIRouter, Cookie, Header, HTTPException, Request
from fastapi.responses import Response

from foundry.console.api.admin import _check_read_token
from foundry.console.local_auth import CONSOLE_SESSION_COOKIE

router = APIRouter(prefix="/geoserver", tags=["GeoServer"])

LAYER_NAME = "foundry_osm:ontology_features"
OVERVIEW_LAYER_NAME = "foundry_osm:ontology_overview"
COMBINED_LAYER_NAMES = f"{OVERVIEW_LAYER_NAME},{LAYER_NAME}"
STYLE_BY_LAYER = {
    LAYER_NAME: "ontology_osm",
    OVERVIEW_LAYER_NAME: "ontology_overview",
}
COMBINED_STYLE_NAMES = f"{STYLE_BY_LAYER[OVERVIEW_LAYER_NAME]},{STYLE_BY_LAYER[LAYER_NAME]}"
DEFAULT_GEOSERVER_URL = "http://127.0.0.1:8760/geoserver"
MAX_TILE_SIZE = 512
MAX_FEATURE_INFO_COUNT = 5
MAX_FEATURE_INFO_SIZE = 2048
MAX_FEATURE_INFO_PIXELS = 2_000_000
MAX_RESPONSE_BYTES = 5_000_000
MAX_WEB_MERCATOR = 20_037_510
MAX_BBOX_SPAN = 800_000
READ_TIMEOUT_SECONDS = 35

_COMMON_PARAMS = {"service", "request", "version"}
_MAP_PARAMS = {
    "layers",
    "styles",
    "format",
    "transparent",
    "srs",
    "bbox",
    "width",
    "height",
}
_INFO_PARAMS = _MAP_PARAMS | {
    "query_layers",
    "info_format",
    "feature_count",
    "buffer",
    "x",
    "y",
}
_LEGEND_PARAMS = {"layer", "style", "format"}


def _local_upstream_url() -> str:
    """Return the configured loopback GeoServer URL without allowing proxying elsewhere."""
    base_url = os.environ.get("FOUNDRY_GEOSERVER_URL", DEFAULT_GEOSERVER_URL).rstrip("/")
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
        "127.0.0.1",
        "localhost",
        "::1",
    }:
        raise HTTPException(status_code=503, detail="GeoServer must use a loopback URL")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise HTTPException(status_code=503, detail="Invalid GeoServer URL configuration")
    return base_url


def _parameters(request: Request) -> dict[str, str]:
    """Normalize and reject duplicate OGC query parameters."""
    params: dict[str, str] = {}
    for name, value in request.query_params.multi_items():
        key = name.lower()
        if key in params:
            raise HTTPException(status_code=400, detail="Duplicate WMS parameter")
        params[key] = value
    return params


def _bounded_integer(value: str | None, name: str, maximum: int) -> int:
    try:
        parsed = int(value or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {name}") from exc
    if parsed < 1 or parsed > maximum:
        raise HTTPException(status_code=400, detail=f"{name} is outside the allowed range")
    return parsed


def _validate_bbox(params: dict[str, str]) -> None:
    values = params.get("bbox", "").split(",")
    if len(values) != 4 or params.get("srs", "").upper() != "EPSG:3857":
        raise HTTPException(status_code=400, detail="A Web Mercator BBOX is required")
    try:
        min_x, min_y, max_x, max_y = (float(value) for value in values)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid BBOX") from exc
    if not all(math.isfinite(value) for value in (min_x, min_y, max_x, max_y)):
        raise HTTPException(status_code=400, detail="Invalid BBOX")
    if (
        min_x >= max_x
        or min_y >= max_y
        or min_x < -MAX_WEB_MERCATOR
        or max_x > MAX_WEB_MERCATOR
        or min_y < -MAX_WEB_MERCATOR
        or max_y > MAX_WEB_MERCATOR
        or max_x - min_x > MAX_BBOX_SPAN
        or max_y - min_y > MAX_BBOX_SPAN
    ):
        raise HTTPException(
            status_code=400,
            detail="BBOX is outside the allowed Web Mercator tile bounds",
        )


def _validate_layer_value(value: str | None, name: str) -> None:
    if value not in STYLE_BY_LAYER:
        raise HTTPException(status_code=400, detail=f"Unsupported OSM layer for {name}")


def _validate_map_layers_and_styles(layers: str | None, styles: str | None) -> None:
    if layers == COMBINED_LAYER_NAMES:
        expected_style = COMBINED_STYLE_NAMES
    elif layers in STYLE_BY_LAYER:
        expected_style = STYLE_BY_LAYER[layers]
    else:
        raise HTTPException(status_code=400, detail="Unsupported OSM layer selection")
    if styles not in {None, "", expected_style}:
        raise HTTPException(status_code=400, detail="Style does not match the OSM layer")


def _bounded_pixel(value: str | None, name: str, image_size: int) -> int:
    try:
        parsed = int(value or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {name}") from exc
    if parsed < 0 or parsed >= image_size:
        raise HTTPException(status_code=400, detail=f"{name} is outside the image")
    return parsed


def _validated_parameters(params: dict[str, str]) -> list[tuple[str, str]]:
    service = params.get("service", "").upper()
    operation = params.get("request", "").lower()
    if service != "WMS":
        raise HTTPException(status_code=400, detail="Only WMS requests are supported")

    if operation == "getcapabilities":
        allowed = _COMMON_PARAMS
    elif operation == "getmap":
        allowed = _COMMON_PARAMS | _MAP_PARAMS
        _validate_map_layers_and_styles(params.get("layers"), params.get("styles"))
        if params.get("format", "").lower() != "image/png":
            raise HTTPException(status_code=400, detail="WMS tiles must use image/png")
        _bounded_integer(params.get("width"), "width", MAX_TILE_SIZE)
        _bounded_integer(params.get("height"), "height", MAX_TILE_SIZE)
        _validate_bbox(params)
    elif operation == "getfeatureinfo":
        allowed = _COMMON_PARAMS | _INFO_PARAMS
        _validate_layer_value(params.get("layers"), "layers")
        _validate_layer_value(params.get("query_layers"), "query_layers")
        _validate_map_layers_and_styles(params.get("layers"), params.get("styles"))
        if params.get("query_layers") != params.get("layers"):
            raise HTTPException(status_code=400, detail="Query layer must match the map layer")
        if params.get("format", "").lower() != "image/png":
            raise HTTPException(status_code=400, detail="Feature info must reference image/png")
        if params.get("info_format", "").lower() != "application/json":
            raise HTTPException(status_code=400, detail="Feature info must use application/json")
        width = _bounded_integer(params.get("width"), "width", MAX_FEATURE_INFO_SIZE)
        height = _bounded_integer(params.get("height"), "height", MAX_FEATURE_INFO_SIZE)
        if width * height > MAX_FEATURE_INFO_PIXELS:
            raise HTTPException(status_code=400, detail="Feature info image is too large")
        _validate_bbox(params)
        _bounded_integer(params.get("feature_count", "1"), "feature_count", MAX_FEATURE_INFO_COUNT)
        _bounded_integer(params.get("buffer", "4"), "buffer", 8)
        _bounded_pixel(params.get("x"), "x", width)
        _bounded_pixel(params.get("y"), "y", height)
    elif operation == "getlegendgraphic":
        allowed = _COMMON_PARAMS | _LEGEND_PARAMS
        _validate_layer_value(params.get("layer"), "layer")
        _validate_map_layers_and_styles(params.get("layer"), params.get("style"))
        if params.get("format", "image/png").lower() != "image/png":
            raise HTTPException(status_code=400, detail="Legend must use image/png")
    else:
        raise HTTPException(status_code=400, detail="Unsupported WMS operation")

    unknown = set(params) - allowed
    if unknown:
        raise HTTPException(status_code=400, detail="Unsupported WMS parameter")
    version = params.get("version")
    if version is not None and version != "1.1.1":
        raise HTTPException(status_code=400, detail="Only WMS 1.1.1 is supported")
    return [(name.upper(), value) for name, value in params.items()]


def _upstream_response(params: list[tuple[str, str]]) -> tuple[int, str, bytes]:
    query = urlencode(params)
    url = f"{_local_upstream_url()}/wms?{query}"
    request = URLRequest(url, headers={"Accept": "image/png,application/json,application/xml"})
    try:
        with urlopen(request, timeout=READ_TIMEOUT_SECONDS) as upstream:
            body = upstream.read(MAX_RESPONSE_BYTES + 1)
            status = upstream.status
            content_type = upstream.headers.get("Content-Type", "application/octet-stream")
    except HTTPError as exc:
        body = exc.read(MAX_RESPONSE_BYTES + 1)
        status = exc.code
        content_type = exc.headers.get("Content-Type", "application/octet-stream")
    except (TimeoutError, URLError, OSError) as exc:
        raise HTTPException(status_code=503, detail="GeoServer is unavailable") from exc
    if len(body) > MAX_RESPONSE_BYTES:
        raise HTTPException(status_code=502, detail="GeoServer response exceeded the size limit")
    return status, content_type, body


def _authorize(
    request: Request,
    authorization: str | None,
    session_token: str | None,
) -> None:
    _check_read_token(authorization, session_token, request)


@router.get("/status")
def geoserver_status(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> dict[str, str | bool]:
    """Report whether the local OSM ontology layer is published."""
    _authorize(request, authorization, session_token)
    status, _content_type, body = _upstream_response(
        [("SERVICE", "WMS"), ("REQUEST", "GetCapabilities"), ("VERSION", "1.1.1")]
    )
    available = status == 200 and all(
        layer.encode("ascii") in body for layer in (LAYER_NAME, OVERVIEW_LAYER_NAME)
    )
    return {
        "available": available,
        "service": "GeoServer WMS",
        "layer": LAYER_NAME,
        "overview_layer": OVERVIEW_LAYER_NAME,
        "overview_zoom": "6-11",
        "detail_zoom": "12",
        "url": "/api/geoserver/wms",
    }


@router.get("/wms")
def geoserver_wms(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    session_token: Annotated[str | None, Cookie(alias=CONSOLE_SESSION_COOKIE)] = None,
) -> Response:
    """Proxy a bounded, read-only WMS request to the loopback GeoServer."""
    _authorize(request, authorization, session_token)
    params = _validated_parameters(_parameters(request))
    status, content_type, body = _upstream_response(params)
    cache_control = "private, max-age=60" if status == 200 else "no-store"
    return Response(
        content=body,
        status_code=status,
        headers={"Content-Type": content_type, "Cache-Control": cache_control},
    )
