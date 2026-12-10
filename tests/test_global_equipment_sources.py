"""Offline tests for the reusable global equipment source adapters."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from foundry.reference import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    write_reference_snapshot,
)
from foundry.reference_sources.global_equipment import (
    EQUIPMENT_HAS_CLASSIFICATION,
    EQUIPMENT_HAS_SPECIFICATION,
    EQUIPMENT_MODEL_YEAR,
    EUROPEANA_LICENSE_ID,
    GlobalEquipmentSourceError,
    build_europeana_search_url,
    build_nhtsa_vpic_url,
    build_smithsonian_search_url,
    parse_europeana_search_json,
    parse_nhtsa_vpic_json,
    parse_opendronelist_csv,
    parse_smithsonian_search_json,
)
from foundry.reference_sources.raw import write_raw_snapshot

RETRIEVED_AT = "2026-12-09T00:00:00Z"


def test_opendronelist_maps_entities_classifications_specs_and_provenance() -> None:
    content = (
        b"manufacturer,name,class,weight,max_takeoff,endurance,has_camera,is_toy\n"
        b"Acme Robotics,Scout,Multirotor,250,300,20,true,false\n"
        b"Acme Robotics,Scout,Multirotor,250,300,20,true,false\n"
        b"Northwind,Surveyor,Fixed-wing,1200,,,false,false\n"
    )

    records = parse_opendronelist_csv(
        content,
        source_version="git-test",
        retrieved_at=RETRIEVED_AT,
    )

    entities = [record for record in records if isinstance(record, ReferenceEntity)]
    concepts = [record for record in records if isinstance(record, ReferenceConcept)]
    assertions = [record for record in records if isinstance(record, ReferenceAssertion)]
    assert {entity.entity_kind for entity in entities} == {"manufacturer", "equipment_model"}
    assert len([entity for entity in entities if entity.entity_kind == "equipment_model"]) == 2
    assert len(concepts) == 2
    assert any(assertion.predicate == EQUIPMENT_HAS_CLASSIFICATION for assertion in assertions)
    assert sum(assertion.predicate == EQUIPMENT_HAS_SPECIFICATION for assertion in assertions) == 4
    assert all(record.source_id == "urn:source:opendronelist" for record in records)
    assert all(record.license_id == "MIT" for record in records)
    assert all(record.retrieved_at == RETRIEVED_AT for record in records)
    assert len({record.source_record_key for record in records}) == len(records)


def test_opendronelist_rejects_conflicting_duplicate_model() -> None:
    content = (
        b"manufacturer,name,class,weight,max_takeoff,endurance,has_camera,is_toy\n"
        b"Acme,Scout,Multirotor,250,300,20,true,false\n"
        b"Acme,Scout,Multirotor,251,300,20,true,false\n"
    )

    with pytest.raises(GlobalEquipmentSourceError, match="conflicting duplicate"):
        parse_opendronelist_csv(content, source_version="git-test", retrieved_at=RETRIEVED_AT)


def test_nhtsa_vpic_maps_makes_models_and_model_year() -> None:
    content = json.dumps(
        {
            "Results": [
                {
                    "Make_ID": 1,
                    "Make_Name": "Northwind Motors",
                    "Model_ID": 7,
                    "Model_Name": "Roadster",
                    "ModelYear": "2024",
                }
            ]
        }
    ).encode()

    records = parse_nhtsa_vpic_json(
        content,
        source_version="api-test:models:1",
        endpoint_kind="models",
        retrieved_at=RETRIEVED_AT,
    )

    model = next(
        record
        for record in records
        if isinstance(record, ReferenceEntity) and record.entity_kind == "vehicle_model"
    )
    maker = next(
        record
        for record in records
        if isinstance(record, ReferenceEntity) and record.entity_kind == "manufacturer"
    )
    year = next(record for record in records if isinstance(record, ReferenceAssertion))
    assert model.names[0].value == "Roadster"
    assert model.relations[0].target_id.startswith("urn:vehicle:reference-entity:")
    assert maker.external_ids[0].identifier == "1"
    assert year.predicate == EQUIPMENT_MODEL_YEAR
    assert year.literal_value == "2024"


def test_smithsonian_filters_rights_and_keeps_source_record_identity() -> None:
    content = json.dumps(
        {
            "response": {
                "rows": [
                    {"id": "edan-1", "title": "Historic aircraft", "rights": "CC0 1.0"},
                    {"id": "edan-2", "title": "Restricted aircraft", "rights": "Copyright"},
                ]
            }
        }
    ).encode()

    records = parse_smithsonian_search_json(
        content,
        source_version="edan-test",
        retrieved_at=RETRIEVED_AT,
    )

    assert len(records) == 1
    record = records[0]
    assert isinstance(record, ReferenceEntity)
    assert record.entity_kind == "physical_asset"
    assert record.external_ids[0].identifier == "edan-1"
    assert record.license_id == "CC0-1.0-eligible"

    with pytest.raises(GlobalEquipmentSourceError, match="no eligible"):
        parse_smithsonian_search_json(
            b'{"response":{"rows":[{"id":"x","title":"Restricted","rights":"Copyright"}]}}',
            source_version="edan-test",
            retrieved_at=RETRIEVED_AT,
        )


def test_europeana_maps_metadata_and_preserves_item_rights() -> None:
    content = json.dumps(
        {
            "items": [
                {
                    "id": "/2020601/https___example_org_aircraft_1",
                    "title": ["Historic aircraft"],
                    "guid": "https://www.europeana.eu/item/2020601/example-1",
                    "edmRights": ["http://creativecommons.org/publicdomain/mark/1.0/"],
                },
                {
                    "id": "/2020601/restricted",
                    "title": ["Restricted aircraft"],
                    "edmRights": ["http://rightsstatements.org/vocab/InC/1.0/"],
                },
            ]
        }
    ).encode()

    records = parse_europeana_search_json(
        content,
        source_version="europeana-test",
        retrieved_at=RETRIEVED_AT,
    )

    entities = [record for record in records if isinstance(record, ReferenceEntity)]
    assertions = [record for record in records if isinstance(record, ReferenceAssertion)]
    assert len(entities) == 2
    assert {entity.entity_kind for entity in entities} == {"physical_asset"}
    assert all(entity.license_id == EUROPEANA_LICENSE_ID for entity in entities)
    assert len(assertions) == 2
    assert all(assertion.predicate.endswith("/rights") for assertion in assertions)
    assert all(assertion.evidence_locator for assertion in assertions)


def test_europeana_rejects_missing_items_and_bounds_search_url() -> None:
    with pytest.raises(GlobalEquipmentSourceError, match="items list"):
        parse_europeana_search_json(
            b'{"totalResults": 0}',
            source_version="europeana-test",
            retrieved_at=RETRIEVED_AT,
        )

    url = build_europeana_search_url(query="historic aircraft", api_key="secret", rows=2)
    assert "query=historic+aircraft" in url
    assert "wskey=secret" in url
    assert "rows=2" in url


def test_source_urls_are_bounded_and_do_not_change_endpoint_contract() -> None:
    assert build_nhtsa_vpic_url(endpoint_kind="makes").endswith("GetAllMakes?format=json")
    assert "GetModelsForMakeId/12?format=json" in build_nhtsa_vpic_url(
        endpoint_kind="models", make_id="12"
    )
    url = build_smithsonian_search_url(query="aircraft", api_key="secret", rows=2)
    assert "api_key=secret" in url
    assert "rows=2" in url


def test_global_source_raw_and_normalized_snapshots_are_idempotent(tmp_path: Path) -> None:
    content = (
        b"manufacturer,name,class,weight,max_takeoff,endurance,has_camera,is_toy\n"
        b"Acme,Scout,Multirotor,250,300,20,true,false\n"
    )
    records = parse_opendronelist_csv(
        content,
        source_version="git-test",
        retrieved_at=RETRIEVED_AT,
    )

    first_raw = write_raw_snapshot(
        content,
        root=tmp_path,
        source_id="opendronelist",
        source_version="git-test",
        source_url="https://example.test/list.csv",
        license_id="MIT",
        license_url="https://opensource.org/license/mit/",
        content_type="text/csv",
        retrieved_at=RETRIEVED_AT,
    )
    second_raw = write_raw_snapshot(
        content,
        root=tmp_path,
        source_id="opendronelist",
        source_version="git-test",
        source_url="https://example.test/list.csv",
        license_id="MIT",
        license_url="https://opensource.org/license/mit/",
        content_type="text/csv",
        retrieved_at=RETRIEVED_AT,
    )
    first_snapshot = write_reference_snapshot(records, root=tmp_path)
    second_snapshot = write_reference_snapshot(records, root=tmp_path)

    assert first_raw.id == second_raw.id
    assert first_raw.created is True
    assert second_raw.created is False
    assert first_snapshot.id == second_snapshot.id
    assert first_snapshot.created is True
    assert second_snapshot.created is False


def test_global_equipment_cli_archives_and_publishes_local_payload(tmp_path: Path) -> None:
    payload_path = tmp_path / "list.csv"
    payload_path.write_bytes(
        b"manufacturer,name,class,weight,max_takeoff,endurance,has_camera,is_toy\n"
        b"Acme,Scout,Multirotor,250,300,20,true,false\n"
    )
    root = tmp_path / "reference"
    result = subprocess.run(
        [
            sys.executable,
            "tools/ingest_global_equipment.py",
            "--source",
            "opendronelist",
            "--path",
            str(payload_path),
            "--root",
            str(root),
            "--source-version",
            "git-test",
            "--retrieved-at",
            RETRIEVED_AT,
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "snapshot=" in result.stdout
    assert list((root / "raw" / "sources").rglob("manifest.json"))
    assert list((root / "sources").rglob("manifest.json"))
