"""Entity-level joins from OSINT type signals to vehicle reference records."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from foundry.console.api import intelligence, projection, reference
from foundry.console.app import create_app
from foundry.events import EventLog, make_event
from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference import (
    ReferenceConcept,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
    write_reference_snapshot,
)
from foundry.reference_resolution import propose_vehicle_model_crosswalks
from foundry.reference_sources.icao_doc8643 import ICAO_SCHEME_ID
from foundry.vehicle_enrichment import (
    VEHICLE_HAS_MODEL,
    VEHICLE_REPORTED_CLASSIFICATION_CODE,
    vehicle_reference_enrichment,
)

FEED_SOURCE = normalize_source_id("aircraft-feed")
TYPE_SOURCE = normalize_source_id("icao-doc8643")
MODEL_SOURCE = normalize_source_id("wikidata")
SCHEME_ID = ICAO_SCHEME_ID
WIKIDATA_SCHEME = "https://www.wikidata.org/"
ENTITY_ID = "urn:test:aircraft:abc123"
VEHICLE_NS = "https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#"


def _reference_snapshots(root):
    concept = ReferenceConcept(
        source_record_key=stable_source_record_key(TYPE_SOURCE, "designator:A320"),
        source_id=TYPE_SOURCE,
        source_version="test-icao-v1",
        license_id="NOASSERTION",
        license_url=None,
        retrieved_at="2026-11-24T00:00:00Z",
        concept_id="urn:icao:aircraft-type:A320",
        scheme_id=SCHEME_ID,
        code="A320",
        labels=(ReferenceLabel("en", "Airbus A320"),),
    )
    model = ReferenceEntity(
        source_record_key=stable_source_record_key(MODEL_SOURCE, "aircraft-model:Q100"),
        source_id=MODEL_SOURCE,
        source_version="test-wikidata-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at="2026-11-24T00:00:00Z",
        entity_kind="vehicle_model",
        external_ids=(ReferenceIdentifier(WIKIDATA_SCHEME, "Q100"),),
        names=(ReferenceLabel("en", "Airbus A320"),),
    )
    concept_info = write_reference_snapshot([concept], root=root)
    model_info = write_reference_snapshot([model], root=root)
    candidates = propose_vehicle_model_crosswalks([concept], [model])
    resolution_info = write_reference_snapshot(
        [assertion for candidate in candidates for assertion in candidate.to_assertions()],
        root=root,
    )
    assert concept_info.created and model_info.created and resolution_info.created


def _event_log(path):
    log = EventLog(path)
    log.extend(
        [
            make_event(
                "EntityCreated",
                {
                    "entity_id": ENTITY_ID,
                    "entity_type": "Platform",
                    "name": "Aircraft abc123",
                    "name_aliases": [],
                    "external_ids": [{"source": "icao24", "external_id": "abc123"}],
                },
            ),
            make_event(
                "EntityCreated",
                {
                    "entity_id": "urn:test:operator:former",
                    "entity_type": "Organization",
                    "name": "Former Operator",
                },
            ),
            make_event(
                "EntityCreated",
                {
                    "entity_id": "urn:test:operator:current",
                    "entity_type": "Organization",
                    "name": "Current Operator",
                },
            ),
            make_event(
                "EntityCreated",
                {
                    "entity_id": "urn:test:owner:one",
                    "entity_type": "Organization",
                    "name": "Registered Owner",
                },
            ),
            make_event(
                "AssertionMade",
                {
                    "assertion_id": "urn:test:assertion:position",
                    "subject_id": ENTITY_ID,
                    "predicate_iri": f"{VEHICLE_NS}reportedPosition",
                    "object": {"kind": "location", "value": "urn:test:location:1"},
                    "valid_from": "2026-11-23T12:00:00Z",
                    "valid_until": "2026-11-23T12:00:01Z",
                    "source_ids": [FEED_SOURCE],
                    "evidence": [
                        {
                            "source_id": FEED_SOURCE,
                            "locator": "https://feed.example/aircraft/abc123",
                            "reported_identity": {"aircraft_type": "A320", "ship_type": "70"},
                        }
                    ],
                },
            ),
            make_event(
                "AssertionMade",
                {
                    "assertion_id": "urn:test:assertion:aircraft-type",
                    "subject_id": ENTITY_ID,
                    "predicate_iri": f"{VEHICLE_NS}reportedClassificationCode",
                    "object": {"kind": "literal", "value": "A320"},
                    "valid_from": "2026-11-23T12:00:00Z",
                    "valid_until": "2026-11-23T12:00:01Z",
                    "source_ids": [FEED_SOURCE],
                    "evidence": [
                        {
                            "source_id": FEED_SOURCE,
                            "locator": "https://feed.example/aircraft/abc123",
                            "reported_classifications": [
                                {
                                    "field": "aircraft_type",
                                    "scheme_id": SCHEME_ID,
                                    "code": "A320",
                                }
                            ],
                        }
                    ],
                },
            ),
            make_event(
                "AssertionMade",
                {
                    "assertion_id": "urn:test:assertion:direct-model",
                    "subject_id": ENTITY_ID,
                    "predicate_iri": f"{VEHICLE_NS}hasModel",
                    "object": {
                        "kind": "entity",
                        "value": "https://www.wikidata.org/entity/Q100",
                    },
                    "valid_from": "2026-11-23T12:00:00Z",
                    "source_ids": [FEED_SOURCE],
                    "evidence": [
                        {
                            "source_id": FEED_SOURCE,
                            "locator": "https://registry.example/aircraft/abc123",
                        }
                    ],
                },
            ),
            make_event(
                "AssertionMade",
                {
                    "assertion_id": "urn:test:assertion:operator-former",
                    "subject_id": ENTITY_ID,
                    "predicate_iri": f"{VEHICLE_NS}operatedBy",
                    "object": {"kind": "entity", "value": "urn:test:operator:former"},
                    "valid_from": "2026-11-22T00:00:00Z",
                    "valid_until": "2026-11-23T12:00:00Z",
                    "source_ids": [FEED_SOURCE],
                    "evidence": [
                        {
                            "source_id": FEED_SOURCE,
                            "locator": "https://registry.example/aircraft/abc123/history/1",
                        }
                    ],
                },
            ),
            make_event(
                "AssertionMade",
                {
                    "assertion_id": "urn:test:assertion:operator-current",
                    "subject_id": ENTITY_ID,
                    "predicate_iri": f"{VEHICLE_NS}operatedBy",
                    "object": {"kind": "entity", "value": "urn:test:operator:current"},
                    "valid_from": "2026-11-23T12:00:00Z",
                    "source_ids": [FEED_SOURCE],
                    "evidence": [
                        {
                            "source_id": FEED_SOURCE,
                            "locator": "https://registry.example/aircraft/abc123/history/2",
                        }
                    ],
                },
            ),
            make_event(
                "AssertionMade",
                {
                    "assertion_id": "urn:test:assertion:owner",
                    "subject_id": ENTITY_ID,
                    "predicate_iri": f"{VEHICLE_NS}ownedBy",
                    "object": {"kind": "entity", "value": "urn:test:owner:one"},
                    "valid_from": "2026-11-20T00:00:00Z",
                    "source_ids": [FEED_SOURCE],
                    "evidence": [
                        {
                            "source_id": FEED_SOURCE,
                            "locator": "https://registry.example/aircraft/abc123/owner",
                        }
                    ],
                },
            ),
        ]
    )
    return log


def test_vehicle_reference_enrichment_resolves_only_declared_scheme_and_keeps_candidates(
    tmp_path, monkeypatch
):
    log = _event_log(tmp_path / "vehicle-reference-events.jsonl")
    _reference_snapshots(tmp_path / "references")
    monkeypatch.setenv("FOUNDRY_EVENT_LOG", str(log.path))
    monkeypatch.setenv("FOUNDRY_REFERENCE_ROOT", str(tmp_path / "references"))
    monkeypatch.delenv("FOUNDRY_DATABASE_URL", raising=False)
    monkeypatch.delenv("FOUNDRY_PROVENANCE_TOKENS", raising=False)
    projection.reset_cache()
    reference.reset_reference_cache()
    intelligence._identity_cache = None
    intelligence._identity_cache_key = None

    with TestClient(create_app()) as client:
        anonymous = client.get(f"/api/v1/entities/{ENTITY_ID}/vehicle-reference")
        monkeypatch.setenv(
            "FOUNDRY_PROVENANCE_TOKENS",
            json.dumps({"feed-reader": [FEED_SOURCE]}),
        )
        visible = client.get(
            f"/api/v1/entities/{ENTITY_ID}/vehicle-reference",
            headers={"Authorization": "Bearer feed-reader"},
        )
        operator_timeline = client.get(
            f"/api/v1/entities/{ENTITY_ID}/timeline",
            params={"predicate_iri": f"{VEHICLE_NS}operatedBy"},
            headers={"Authorization": "Bearer feed-reader"},
        )
        operator_page = client.get(
            f"/api/v1/entities/{ENTITY_ID}/vehicle-reference",
            params={"offset": 100, "operator_limit": 1, "operator_offset": 1},
            headers={"Authorization": "Bearer feed-reader"},
        )

    assert anonymous.status_code == visible.status_code == 200
    assert anonymous.json()["classifications"] == []
    assert anonymous.json()["operator_history"]["total"] == 2
    assert anonymous.json()["operator_history"]["assertions"][0]["evidence"] == []
    assert anonymous.json()["operator_history"]["assertions"][0]["redacted_evidence_count"] == 1
    result = visible.json()
    aircraft_type = next(
        item for item in result["classifications"] if item["field"] == "aircraft_type"
    )
    assert aircraft_type["status"] == "resolved"
    assert aircraft_type["scheme_id"] == SCHEME_ID
    assert aircraft_type["concepts"][0]["concept_id"] == "urn:icao:aircraft-type:A320"
    assert "source_id" not in aircraft_type["concepts"][0]
    assert aircraft_type["model_candidates"][0]["model_id"] == (
        "https://www.wikidata.org/entity/Q100"
    )
    assert aircraft_type["model_candidates"][0]["assigned_to_vehicle"] is False
    assert result["model_candidates"][0]["matches"][0]["assertion_id"] == (
        "urn:test:assertion:aircraft-type"
    )
    assert result["asserted_models"][0]["model_id"] == "https://www.wikidata.org/entity/Q100"
    assert result["asserted_models"][0]["model"]["entity_kind"] == "vehicle_model"
    operator_history = result["operator_history"]
    assert operator_history["total"] == 2
    assert {item["target"]["name"] for item in operator_history["assertions"]} == {
        "Former Operator",
        "Current Operator",
    }
    assert all(item["source_ids"] == [FEED_SOURCE] for item in operator_history["assertions"])
    assert all(item["evidence"] for item in operator_history["assertions"])
    owner_history = result["owner_history"]
    assert owner_history["total"] == 1
    assert owner_history["assertions"][0]["target"]["name"] == "Registered Owner"
    assert owner_history["assertions"][0]["valid_from"] == "2026-11-20T00:00:00Z"
    assert operator_timeline.status_code == 200
    assert operator_timeline.json()["total"] == 2
    assert all(
        item["predicate_iri"] == f"{VEHICLE_NS}operatedBy"
        for item in operator_timeline.json()["assertions"]
    )
    assert operator_page.status_code == 200
    assert operator_page.json()["operator_history"]["total"] == 2
    assert operator_page.json()["operator_history"]["offset"] == 1
    assert operator_page.json()["operator_history"]["assertions"][0]["target"]["name"] == (
        "Current Operator"
    )

    ship_type = next(item for item in result["classifications"] if item["field"] == "ship_type")
    assert ship_type["status"] == "unresolved"
    assert ship_type["scheme_id"] is None
    assert "does not declare" in ship_type["reason"]
    assert result["unresolved_count"] == 1


def test_vehicle_reference_enrichment_does_not_cross_scheme_codes(tmp_path, monkeypatch):
    log = _event_log(tmp_path / "vehicle-reference-wrong-scheme.jsonl")
    _reference_snapshots(tmp_path / "references")
    wrong_scheme_event = make_event(
        "AssertionMade",
        {
            "assertion_id": "urn:test:assertion:wrong-scheme",
            "subject_id": ENTITY_ID,
            "predicate_iri": f"{VEHICLE_NS}reportedClassificationCode",
            "object": {"kind": "literal", "value": "A320"},
            "valid_from": "2026-11-23T12:01:00Z",
            "valid_until": "2026-11-23T12:01:01Z",
            "source_ids": [FEED_SOURCE],
            "evidence": [
                {
                    "source_id": FEED_SOURCE,
                    "reported_classifications": [
                        {"field": "aircraft_type", "scheme_id": "urn:test:other", "code": "A320"}
                    ],
                }
            ],
        },
    )
    log.append(wrong_scheme_event)
    monkeypatch.setenv("FOUNDRY_EVENT_LOG", str(log.path))
    monkeypatch.setenv("FOUNDRY_REFERENCE_ROOT", str(tmp_path / "references"))
    monkeypatch.delenv("FOUNDRY_DATABASE_URL", raising=False)
    monkeypatch.setenv("FOUNDRY_PROVENANCE_TOKENS", json.dumps({"feed-reader": [FEED_SOURCE]}))
    projection.reset_cache()
    reference.reset_reference_cache()
    intelligence._identity_cache = None
    intelligence._identity_cache_key = None

    with TestClient(create_app()) as client:
        response = client.get(
            f"/api/v1/entities/{ENTITY_ID}/vehicle-reference",
            headers={"Authorization": "Bearer feed-reader"},
        )

    assert response.status_code == 200
    classifications = response.json()["classifications"]
    wrong_scheme = next(item for item in classifications if item["scheme_id"] == "urn:test:other")
    assert wrong_scheme["status"] == "unresolved"
    assert wrong_scheme["concepts"] == []
    assert wrong_scheme["model_candidates"] == []


def test_explicit_normalized_code_suppresses_duplicate_unscoped_report():
    class EmptyLookup:
        def vehicle_identifier(self, scheme_id: str, code: str) -> dict:
            return {"concepts": [], "crosswalks": []}

        def vehicle_model(self, model_id: str) -> dict | None:
            return None

    valid_from = "2026-11-23T12:00:00Z"
    locator = "https://feed.example/vessel/1"
    result = vehicle_reference_enrichment(
        [
            {
                "assertion_id": "urn:test:position",
                "predicate_iri": f"{VEHICLE_NS}reportedPosition",
                "valid_from": valid_from,
                "source_ids": [FEED_SOURCE],
                "evidence": [
                    {
                        "source_id": FEED_SOURCE,
                        "locator": locator,
                        "reported_identity": {"ship_type": "1"},
                    }
                ],
            },
            {
                "assertion_id": "urn:test:classification",
                "predicate_iri": f"{VEHICLE_NS}reportedClassificationCode",
                "object": {"kind": "literal", "value": "01"},
                "valid_from": valid_from,
                "source_ids": [FEED_SOURCE],
                "evidence": [
                    {
                        "source_id": FEED_SOURCE,
                        "locator": locator,
                        "reported_classifications": [
                            {
                                "field": "ship_type",
                                "scheme_id": "urn:vehicle:scheme:ais:test",
                                "code": "01",
                            }
                        ],
                    }
                ],
            },
        ],
        EmptyLookup(),
    )

    assert len(result["classifications"]) == 1
    assert result["classifications"][0]["code"] == "01"
    assert result["classifications"][0]["scheme_id"] == "urn:vehicle:scheme:ais:test"


def test_vehicle_reference_enrichment_batches_repeated_reference_lookups():
    class CountingLookup:
        identifier_calls = 0
        model_calls = 0

        def vehicle_identifier(self, scheme_id: str, code: str) -> dict:
            self.identifier_calls += 1
            return {
                "concepts": [{"concept_id": "urn:test:concept"}],
                "crosswalks": [
                    {
                        "crosswalk_id": "urn:test:crosswalk",
                        "target_entity": "urn:test:model",
                        "match_status": "candidate",
                    }
                ],
            }

        def vehicle_model(self, model_id: str) -> dict | None:
            self.model_calls += 1
            return {"entity_id": model_id, "names": ["Example Model"]}

    lookup = CountingLookup()
    assertions = []
    for index in range(2):
        assertions.extend(
            [
                {
                    "assertion_id": f"urn:test:classification:{index}",
                    "predicate_iri": VEHICLE_REPORTED_CLASSIFICATION_CODE,
                    "object": {"kind": "literal", "value": "A320"},
                    "valid_from": "2026-11-23T12:00:00Z",
                    "source_ids": [FEED_SOURCE],
                    "evidence": [
                        {
                            "source_id": FEED_SOURCE,
                            "reported_classifications": [
                                {
                                    "field": "aircraft_type",
                                    "scheme_id": "https://example.org/aircraft-scheme",
                                    "code": "A320",
                                }
                            ],
                        }
                    ],
                },
                {
                    "assertion_id": f"urn:test:model:{index}",
                    "predicate_iri": VEHICLE_HAS_MODEL,
                    "object": {"kind": "entity", "value": "urn:test:model"},
                    "valid_from": "2026-11-23T12:00:00Z",
                },
            ]
        )

    result = vehicle_reference_enrichment(assertions, lookup)

    assert lookup.identifier_calls == 1
    assert lookup.model_calls == 1
    assert len(result["classifications"]) == 2
    assert result["asserted_models"][0]["model"] == result["asserted_models"][1]["model"]
    assert result["asserted_models"][0]["model"] is not result["asserted_models"][1]["model"]
