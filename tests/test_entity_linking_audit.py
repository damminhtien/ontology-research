"""Regression tests for event-based identity and relation inventory."""

from __future__ import annotations

from types import SimpleNamespace

from foundry.events import SemanticEvent
from tools import audit_entity_linking as audit


def _event(sequence, event_type, payload):
    return SemanticEvent(
        event_id=f"event-{sequence}",
        event_type=event_type,
        schema_version=6,
        occurred_at="2026-01-01T00:00:00Z",
        payload=payload,
        sequence=sequence,
    )


def test_audit_counts_event_sources_and_requires_matching_evidence_locator(monkeypatch, tmp_path):
    source = "urn:source:openwaters"
    common = {
        "subject_id": "entity-1",
        "valid_from": "2026-01-01T00:00:00Z",
        "valid_until": "2026-01-01T00:00:01Z",
        "source_ids": [source],
        "status": "asserted",
    }
    events = [
        _event(1, "EntityCreated", {"entity_id": "plane", "source_id": "feed-a"}),
        _event(
            2,
            "SourceRecordMatched",
            {
                "entity_id": "plane",
                "source_id": "feed-b",
                "identity_evidence": {"type": "authoritative_identifier"},
            },
        ),
        _event(
            3,
            "AssertionMade",
            {
                **common,
                "assertion_id": "old",
                "predicate_iri": audit.LOCATED_AT,
                "object": {"kind": "location"},
            },
        ),
        _event(
            4,
            "AssertionMade",
            {
                **common,
                "assertion_id": "code-70",
                "predicate_iri": audit.VEHICLE_REPORTED_CLASSIFICATION_CODE,
                "object": {"kind": "literal", "value": "70"},
                "evidence": [{"source_id": "urn:other", "locator": "https://example.org"}],
            },
        ),
        _event(5, "AssertionSuperseded", {"assertion_id": "old"}),
    ]
    monkeypatch.setattr(
        audit, "EventLog", lambda path: SimpleNamespace(iter_all=lambda: iter(events))
    )
    monkeypatch.setattr(
        audit,
        "read_reference_snapshot",
        lambda root, source: SimpleNamespace(
            info=SimpleNamespace(id=source, content_sha256="hash")
        ),
    )
    monkeypatch.setattr(audit, "MemoryReferenceReadModel", lambda snapshots: object())
    monkeypatch.setattr(
        audit,
        "vehicle_reference_enrichment",
        lambda assertions, lookup: {
            "classifications": [
                {
                    "status": "resolved",
                    "scheme_id": audit.AIS_SCHEME_ID,
                    "concepts": [{"concept_id": "concept-70"}],
                    "model_candidates": [],
                }
            ],
            "model_candidates": [],
            "asserted_models": [],
        },
    )

    report = audit.audit(tmp_path / "events.jsonl", tmp_path)

    assert report["event_log"]["checkpoint_sequence"] == 5
    assert report["identity"]["entity_ids_with_multiple_identity_event_sources"] == 1
    assert report["identity"]["matched_events_by_evidence"] == {"authoritative_identifier": 1}
    assert report["ais"]["active_assertions"] == 1
    assert report["ais"]["assertions_with_source_locator"] == 0
    assert report["ais"]["case_code_70"]["source_evidence_with_locator"] is False
    assert report["ais"]["case_location_at_same_time"] is None
