"""Safety and response checks for the loopback Vehicle Reference benchmark."""

import pytest
from benchmark_vehicle_reference_http import (
    CROSSWALK_PATH,
    IDENTIFIER_PATH,
    _percentile,
    _validate_loopback_url,
    _validate_response,
)


def test_benchmark_requires_a_loopback_url_without_credentials():
    assert _validate_loopback_url("http://127.0.0.1:8765/") == "http://127.0.0.1:8765"
    assert _validate_loopback_url("http://localhost:8765") == "http://localhost:8765"
    with pytest.raises(ValueError, match="loopback"):
        _validate_loopback_url("https://example.com")
    with pytest.raises(ValueError, match="credentials"):
        _validate_loopback_url("http://user:secret@127.0.0.1:8765")


def test_percentile_uses_nearest_rank():
    assert _percentile([4, 1, 3, 2], 0.5) == 2
    assert _percentile([4, 1, 3, 2], 0.95) == 4


def test_benchmark_validates_reference_lookup_and_crosswalk_page():
    assert (
        _validate_response(
            IDENTIFIER_PATH,
            {"code": "70", "concepts": [{"concept_id": "urn:test:concept"}]},
        )
        == 1
    )
    assert (
        _validate_response(
            CROSSWALK_PATH,
            {"total": 14805, "crosswalks": [{"crosswalk_id": "urn:test:crosswalk"}]},
        )
        == 14805
    )
    with pytest.raises(RuntimeError, match="AIS code 70"):
        _validate_response(IDENTIFIER_PATH, {"code": "79", "concepts": []})
