"""Tests for conservative ontology-scoped candidate mining."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from foundry.events import SemanticEvent
from foundry.linking_rules import (
    RULES,
    candidate_fingerprint,
    event_records,
    mine_candidates,
    reference_records,
)
from foundry.namespaces import CORE_LOCATED_AT
from foundry.provenance import stable_source_record_key
from foundry.reference import ReferenceEntity, ReferenceLabel


def record(identifier, **fields):
    return {
        "record_id_hash": identifier,
        "entity_type": "Platform",
        "kind": "Platform",
        "source_id": "source-a",
        "evidence_locator": "source:record",
        **fields,
    }


@pytest.mark.parametrize("rule", RULES, ids=lambda rule: rule.rule_id)
def test_each_rule_produces_only_review_candidates(rule):
    kind = next(iter(sorted(rule.kinds)), "Platform")
    fields = dict.fromkeys(rule.fields, "example")
    fields.update(entity_type=kind, kind=kind)
    if rule.identifier_policy != "any":
        fields["identifier_scheme"] = (
            "icao24" if rule.identifier_policy == "authoritative" else "ais-mmsi"
        )
    result = mine_candidates([record("a", **fields), record("b", **fields)])
    candidate = result["candidates"][0]
    assert rule.rule_id in candidate["rule_ids"]
    assert candidate["decision"] == "REVIEW"
    assert result["rules"][rule.rule_id]["candidate_pairs"] == 1


def test_type_source_scheme_and_concept_boundaries():
    records = [
        record(
            "a", name="Shared", record_id="1", identifier_scheme="wikidata", identifier_value="42"
        ),
        record(
            "b",
            name="Shared",
            record_id="1",
            identifier_scheme="icao24",
            identifier_value="42",
            source_id="source-b",
        ),
        record("c", name="Shared", record_id="1", entity_type="Organization", kind="Organization"),
        record(
            "d",
            name="Shared",
            entity_type="Concept",
            kind="Concept",
            scheme_id="one",
            code="80",
            name_language="en",
        ),
        record(
            "e",
            name="Shared",
            entity_type="Concept",
            kind="Concept",
            scheme_id="two",
            code="80",
            name_language="en",
        ),
        record("f", name="Shared", entity_type="Platform", kind="Aircraft"),
        record("g", name="Shared", entity_type="Platform", kind="Vessel"),
    ]
    result = mine_candidates(records)
    pairs = {(p["left_record"], p["right_record"]): p["rule_ids"] for p in result["candidates"]}
    assert pairs[("a", "b")] == ["LR04"]
    assert ("a", "c") not in pairs
    assert pairs[("d", "e")] == ["LR22"]
    assert ("f", "g") not in pairs


def test_equipment_reference_kinds_enter_review_lane_without_auto_merge():
    def entity(source_id: str) -> ReferenceEntity:
        return ReferenceEntity(
            source_record_key=stable_source_record_key(source_id, "model:scout"),
            source_id=source_id,
            source_version="test-v1",
            license_id="NOASSERTION",
            license_url=None,
            retrieved_at="2026-12-09T00:00:00Z",
            entity_kind="equipment_model",
            names=(ReferenceLabel("en", "Scout"),),
        )

    snapshots = [
        SimpleNamespace(
            info=SimpleNamespace(id=f"snapshot-{source_id}"),
            concepts=(),
            entities=(entity(source_id),),
        )
        for source_id in ("urn:source:one", "urn:source:two")
    ]

    records = reference_records(snapshots)
    result = mine_candidates(records)

    assert {record["kind"] for record in records} == {"ProductModel"}
    assert result["unique_candidate_pairs"] == 1
    assert result["candidates"][0]["decision"] == "REVIEW"


def test_block_limits_and_deterministic_cooccurrences():
    records = [record(str(i), name="same", country="VN") for i in range(3)]
    skipped = mine_candidates(records, max_block_size=2)
    assert skipped["unique_candidate_pairs"] == 0
    assert skipped["rules"]["LR04"]["omitted_pairs_before_deduplication"] == 3
    result = mine_candidates(records)
    assert {
        tuple(p["rule_ids"]): p["support_pairs"] for p in result["cooccurring_rule_patterns"]
    } == {("LR04", "LR05"): 3}
    assert candidate_fingerprint(result["candidates"]) == candidate_fingerprint(
        mine_candidates(list(reversed(records)))["candidates"]
    )
    with pytest.raises(ValueError, match="pair limit"):
        mine_candidates(records, max_pairs=2)
    with pytest.raises(ValueError, match="duplicate"):
        mine_candidates([records[0], records[0]])


def test_historical_entity_id_counts_do_not_claim_merge():
    records = [
        record("a", name="same", recorded_entity_id="entity-1"),
        record("b", name="same", recorded_entity_id="entity-1"),
        record("c", name="same", recorded_entity_id="entity-2"),
        record("d", name="same"),
    ]
    result = mine_candidates(records)
    assert result["pairs_with_same_recorded_entity_id"] == 1
    assert result["pairs_with_distinct_recorded_entity_ids"] == 2
    assert result["pairs_with_missing_recorded_entity_id"] == 3
    assert all(pair["decision"] == "REVIEW" for pair in result["candidates"])


def test_event_mapping_uses_only_source_reported_vessel_evidence():
    event = SemanticEvent(
        event_id="observation-1",
        event_type="AssertionMade",
        schema_version=1,
        occurred_at="2026-01-01T00:00:00Z",
        payload={
            "predicate_iri": CORE_LOCATED_AT,
            "subject_id": "entity-1",
            "valid_from": "2025-01-01T00:00:00Z",
            "evidence": [
                {
                    "source_id": "urn:source:openwaters-vessels-vn-scs",
                    "locator": "row-1",
                    "reported_identity": {"reported_name": "Example", "mmsi": "123"},
                }
            ],
        },
    )
    mapped = event_records([event])
    assert len(mapped) == 1
    assert mapped[0]["name"] == "Example"
    assert mapped[0]["observed_at"] == "2025-01-01T00:00:00Z"
    assert mapped[0]["recorded_entity_id"] == "entity-1"
    assert mapped[0]["record_ref"] == "event:observation-1"
    assert (
        event_records([replace(event, payload={**event.payload, "predicate_iri": "other"})]) == []
    )
