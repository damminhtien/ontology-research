"""Map archived Open Waters AIS snapshots to source-backed vessel positions."""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime, timedelta
from typing import Any

from foundry.osint_sources import (
    VIETNAM_SCS,
    PositionRecord,
    VehicleClassificationSignal,
)
from foundry.reference_sources.ais_types import AIS_SCHEME_ID
from foundry.source_adapters import source_record_hash

OPENWATERS_VESSEL_SOURCE = "openwaters-vessels-vn-scs"


def map_openwaters_vessel_record(record: dict[str, Any]) -> PositionRecord | None:
    """Map one crawled Open Waters vessel record, preserving its reported identity.

    MMSI is not treated as globally unique. The source-local identity key uses
    MMSI plus IMO when present, otherwise a hash of the AIS-reported name. This
    keeps uncertain or reused MMSIs from silently combining distinct vessels.
    """
    if record.get("source_id") != OPENWATERS_VESSEL_SOURCE:
        return None
    raw_record = record.get("raw_record")
    if not isinstance(raw_record, dict):
        return None
    properties = raw_record.get("properties")
    geometry = raw_record.get("geometry")
    if not isinstance(properties, dict) or not isinstance(geometry, dict):
        return None
    if properties.get("kind") != "vessel":
        return None

    mmsi = _nine_digit_identifier(properties.get("mmsi"))
    coordinates = geometry.get("coordinates")
    if mmsi is None or not isinstance(coordinates, list) or len(coordinates) < 2:
        return None
    longitude = _finite_number(coordinates[0])
    latitude = _finite_number(coordinates[1])
    if longitude is None or latitude is None or not VIETNAM_SCS.contains(latitude, longitude):
        return None

    observed_at = _parse_instant(properties.get("seen"))
    if observed_at is None:
        return None

    reported_name = _text(properties.get("name"))
    country_code = _text(properties.get("flag"))
    imo = _seven_digit_identifier(properties.get("imo"))
    callsign = _text(properties.get("callsign"))
    ship_type = _text(properties.get("type"))
    ais_type_code = _ais_ship_type_code(properties.get("type"))
    identity_seed = f"imo:{imo}" if imo else f"name:{(reported_name or '').casefold()}"
    identity_suffix = hashlib.sha256(identity_seed.encode("utf-8")).hexdigest()[:12]
    identity_key = f"{mmsi}:{identity_suffix}"
    source_id = record.get("source_id")
    record_id = record.get("record_id")
    source_uri = record.get("source_uri")
    locator = record.get("locator")
    if not all(isinstance(value, str) and value.strip() for value in (source_id, record_id)):
        return None

    measurements: list[dict[str, object]] = [{"name": "mmsi", "value": mmsi}]
    for name, value in (
        ("reported_name", reported_name),
        ("country_code", country_code),
        ("imo", imo),
        ("callsign", callsign),
        ("ship_type", ship_type),
    ):
        if value:
            measurements.append({"name": name, "value": value})
    for name, key in (("speed_over_ground", "sog"), ("course_over_ground", "cog")):
        value = _finite_number(properties.get(key))
        if value is not None:
            unit = "knot" if name == "speed_over_ground" else "degree"
            measurements.append({"name": name, "value": value, "unit": unit})

    return PositionRecord(
        source_id=source_id,
        source_record_id=identity_key,
        position_record_id=str(record_id),
        source_uri=source_uri.strip()
        if isinstance(source_uri, str)
        else "https://ais.openwaters.io/v1/vessels",
        locator=locator.strip()
        if isinstance(locator, str)
        else f"https://ais.openwaters.io/v1/vessels/{mmsi}",
        entity_name=f"Vessel {mmsi} {identity_suffix}",
        external_namespace="openwaters-vessel-key",
        external_id=identity_key,
        observed_at=observed_at.isoformat(),
        valid_until=(observed_at + timedelta(seconds=1)).isoformat(),
        latitude=latitude,
        longitude=longitude,
        identity_content_hash=source_record_hash(
            {
                "mmsi": mmsi,
                "imo": imo,
                "reported_name": reported_name,
                "country_code": country_code,
            }
        ),
        measurements=tuple(measurements),
        reported_classifications=(
            (VehicleClassificationSignal("ship_type", AIS_SCHEME_ID, ais_type_code),)
            if ais_type_code is not None
            else ()
        ),
    )


def _nine_digit_identifier(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    text = str(value).strip() if isinstance(value, (str, int)) else ""
    return text if len(text) == 9 and text.isdigit() else None


def _seven_digit_identifier(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    text = str(value).strip() if isinstance(value, (str, int)) else ""
    return text if len(text) == 7 and text.isdigit() else None


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _text(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip()
    return text[:200] if text else None


def _ais_ship_type_code(value: object) -> str | None:
    """Canonicalize a numeric ITU ship-type code without guessing invalid input."""
    text = _text(value)
    if text is None or not text.isascii() or not text.isdigit():
        return None
    number = int(text)
    if number > 99:
        return None
    return "0" if number == 0 else f"{number:02d}"


def _parse_instant(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if instant.tzinfo is None or instant.utcoffset() is None:
        return None
    return instant.astimezone(UTC)
