"""Candidate-only crosswalk generation for vehicle reference data."""

from __future__ import annotations

import sys
from pathlib import Path

from foundry.identity import IdentityDecision
from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
    read_reference_snapshot,
    write_reference_snapshot,
)
from foundry.reference_resolution import (
    REFERENCE_RESOLUTION_SOURCE_ID,
    VEHICLE_MATCH_STATUS,
    VEHICLE_TARGET_ENTITY,
    _concept_candidate_target_indexes,
    propose_reference_concept_crosswalks,
    propose_vehicle_model_crosswalks,
)
from tools.build_reference_crosswalks import main

SOURCE_ID = normalize_source_id("icao-doc8643")
TARGET_ID = normalize_source_id("wikidata")
ICAO_SCHEME = "urn:icao:doc8643:aircraft-type-designator"
WIKIDATA_SCHEME = "https://www.wikidata.org/"
RETRIEVED_AT = "2026-11-24T00:00:00Z"


def _concept(
    code: str,
    *,
    labels: tuple[str, ...] = (),
    scheme_id: str = ICAO_SCHEME,
    source_id: str = SOURCE_ID,
) -> ReferenceConcept:
    record_id = f"designator:{code}"
    return ReferenceConcept(
        source_record_key=stable_source_record_key(source_id, record_id),
        source_id=source_id,
        source_version="test-source-v1",
        license_id="NOASSERTION",
        license_url=None,
        retrieved_at=RETRIEVED_AT,
        concept_id=f"urn:icao:doc8643:{code}",
        scheme_id=scheme_id,
        code=code,
        labels=tuple(ReferenceLabel(language="en", value=value) for value in labels),
    )


def _model(
    qid: str,
    *names: str,
    source_id: str = TARGET_ID,
) -> ReferenceEntity:
    record_id = f"aircraft-model:{qid}"
    return ReferenceEntity(
        source_record_key=stable_source_record_key(source_id, record_id),
        source_id=source_id,
        source_version="test-wikidata-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at=RETRIEVED_AT,
        entity_kind="vehicle_model",
        external_ids=(ReferenceIdentifier(WIKIDATA_SCHEME, qid),),
        names=tuple(ReferenceLabel(language="en", value=name) for name in names),
    )


def _reference_concept(
    qid: str,
    *labels: str,
    source_id: str = TARGET_ID,
    scheme_id: str = "urn:wikidata:ship-type",
) -> ReferenceConcept:
    return ReferenceConcept(
        source_record_key=stable_source_record_key(source_id, f"ship-type:{qid}"),
        source_id=source_id,
        source_version="test-wikidata-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at=RETRIEVED_AT,
        concept_id=f"urn:wikidata:ship-type:{qid}",
        scheme_id=scheme_id,
        code=qid,
        labels=tuple(ReferenceLabel(language="en", value=label) for label in labels),
    )


def _literal(assertion: ReferenceAssertion) -> str:
    assert assertion.object_kind == "literal"
    assert assertion.literal_value is not None
    return assertion.literal_value


def test_aircraft_designator_produces_candidate_not_identity_match() -> None:
    candidates = propose_vehicle_model_crosswalks(
        [_concept("A320")],
        [_model("Q18784360", "Airbus A320")],
    )

    assert len(candidates) == 1
    assert candidates[0].target_model.external_ids[0].identifier == "Q18784360"
    assert candidates[0].status == "candidate"
    assert candidates[0].resolution.decision is IdentityDecision.REVIEW
    assert candidates[0].mapping_basis == "shared model-name tokens; candidate only"


def test_same_label_and_cross_registry_identifier_stay_review_candidates() -> None:
    concept = _concept(
        "Q42",
        labels=("Airbus A320",),
        scheme_id=WIKIDATA_SCHEME,
    )
    candidates = propose_vehicle_model_crosswalks(
        [concept],
        [_model("Q42", "Airbus A320")],
    )

    assert len(candidates) == 1
    assert candidates[0].resolution.decision is IdentityDecision.REVIEW
    assert candidates[0].resolution.candidate_method in {
        "identifier_candidate",
        "alias_candidate",
    }
    assert candidates[0].status == "candidate"


def test_duplicate_model_labels_return_all_ambiguous_candidates() -> None:
    candidates = propose_vehicle_model_crosswalks(
        [_concept("X320", labels=("Airbus A320",))],
        [
            _model("Q100", "Airbus A320"),
            _model("Q101", "Airbus A320"),
        ],
    )

    assert {candidate.target_model.external_ids[0].identifier for candidate in candidates} == {
        "Q100",
        "Q101",
    }
    assert all(candidate.status == "candidate" for candidate in candidates)
    assert all(
        candidate.resolution.candidate_method == "alias_candidate" for candidate in candidates
    )


def test_unmatched_designator_stays_unresolved() -> None:
    candidates = propose_vehicle_model_crosswalks(
        [_concept("ZZZZ", labels=("Unknown aircraft model",))],
        [_model("Q18784360", "Airbus A320")],
    )

    assert candidates == ()


def test_ship_classification_crosswalk_preserves_ambiguous_concept_candidates() -> None:
    source = _concept("76", labels=("Cargo ship, container ship",), scheme_id="urn:ais:ship")
    targets = [
        _reference_concept("Q17210", "container ship"),
        _reference_concept("Q105999", "cargo ship"),
    ]

    candidates = propose_reference_concept_crosswalks([source], targets)

    assert {candidate.target_concept.code for candidate in candidates} == {"Q17210", "Q105999"}
    assert all(candidate.status == "candidate" for candidate in candidates)
    assert all(candidate.candidate_method == "token_jaccard" for candidate in candidates)
    assert all("candidate only" in candidate.mapping_basis for candidate in candidates)
    for candidate in candidates:
        target_link = next(
            assertion
            for assertion in candidate.to_assertions()
            if assertion.predicate == VEHICLE_TARGET_ENTITY
        )
        assert target_link.object_id == candidate.target_concept.concept_id
        assert target_link.object_kind == "entity"


