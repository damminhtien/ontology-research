"""Offline tests for candidate-only Global Equipment entity review."""

from __future__ import annotations

from pathlib import Path

from foundry.reference import write_reference_snapshot
from foundry.reference_contracts import ReferenceEntity, ReferenceIdentifier, ReferenceLabel
from foundry.reference_resolution import propose_reference_entity_candidates
from tools.build_equipment_entity_review import build_report


def _entity(*, source_id: str, source_record_key: str, kind: str, name: str) -> ReferenceEntity:
    return ReferenceEntity(
        source_record_key=source_record_key,
        source_id=source_id,
        source_version="fixture-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at="2026-12-10T00:00:00Z",
        entity_kind=kind,
        external_ids=(ReferenceIdentifier(f"urn:scheme:{source_id}:id", source_record_key),),
        names=(ReferenceLabel("en", name),),
    )


def test_entity_candidates_keep_ambiguity_and_require_review() -> None:
    source = _entity(
        source_id="opendronelist",
        source_record_key="source-scout",
        kind="equipment_model",
        name="Scout",
    )
    targets = (
        _entity(
            source_id="wikidata",
            source_record_key="target-scout-a",
            kind="vehicle_model",
            name="Scout",
        ),
        _entity(
            source_id="wikidata",
            source_record_key="target-scout-b",
            kind="vehicle_model",
            name="Scout",
        ),
    )

    candidates = propose_reference_entity_candidates(
        [source],
        list(targets),
        source_kinds={"equipment_model"},
        target_kinds={"vehicle_model"},
        retrieved_at="2026-12-10T00:00:00Z",
    )

    assert len(candidates) == 2
    assert all(candidate.review_required for candidate in candidates)
    assert all(candidate.candidate_method == "exact_normalized_label" for candidate in candidates)
    assert all(candidate.ranking_score == 1.0 for candidate in candidates)
    assert all(candidate.evidence_locator.startswith("source-scout|") for candidate in candidates)


def test_entity_candidates_require_two_tokens_for_fuzzy_matches() -> None:
    source = _entity(
        source_id="europeana",
        source_record_key="source-falcon",
        kind="physical_asset",
        name="Historic Falcon Scout",
    )
    target = _entity(
        source_id="smithsonian-open-access",
        source_record_key="target-falcon",
        kind="physical_asset",
        name="Falcon Scout",
    )
    candidates = propose_reference_entity_candidates([source], [target])

    assert len(candidates) == 1
    assert candidates[0].candidate_method == "token_jaccard"
    assert candidates[0].ranking_score == 2 / 3

    one_token = _entity(
        source_id="smithsonian-open-access",
        source_record_key="target-single",
        kind="physical_asset",
        name="Falcon",
    )
    assert not propose_reference_entity_candidates([source], [one_token])


def test_entity_review_report_pins_snapshots_and_does_not_merge(tmp_path: Path) -> None:
    source = _entity(
        source_id="opendronelist",
        source_record_key="source-scout",
        kind="equipment_model",
        name="Scout",
    )
    target = _entity(
        source_id="wikidata",
        source_record_key="target-scout",
        kind="vehicle_model",
        name="Scout",
    )
    source_info = write_reference_snapshot((source,), root=tmp_path)
    target_info = write_reference_snapshot((target,), root=tmp_path)

    report = build_report(
        root=tmp_path,
        source_id="opendronelist",
        target_id="wikidata",
        source_snapshot=source_info.id,
        target_snapshot=target_info.id,
        source_kinds=frozenset({"equipment_model"}),
        target_kinds=frozenset({"vehicle_model"}),
        minimum_similarity=0.5,
        max_candidates=10,
    )

    assert report["candidate_count"] == 1
    assert report["returned_count"] == 1
    assert report["policy"]["canonical_merge_performed"] is False
    assert report["source"]["snapshot_id"] == source_info.id
    assert report["target"]["snapshot_id"] == target_info.id
    candidate = report["candidates"][0]
    assert candidate["match_status"] == "candidate"
    assert candidate["review_required"] is True
    assert candidate["evidence_locator"] == "source-scout|target-scout"
