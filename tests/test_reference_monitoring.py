"""Freshness, refresh failure, crosswalk drift and ontology receipt reports."""

from __future__ import annotations

import foundry.reference_monitoring as monitoring
from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference import (
    ReferenceConcept,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
    read_reference_snapshot,
    write_reference_snapshot,
)
from foundry.reference_monitoring import (
    append_projection_receipt,
    append_refresh_event,
    build_reference_status,
)
from foundry.reference_resolution import propose_vehicle_model_crosswalks

AT = "2020-11-24T00:00:00Z"
LICENSE_ID = "CC0-1.0"
LICENSE_URL = "https://creativecommons.org/publicdomain/zero/1.0/"
ICAO_ID = normalize_source_id("icao-doc8643")
WIKIDATA_ID = normalize_source_id("wikidata")


def _concept(label: str, version: str) -> ReferenceConcept:
    return ReferenceConcept(
        source_record_key=stable_source_record_key(ICAO_ID, "designator:A320"),
        source_id=ICAO_ID,
        source_version=version,
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        retrieved_at=AT,
        concept_id="urn:icao:designator:A320",
        scheme_id="urn:icao:aircraft-type-designator",
        code="A320",
        labels=(ReferenceLabel("en", label),),
    )


def _model() -> ReferenceEntity:
    return ReferenceEntity(
        source_record_key=stable_source_record_key(WIKIDATA_ID, "model:Q100"),
        source_id=WIKIDATA_ID,
        source_version="wikidata-v1",
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        retrieved_at=AT,
        entity_kind="vehicle_model",
        external_ids=(ReferenceIdentifier("https://www.wikidata.org/", "Q100"),),
        names=(ReferenceLabel("en", "Airbus A320"),),
    )


def _write_candidate_snapshots(root, label="Airbus A320"):
    concept = _concept(label, "icao-v1")
    model = _model()
    write_reference_snapshot([concept], root=root)
    write_reference_snapshot([model], root=root)
    candidate = propose_vehicle_model_crosswalks([concept], [model])[0]
    resolution_info = write_reference_snapshot(candidate.to_assertions(), root=root)
    return read_reference_snapshot(root, "vehicle-reference-resolution", resolution_info.id)


def test_refresh_failure_is_visible_and_source_changes_mark_candidate_drift(tmp_path):
    resolution = _write_candidate_snapshots(tmp_path)
    append_refresh_event(
        tmp_path,
        {
            "event": "started",
            "attempt_id": "attempt-1",
            "builder": "maritime",
            "recorded_at": AT,
        },
    )
    append_refresh_event(
        tmp_path,
        {
            "event": "finished",
            "attempt_id": "attempt-1",
            "recorded_at": AT,
            "exit_code": 1,
        },
    )

    write_reference_snapshot([_concept("Airbus A320 family", "icao-v2")], root=tmp_path)
    status = build_reference_status(tmp_path)

    assert status["refresh_attempts"]["failed_count"] == 1
    assert status["refresh_attempts"]["latest_by_builder"]["maritime"]["state"] == "failed"
    assert status["crosswalk_drift"]["candidate_count"] == 1
    assert status["crosswalk_drift"]["stale_candidate_count"] == 1
    assert status["projection_status"]["pending_count"] == 3
    assert resolution.info.source_id == "urn:source:vehicle-reference-resolution"


def test_projection_receipt_detects_ontology_change_after_projection(tmp_path, monkeypatch):
    resolution = _write_candidate_snapshots(tmp_path)

    monkeypatch.setattr(
        monitoring, "ontology_fingerprints", lambda: {"ontology/vehicle.ttl": "before"}
    )
    append_projection_receipt(tmp_path, resolution, "promoted")
    monkeypatch.setattr(
        monitoring, "ontology_fingerprints", lambda: {"ontology/vehicle.ttl": "after"}
    )

    report = build_reference_status(tmp_path)

    assert report["ontology_impact"]["baseline_available"] is True
    assert report["ontology_impact"]["changed_modules"] == ["ontology/vehicle.ttl"]
    assert report["projection_status"]["pending_count"] == 2


def test_new_source_snapshot_requires_crosswalk_refresh_even_when_facts_match(tmp_path):
    _write_candidate_snapshots(tmp_path)
    write_reference_snapshot([_concept("Airbus A320", "icao-v2")], root=tmp_path)

    report = build_reference_status(tmp_path)

    assert report["crosswalk_drift"]["stale_candidate_count"] == 0
    assert report["crosswalk_drift"]["refresh_required"] is True
    assert report["crosswalk_drift"]["input_sources_after_resolution"] == [ICAO_ID]


def test_freshness_threshold_is_optional_and_per_source(tmp_path):
    write_reference_snapshot([_concept("Airbus A320", "icao-v1")], root=tmp_path)

    report = build_reference_status(tmp_path, max_age_hours=1)

    assert len(report["sources"]) == 1
    assert report["sources"][0]["stale"] is True
    assert report["sources"][0]["max_age_hours"] == 1
