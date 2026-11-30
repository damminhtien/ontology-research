"""Independent ITU Table 51 gold-set and production-mapping evaluation tests."""

from __future__ import annotations

from collections.abc import Iterable

from foundry.events import EVENT_TYPE_ASSERTION_MADE, SemanticEvent, make_event
from foundry.provenance import normalize_source_id
from foundry.reference import ReferenceSnapshot, ReferenceSnapshotInfo
from foundry.reference_contracts import ReferenceConcept, ReferenceLabel
from foundry.reference_query import MemoryReferenceReadModel
from foundry.reference_sources.ais_types import (
    AIS_GROUP_SCHEME_ID,
    AIS_SCHEME_ID,
    ITU_LICENSE_ID,
    ITU_LICENSE_URL,
    ITU_SOURCE_ID,
    ITU_SOURCE_VERSION,
)
from foundry.vehicle_enrichment import VEHICLE_REPORTED_CLASSIFICATION_CODE
from tools import evaluate_vehicle_reference_gold as evaluation

OPENWATERS_SOURCE_ID = normalize_source_id("openwaters-vessels-vn-scs")


def _snapshot() -> ReferenceSnapshot:
    labels = {
        "70": ("Cargo ships", "Cargo ships, all ships of this type"),
        "80": ("Tanker(s)", "Tanker(s), all ships of this type"),
    }
    concepts = tuple(
        ReferenceConcept(
            source_record_key=f"itu-r-m1371:table-51:{code}",
            source_id=ITU_SOURCE_ID,
            source_version=ITU_SOURCE_VERSION,
            license_id=ITU_LICENSE_ID,
            license_url=ITU_LICENSE_URL,
            retrieved_at="2026-11-30T00:00:00Z",
            concept_id=f"{AIS_SCHEME_ID}#{code}",
            scheme_id=AIS_SCHEME_ID,
            code=code,
            labels=(ReferenceLabel("en", label),),
            broader_ids=(f"{AIS_GROUP_SCHEME_ID}#{evaluation._slug(category)}",),
        )
        for code, (category, label) in labels.items()
    )
    info = ReferenceSnapshotInfo(
        id="test-itu-snapshot",
        created_at="2026-11-30T00:00:00Z",
        source_id=ITU_SOURCE_ID,
        source_version=ITU_SOURCE_VERSION,
        license_id=ITU_LICENSE_ID,
        license_url=ITU_LICENSE_URL,
        paths={},
        rows={"concepts": len(concepts), "entities": 0, "assertions": 0},
        content_sha256="0" * 64,
    )
    return ReferenceSnapshot(info, concepts, (), ())


def _event(code: str, *, scheme_id: str = AIS_SCHEME_ID, locator: bool = True) -> SemanticEvent:
    evidence = {
        "source_id": OPENWATERS_SOURCE_ID,
        "reported_classifications": [{"field": "ship_type", "scheme_id": scheme_id, "code": code}],
    }
    if locator:
        evidence["locator"] = "https://ais.example/vessels/record/1"
    return make_event(
        EVENT_TYPE_ASSERTION_MADE,
        {
            "predicate_iri": VEHICLE_REPORTED_CLASSIFICATION_CODE,
            "object": {"kind": "literal", "value": code},
            "source_ids": [OPENWATERS_SOURCE_ID],
            "evidence": [evidence],
            "status": "asserted",
        },
    )


def test_pinned_itu_gold_set_covers_table_51_codes_01_to_99():
    gold = evaluation.read_gold_labels()

    assert tuple(sorted(gold)) == evaluation.TABLE_51_CODES
    assert gold["70"].label == "Cargo ships, all ships of this type"
    assert gold["80"].label == "Tanker(s), all ships of this type"


def test_gold_evaluation_checks_mapping_signal_and_evidence_provenance():
    gold = {
        "70": evaluation.GoldLabel("70", "Cargo ships", "Cargo ships, all ships of this type"),
        "80": evaluation.GoldLabel("80", "Tanker(s)", "Tanker(s), all ships of this type"),
    }
    query = MemoryReferenceReadModel([_snapshot()])
    events: Iterable[SemanticEvent] = (
        _event("70", locator=True),
        _event("80", scheme_id="urn:other:ais", locator=False),
    )

    report = evaluation.evaluate_gold_set(events=events, query=query, gold=gold)

    assert report["population"]["assertions"] == 2
    assert report["reference_taxonomy"]["exact_code_to_concept_matches"] == 2
    assert report["reported_code_mapping"]["correct_assertions"] == 1
    assert report["reported_code_mapping"]["accuracy"] == 0.5
    assert report["reported_code_mapping"]["signal_consistent_assertions"] == 1
    assert report["provenance"]["complete_assertions"] == 1
    assert report["provenance"]["coverage"] == 0.5
