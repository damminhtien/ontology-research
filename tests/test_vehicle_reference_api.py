"""Vehicle reference query endpoints over the offline snapshot fixture."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from test_vehicle_reference_query import ICAO_SCHEME, _fixture_query_service

from foundry.console.api import reference as reference_api
from foundry.console.app import create_app
from foundry.provenance import normalize_source_id

ICAO_SOURCE = normalize_source_id("icao-doc8643")


def test_reference_routes_serve_snapshots_with_source_scoped_provenance(
    tmp_path,
    monkeypatch,
):
    _fixture_query_service(tmp_path)
    monkeypatch.setenv("FOUNDRY_REFERENCE_ROOT", str(tmp_path))
    monkeypatch.delenv("FOUNDRY_DATABASE_URL", raising=False)
    monkeypatch.delenv("FOUNDRY_PROVENANCE_TOKENS", raising=False)
    reference_api.reset_reference_cache()

    with TestClient(create_app()) as client:
        types = client.get(
            "/api/v1/reference/vehicle-types",
            params={"scheme_id": ICAO_SCHEME, "code": "A320"},
        )
        model = client.get("/api/v1/reference/models/Q100")
        variants = client.get("/api/v1/reference/models/Q100/variants")
        specifications = client.get("/api/v1/reference/models/Q100/specifications")
        design_class_specifications = client.get(
            "/api/v1/reference/design-classes/Q1061474/specifications"
        )
        identifier = client.get("/api/v1/reference/identifiers/icao/A320")
        crosswalks = client.get("/api/v1/reference/crosswalks", params={"status": "candidate"})
        evidence = client.get("/api/v1/reference/models/Q100/evidence")

    assert types.status_code == 200
    assert types.json()["total"] == 1
    assert "source_id" not in types.json()["vehicle_types"][0]
    assert model.status_code == 200
    assert model.json()["model"]["entity_id"] == "https://www.wikidata.org/entity/Q100"
    assert variants.json()["variants"][0]["entity_id"] == "https://www.wikidata.org/entity/Q101"
    assert specifications.json()["specifications"][0]["object"]["value"] == "37.57"
    assert design_class_specifications.status_code == 200
    assert design_class_specifications.json()["specifications"][0]["object"]["value"] == "210"
    assert identifier.json()["crosswalks"][0]["match_status"] == "candidate"
    assert crosswalks.json()["total"] == 1
    assert any(item["record_type"] == "crosswalk" for item in evidence.json()["evidence"])


def test_reference_routes_reveal_source_provenance_only_to_granted_token(
    tmp_path,
    monkeypatch,
):
    _fixture_query_service(tmp_path)
    monkeypatch.setenv("FOUNDRY_REFERENCE_ROOT", str(tmp_path))
    monkeypatch.delenv("FOUNDRY_DATABASE_URL", raising=False)
    monkeypatch.setenv("FOUNDRY_PROVENANCE_TOKENS", f'{{"reader": ["{ICAO_SOURCE}"]}}')
    reference_api.reset_reference_cache()

    with TestClient(create_app()) as client:
        hidden = client.get(
            "/api/v1/reference/vehicle-types",
            params={"scheme_id": ICAO_SCHEME, "code": "A320"},
        )
        visible = client.get(
            "/api/v1/reference/vehicle-types",
            params={"scheme_id": ICAO_SCHEME, "code": "A320"},
            headers={"Authorization": "Bearer reader"},
        )

    assert hidden.status_code == visible.status_code == 200
    assert "source_id" not in hidden.json()["vehicle_types"][0]
    assert visible.json()["vehicle_types"][0]["source_id"] == ICAO_SOURCE


def test_large_snapshot_requires_postgres_instead_of_in_memory_api(tmp_path, monkeypatch):
    manifest_path = tmp_path / "sources" / "fixture" / "manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(
        json.dumps(
            {
                "source_id": "wikidata",
                "latest": "fixture-snapshot",
                "snapshots": [
                    {
                        "id": "fixture-snapshot",
                        "rows": {
                            "concepts": reference_api.MAX_IN_MEMORY_REFERENCE_RECORDS + 1,
                            "entities": 0,
                            "assertions": 0,
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(reference_api, "default_reference_root", lambda: tmp_path)
    monkeypatch.setattr(
        reference_api,
        "read_reference_snapshot",
        lambda *_args, **_kwargs: pytest.fail("oversized snapshot should be rejected first"),
    )
    reference_api.reset_reference_cache()

    with pytest.raises(RuntimeError, match="FOUNDRY_DATABASE_URL"):
        reference_api._memory_reference_model()
