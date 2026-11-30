"""Look up public aircraft and vessel identity metadata by exact identifiers."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from functools import lru_cache
from typing import Any

ADSBDB_AIRCRAFT_URL = "https://api.adsbdb.com/v0/aircraft/{icao24}"
OPENWATERS_VESSEL_URL = "https://ais.openwaters.io/v1/vessels/{mmsi}"
USER_AGENT = "ontology-research/0.1 (https://github.com/damminhtien/ontology-research)"
_ICAO24 = re.compile(r"[0-9a-fA-F]{6}\Z")
_MMSI = re.compile(r"\d{9}\Z")
_AIRCRAFT_NAMESPACES = frozenset({"icao24", "opensky-icao24", "adsb-lol-icao24", "adsb-fi-icao24"})
_VESSEL_NAMESPACES = frozenset({"ais-mmsi", "mmsi", "openwaters-mmsi", "openwaters-vessel-key"})


class TargetIdentityError(RuntimeError):
    """A public identity source could not provide a valid response."""


def _fetch_json(url: str) -> dict[str, Any] | None:
    """Fetch one bounded public JSON response; return ``None`` for not found."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            body = response.read(1_000_001)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise TargetIdentityError(f"identity source returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise TargetIdentityError("identity source could not be reached") from exc

    if len(body) > 1_000_000:
        raise TargetIdentityError("identity source response exceeded 1 MB")
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TargetIdentityError("identity source returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise TargetIdentityError("identity source response must be a JSON object")
    return payload


def lookup_target_identity(
    namespace: str,
    external_id: str,
    *,
    fetch_json: Callable[[str], dict[str, Any] | None] | None = None,
) -> dict[str, Any] | None:
    """Return source-attributed identity metadata for one supported identifier.

    Aircraft lookups are current registry metadata. Vessel lookups expose the
    last AIS state and registered particulars supplied by Open Waters. Neither
    result rewrites the historical position assertion.
    """
    source_fetcher = fetch_json or _fetch_json
    normalized_namespace = namespace.strip().casefold()
    normalized_id = external_id.strip()
    if normalized_namespace in _AIRCRAFT_NAMESPACES:
        if not _ICAO24.fullmatch(normalized_id):
            return None
        return _lookup_aircraft(normalized_id.casefold(), source_fetcher)
    if normalized_namespace in _VESSEL_NAMESPACES:
        mmsi = normalized_id.split(":", maxsplit=1)[0]
        if not _MMSI.fullmatch(mmsi):
            return None
        return _lookup_vessel(mmsi, source_fetcher)
    return None


@lru_cache(maxsize=4096)
def _cached_lookup(namespace: str, external_id: str) -> dict[str, Any] | None:
    """Cache a public lookup for the lifetime of the console process."""
    return lookup_target_identity(namespace, external_id)


def cached_target_identity(namespace: str, external_id: str) -> dict[str, Any] | None:
    """Cache-backed public lookup used by the console API."""
    return _cached_lookup(namespace, external_id)


def _lookup_aircraft(
    icao24: str, fetch_json: Callable[[str], dict[str, Any] | None]
) -> dict[str, Any] | None:
    payload = fetch_json(ADSBDB_AIRCRAFT_URL.format(icao24=icao24))
    if payload is None:
        return None
    response = payload.get("response")
    aircraft = response.get("aircraft") if isinstance(response, dict) else None
    if not isinstance(aircraft, dict):
        raise TargetIdentityError("ADSBDB response has no aircraft object")

    values = {
        key: _non_empty_string(aircraft.get(source_key))
        for key, source_key in (
            ("registration", "registration"),
            ("country", "registered_owner_country_name"),
            ("country_code", "registered_owner_country_iso_name"),
            ("operator", "registered_owner"),
            ("operator_flag_code", "registered_owner_operator_flag_code"),
            ("manufacturer", "manufacturer"),
            ("aircraft_type", "type"),
            ("icao_type", "icao_type"),
        )
    }
    result = {key: value for key, value in values.items() if value}
    result.update(
        {
            "kind": "aircraft",
            "display_name": result.get("registration") or f"Aircraft {icao24}",
            "identifier": icao24,
            "source": {"id": "adsbdb", "name": "ADSBDB", "url": "https://www.adsbdb.com/"},
            "metadata_scope": "current_registry_lookup",
        }
    )
    return result


def _lookup_vessel(
    mmsi: str, fetch_json: Callable[[str], dict[str, Any] | None]
) -> dict[str, Any] | None:
    payload = fetch_json(OPENWATERS_VESSEL_URL.format(mmsi=mmsi))
    if payload is None:
        return None
    properties = payload.get("properties")
    if not isinstance(properties, dict):
        raise TargetIdentityError("Open Waters response has no properties object")
    particulars = properties.get("particulars")
    particulars = particulars if isinstance(particulars, dict) else {}
    name = _non_empty_string(properties.get("name")) or _non_empty_string(
        particulars.get("shipname") or particulars.get("name")
    )
    country_code = _non_empty_string(properties.get("flag")) or _non_empty_string(
        particulars.get("flag")
    )
    result = {
        key: value
        for key, value in {
            "name": name,
            "country_code": country_code,
            "imo": _non_empty_string(properties.get("imo") or particulars.get("imo")),
            "callsign": _non_empty_string(
                properties.get("callsign") or particulars.get("callsign")
            ),
            "ship_type": _non_empty_string(properties.get("type") or particulars.get("shiptype")),
            "length": _scalar(properties.get("length") or particulars.get("length")),
            "beam": _scalar(properties.get("beam") or particulars.get("beam")),
            "reported_at": _non_empty_string(properties.get("seen")),
            "first_seen": _non_empty_string(payload.get("first_seen")),
        }.items()
        if value is not None
    }
    provenance = properties.get("provenance")
    if isinstance(provenance, dict):
        result["field_provenance"] = _string_mapping(provenance)
    sources = properties.get("sources")
    if isinstance(sources, list):
        result["sources"] = [
            _string_mapping(source) for source in sources if isinstance(source, dict)
        ][:20]
    result.update(
        {
            "kind": "vessel",
            "display_name": name or f"Vessel {mmsi}",
            "identifier": mmsi,
            "source": {
                "id": "openwaters-ais",
                "name": "Open Waters AIS",
                "url": "https://openwaters.io/api/ais/",
            },
            "metadata_scope": "last_known_state",
        }
    )
    return result


def _non_empty_string(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized[:500] if normalized else None


def _scalar(value: object) -> str | int | float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    if isinstance(value, str):
        return _non_empty_string(value)
    return value


def _string_mapping(value: dict[object, object]) -> dict[str, str]:
    return {
        str(key)[:120]: normalized
        for key, raw in value.items()
        if (normalized := _non_empty_string(raw)) is not None
    }