def test_concept_crosswalk_never_matches_a_shared_code_without_label_evidence() -> None:
    source = _concept("Q42", labels=("unrelated AIS category",), scheme_id="urn:ais:ship")
    target = _reference_concept("Q42", "unrelated Wikidata type")

    assert propose_reference_concept_crosswalks([source], [target]) == ()


def test_concept_crosswalk_ignores_single_shared_generic_token() -> None:
    source = _concept("80", labels=("Tanker",), scheme_id="urn:ais:ship")
    target = _reference_concept("Q500", "liquefied gas tanker")

    assert propose_reference_concept_crosswalks([source], [target]) == ()


def test_common_single_token_does_not_expand_crosswalk_candidate_set() -> None:
    common_targets = set(range(5_000))
    exact_target = 5_000
    candidates = _concept_candidate_target_indexes(
        "en",
        "cargo vessel",
        frozenset({"cargo", "vessel"}),
        {},
        {
            ("en", "vessel"): common_targets | {exact_target},
            ("en", "cargo"): {exact_target},
        },
        {("en", "vessel")},
    )

    assert candidates == {exact_target}


def test_candidate_assertions_round_trip_idempotently(tmp_path: Path) -> None:
    candidate = propose_vehicle_model_crosswalks(
        [_concept("A320")],
        [_model("Q18784360", "Airbus A320")],
    )[0]
    assertions = candidate.to_assertions()

    first = write_reference_snapshot(assertions, root=tmp_path)
    repeated = write_reference_snapshot(assertions, root=tmp_path)
    restored = read_reference_snapshot(tmp_path, REFERENCE_RESOLUTION_SOURCE_ID, first.id)

    assert len(assertions) == 7
    assert first.id == repeated.id
    assert not repeated.created
    assert {row.source_record_key: row for row in restored.assertions} == {
        row.source_record_key: row for row in assertions
    }
    status = next(row for row in restored.assertions if row.predicate == VEHICLE_MATCH_STATUS)
    assert _literal(status) == "candidate"
    assert status.evidence_locator == (
        f"{candidate.source_identifier.source_record_key}|"
        f"{candidate.target_model.source_record_key}"
    )
    assert {qualifier.name for qualifier in status.qualifiers} == {
        "candidateScore",
        "candidateMethod",
        "reviewRequired",
    }
    assert (
        next(
            qualifier for qualifier in status.qualifiers if qualifier.name == "reviewRequired"
        ).value
        == "true"
    )


def test_cli_reads_source_snapshots_and_publishes_review_queue(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    write_reference_snapshot([_concept("A320")], root=tmp_path)
    write_reference_snapshot([_model("Q18784360", "Airbus A320")], root=tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_reference_crosswalks.py",
            "--root",
            str(tmp_path),
        ],
    )

    assert main() == 0
    output = capsys.readouterr().out
    snapshot = read_reference_snapshot(tmp_path, REFERENCE_RESOLUTION_SOURCE_ID)

    assert "Candidate crosswalks=1" in output
    assert len(snapshot.assertions) == 7


def test_cli_builds_candidate_crosswalks_between_classification_schemes(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    source = _concept("76", labels=("cargo ship",))
    target = _reference_concept("Q105999", "cargo ship")
    write_reference_snapshot([source], root=tmp_path)
    write_reference_snapshot([target], root=tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_reference_crosswalks.py",
            "--root",
            str(tmp_path),
            "--scheme-id",
            ICAO_SCHEME,
            "--target-kind",
            "concept",
            "--target-scheme-id",
            target.scheme_id,
        ],
    )

    assert main() == 0
    output = capsys.readouterr().out
    snapshot = read_reference_snapshot(tmp_path, REFERENCE_RESOLUTION_SOURCE_ID)

    assert "Candidate crosswalks=1" in output
    assert "target_kind=concept" in output
    assert len(snapshot.assertions) == 7


def test_cli_preserves_crosswalks_for_other_source_pairs(tmp_path, monkeypatch):
    openflights_id = normalize_source_id("openflights")
    source_a = _concept("A320", labels=("Airbus A320",))
    source_b = _concept(
        "OFL-76",
        labels=("cargo ship",),
        source_id=openflights_id,
        scheme_id="urn:openflights:ship-type",
    )
    model = _model("Q18784360", "Airbus A320")
    target_concept = _reference_concept("Q105999", "cargo ship", scheme_id="urn:wikidata:ship-type")
    write_reference_snapshot([source_a], root=tmp_path)
    write_reference_snapshot([source_b], root=tmp_path)
    write_reference_snapshot([model, target_concept], root=tmp_path)

    monkeypatch.setattr(
        sys,
        "argv",
        ["build_reference_crosswalks.py", "--root", str(tmp_path)],
    )
    assert main() == 0

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_reference_crosswalks.py",
            "--root",
            str(tmp_path),
            "--source-id",
            "openflights",
            "--target-kind",
            "concept",
            "--target-scheme-id",
            target_concept.scheme_id,
        ],
    )
    assert main() == 0

    snapshot = read_reference_snapshot(tmp_path, REFERENCE_RESOLUTION_SOURCE_ID)
    statuses = [row for row in snapshot.assertions if row.predicate == VEHICLE_MATCH_STATUS]
    assert len(statuses) == 2
    assert all(
        {qualifier.name for qualifier in row.qualifiers} >= {"sourceSnapshotId", "targetSnapshotId"}
        for row in statuses
    )
