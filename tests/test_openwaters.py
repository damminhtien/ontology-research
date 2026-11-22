"""Contracts for replaying source-reported Open Waters vessel positions."""

from __future__ import annotations

import json

from conftest import CORE_ONTOLOGY, SHAPES_FILE

from foundry.events import EventLog
from foundry.identity import IdentityService
from foundry.ingestion import IngestionPipeline
from foundry.openwaters import map_openwaters_vessel_record
from foundry.osint_consolidation import ingest_position
from foundry.projector import replay_log


def _row(**property_overrides):
    properties = {
        "kind": "vessel",
        "mmsi": 574001234,
        "seen": "2025-11-18T11:55:47Z",
        "msg_type": "ShipStaticData",
        "name": "NAM THINH 26",
        "flag": "VN",
        "imo": 9876543,
        "callsign": "XVAB2",
        "type": 70,
        "sog": 5.4,
        "cog": 112.0,
    }
    properties.update(property_overrides)
    return {
        "source_id": "openwaters-vessels-vn-scs",
        "record_id": "574001234:2025-11-18T11:55:47Z:ShipStaticData",
        "source_uri": "https://ais.openwaters.io/v1/vessels?bbox=5,98,15,108",
        "locator": "https://ais.openwaters.io/v1/vessels/574001234",
        "raw_record": {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [106.7, 10.8]},
            "properties": properties,
        },
    }


def test_openwaters_mapper_keeps_per_position_vessel_name_and_flag():
    position = map_openwaters_vessel_record(_row())

    assert position is not None
    assert position.external_namespace == "openwaters-vessel-key"
    assert position.external_id.startswith("574001234:")
    assert position.observed_at == "2025-11-18T11:55:47+00:00"
    assert position.entity_name.startswith("Vessel 574001234 ")
    measurements = {item["name"]: item["value"] for item in position.measurements}
    assert measurements["reported_name"] == "NAM THINH 26"
    assert measurements["country_code"] == "VN"
    assert measurements["imo"] == "9876543"


def test_openwaters_mapper_skips_non_vessels_invalid_ids_and_outside_points():
    assert map_openwaters_vessel_record(_row(kind="aton")) is None
    wrong_source = _row()
    wrong_source["source_id"] = "unexpected-source"
    assert map_openwaters_vessel_record(wrong_source) is None
    assert map_openwaters_vessel_record(_row(mmsi=123)) is None
    outside = _row()
    outside["raw_record"]["geometry"]["coordinates"] = [130.0, 10.8]
    assert map_openwaters_vessel_record(outside) is None


def test_ingested_vessel_point_retains_time_specific_identity_evidence(tmp_path):
    log = EventLog(tmp_path / "events.jsonl")
    identity = IdentityService()
    pipeline = IngestionPipeline(
        identity=identity,
        log=log,
        ontology_path=CORE_ONTOLOGY,
        shapes_path=SHAPES_FILE,
    )
    position = map_openwaters_vessel_record(_row())
    assert position is not None

    entity, assertion = ingest_position(pipeline, position)

    assert entity.accepted and assertion.accepted
    assert identity.identity(entity.canonical_id)[2]["openwaters-vessel-key"] == {
        position.external_id
    }
    evidence = log.read_all()[-1].payload["evidence"][0]
    assert evidence["reported_identity"] == {
        "reported_name": "NAM THINH 26",
        "country_code": "VN",
        "callsign": "XVAB2",
        "ship_type": "70",
        "mmsi": "574001234",
        "imo": "9876543",
    }
    model, _stats = replay_log(log)
    page = model.geospatial_positions_page(limit=10, offset=0)
    assert page.items[0]["identity_reports"] == [
        {
            "reported_name": "NAM THINH 26",
            "country_code": "VN",
            "callsign": "XVAB2",
            "ship_type": "70",
            "mmsi": "574001234",
            "imo": "9876543",
            "source_id": "urn:source:openwaters-vessels-vn-scs",
        }
    ]


