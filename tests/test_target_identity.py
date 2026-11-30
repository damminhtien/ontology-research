"""Tests for exact-ID aircraft and vessel metadata lookups."""

from __future__ import annotations

import pytest

from foundry.target_identity import TargetIdentityError, lookup_target_identity


def test_aircraft_lookup_returns_registration_operator_and_country():
    requested = []

    def fetch_json(url):
        requested.append(url)
        return {
            "response": {
                "aircraft": {
                    "mode_s": "88044d",
                    "registration": "HS-ABM",
                    "registered_owner_country_name": "Thailand",
                    "registered_owner_country_iso_name": "TH",
                    "registered_owner": "Thai AirAsia",
                    "manufacturer": "Airbus",
                    "type": "A320 216",
                }
            }
        }

    result = lookup_target_identity("icao24", "88044d", fetch_json=fetch_json)

    assert requested == ["https://api.adsbdb.com/v0/aircraft/88044d"]
    assert result["display_name"] == "HS-ABM"
    assert result["operator"] == "Thai AirAsia"
    assert result["country"] == "Thailand"
    assert result["source"]["id"] == "adsbdb"
    assert result["metadata_scope"] == "current_registry_lookup"


def test_vessel_lookup_accepts_source_scoped_mmsi_and_preserves_field_sources():
    requested = []

    def fetch_json(url):
        requested.append(url)
        return {
            "type": "Feature",
            "first_seen": "2025-11-18T11:55:47Z",
            "properties": {
                "mmsi": 574001234,
                "name": "NAM THINH 26",
                "flag": "VN",
                "imo": "9876543",
                "callsign": "XVAB2",
                "provenance": {"name": "AIS", "flag": "AIS"},
                "sources": [{"name": "Open Waters", "license": "CC-BY-4.0"}],
            },
        }

    result = lookup_target_identity(
        "openwaters-vessel-key",
        "574001234:imo-9876543",
        fetch_json=fetch_json,
    )

    assert requested == ["https://ais.openwaters.io/v1/vessels/574001234"]
    assert result["display_name"] == "NAM THINH 26"
    assert result["country_code"] == "VN"
    assert result["imo"] == "9876543"
    assert result["field_provenance"] == {"name": "AIS", "flag": "AIS"}
    assert result["source"]["id"] == "openwaters-ais"


def test_unsupported_or_malformed_ids_are_not_sent_to_sources():
    calls = []

    def fetch_json(url):
        calls.append(url)
        raise AssertionError("invalid IDs should not trigger a source request")

    assert lookup_target_identity("name", "Thai AirAsia", fetch_json=fetch_json) is None
    assert lookup_target_identity("icao24", "not-hex", fetch_json=fetch_json) is None
    assert lookup_target_identity("ais-mmsi", "123", fetch_json=fetch_json) is None
    assert calls == []


def test_bad_source_payload_is_reported_with_context():
    def fetch_json(_url):
        return {"unexpected": []}

    with pytest.raises(TargetIdentityError, match="aircraft object"):
        lookup_target_identity("icao24", "88044d", fetch_json=fetch_json)