def test_composite_vessel_key_resolves_even_when_names_are_ambiguous(tmp_path):
    log = EventLog(tmp_path / "ambiguous-name.jsonl")
    position = map_openwaters_vessel_record(_row())
    assert position is not None
    existing_entity_id = "urn:world:entity:similar-vessel-name"
    identity = IdentityService()
    identity.register(
        entity_id=existing_entity_id,
        entity_type="Platform",
        aliases=[position.entity_name],
    )
    pipeline = IngestionPipeline(
        identity=identity,
        log=log,
        ontology_path=CORE_ONTOLOGY,
        shapes_path=SHAPES_FILE,
    )

    entity, assertion = ingest_position(pipeline, position)

    assert entity.accepted and assertion.accepted
    assert entity.canonical_id != existing_entity_id
    assert identity.store.external_owners("openwaters-vessel-key", position.external_id) == {
        entity.canonical_id
    }


def test_openwaters_cli_reads_only_source_specific_archive(tmp_path):
    from tools.ingest_openwaters_vessels import _read_records

    source_dir = tmp_path / "run-1" / "records"
    source_dir.mkdir(parents=True)
    source_file = source_dir / "openwaters-vessels-vn-scs.jsonl"
    source_file.write_text(json.dumps(_row()) + "\n", encoding="utf-8")
    duplicate_rollup = source_dir.parent / "records.jsonl"
    duplicate_rollup.write_text(json.dumps(_row()) + "\n", encoding="utf-8")

    records, invalid_lines = _read_records(tmp_path)

    assert invalid_lines == 0
    assert len(records) == 1


def test_openwaters_ingest_merges_repeated_rows_and_rejects_point_conflicts():
    from tools.ingest_openwaters_vessels import _deduplicate_positions

    first = _row()
    del first["raw_record"]["properties"]["callsign"]
    enriched = _row()
    positions, duplicates, conflicts = _deduplicate_positions([first, enriched])

    assert duplicates == 1
    assert conflicts == ()
    assert len(positions) == 1
    assert {item["name"]: item["value"] for item in positions[0].measurements}[
        "callsign"
    ] == "XVAB2"

    conflicting = _row()
    conflicting["raw_record"]["geometry"]["coordinates"] = [106.8, 10.8]
    positions, duplicates, conflicts = _deduplicate_positions([_row(), conflicting])

    assert duplicates == 1
    assert conflicts == ("574001234:2025-11-18T11:55:47Z:ShipStaticData",)
    assert len(positions) == 1


def test_openwaters_ingest_dismisses_only_reviews_with_registered_keys(tmp_path):
    from foundry.events import make_event
    from tools.ingest_openwaters_vessels import _dismiss_resolved_openwaters_reviews

    log = EventLog(tmp_path / "review-events.jsonl")
    identity = IdentityService()
    identity.register(
        entity_id="urn:world:entity:reviewed-vessel",
        entity_type="Platform",
        external_ids={"openwaters-vessel-key": "574001234:imo-9876543"},
    )
    log.extend(
        [
            make_event(
                "ResolutionReviewQueued",
                {
                    "external_source": "openwaters-vessel-key",
                    "external_id": "574001234:imo-9876543",
                },
            ),
            make_event(
                "ResolutionReviewQueued",
                {
                    "external_source": "openwaters-vessel-key",
                    "external_id": "574001235:imo-9876544",
                },
            ),
        ]
    )

    dismissed = _dismiss_resolved_openwaters_reviews(
        log,
        identity,
        {"574001234:imo-9876543", "574001235:imo-9876544"},
    )

    assert dismissed == 1
    resolution_events = [
        event for event in log.iter_all() if event.event_type == "ResolutionReviewResolved"
    ]
    assert len(resolution_events) == 1
    assert resolution_events[0].payload["external_id"] == "574001234:imo-9876543"
