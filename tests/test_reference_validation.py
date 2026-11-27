"""Pre-publication validation of source provenance and review-only mappings."""

from __future__ import annotations

from dataclasses import replace

import pytest

from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
    ReferenceSnapshot,
    ReferenceSnapshotInfo,
)
from foundry.reference_resolution import (
    propose_reference_concept_crosswalks,
    propose_vehicle_model_crosswalks,
)
from foundry.reference_validation import (
    ReferenceValidationError,
    validate_reference_snapshot_batch,
)

AT = "2026-11-24T00:00:00Z"
LICENSE_ID = "CC0-1.0"
LICENSE_URL = "https://creativecommons.org/publicdomain/zero/1.0/"
ICAO_ID = normalize_source_id("icao-doc8643")
WIKIDATA_ID = normalize_source_id("wikidata")
WIKIDATA_SCHEME = "https://www.wikidata.org/"


def _concept() -> ReferenceConcept:
    return ReferenceConcept(
        source_record_key=stable_source_record_key(ICAO_ID, "designator:A320"),
        source_id=ICAO_ID,
        source_version="icao-v1",
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        retrieved_at=AT,
        concept_id="urn:icao:designator:A320",
        scheme_id="urn:icao:aircraft-type-designator",
        code="A320",
        labels=(ReferenceLabel("en", "Airbus A320"),),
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
        external_ids=(ReferenceIdentifier(WIKIDATA_SCHEME, "Q100"),),
        names=(ReferenceLabel("en", "Airbus A320"),),
    )


def _target_concept() -> ReferenceConcept:
    return ReferenceConcept(
        source_record_key=stable_source_record_key(WIKIDATA_ID, "ship-type:Q100"),
        source_id=WIKIDATA_ID,
        source_version="wikidata-v1",
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        retrieved_at=AT,
        concept_id="urn:wikidata:ship-type:Q100",
        scheme_id="urn:wikidata:ship-type",
        code="Q100",
        labels=(ReferenceLabel("en", "Airbus A320"),),
    )


def _snapshot(records) -> ReferenceSnapshot:
    records = tuple(records)
    if not records:
        raise ValueError("test snapshots require at least one record")
    first = records[0]
    concepts = tuple(record for record in records if isinstance(record, ReferenceConcept))
    entities = tuple(record for record in records if isinstance(record, ReferenceEntity))
    assertions = tuple(record for record in records if isinstance(record, ReferenceAssertion))
    info = ReferenceSnapshotInfo(
        id=f"snapshot-{first.source_id.rsplit(':', 1)[-1]}",
        created_at=AT,
        source_id=first.source_id,
        source_version=first.source_version,
        license_id=first.license_id,
        license_url=first.license_url,
        paths={},
        rows={"concepts": len(concepts), "entities": len(entities), "assertions": len(assertions)},
        content_sha256="0" * 64,
    )
    return ReferenceSnapshot(info, concepts, entities, assertions)


def _candidate_assertions():
    return propose_vehicle_model_crosswalks([_concept()], [_model()])[0].to_assertions()


def _concept_candidate_assertions():
    candidate = propose_reference_concept_crosswalks([_concept()], [_target_concept()])[0]
    return candidate.to_assertions()


def test_valid_candidate_links_require_both_current_source_records():
    snapshots = [
        _snapshot([_concept()]),
        _snapshot([_model()]),
        _snapshot(_candidate_assertions()),
    ]

    validate_reference_snapshot_batch(snapshots)


def test_valid_concept_crosswalk_links_both_current_scheme_records():
    snapshots = [
        _snapshot([_concept()]),
        _snapshot([_target_concept()]),
        _snapshot(_concept_candidate_assertions()),
    ]

    validate_reference_snapshot_batch(snapshots)


def test_missing_assertion_evidence_locator_blocks_publication():
    assertion = ReferenceAssertion(
        source_record_key=stable_source_record_key(WIKIDATA_ID, "length:Q100"),
        source_id=WIKIDATA_ID,
        source_version="wikidata-v1",
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        retrieved_at=AT,
        subject="https://www.wikidata.org/entity/Q100",
        predicate="https://example.org/vehicle#length",
        object_kind="literal",
        literal_value="37.57",
        datatype_iri="http://www.w3.org/2001/XMLSchema#decimal",
    )

    with pytest.raises(ReferenceValidationError, match="no evidence locator"):
        validate_reference_snapshot_batch([_snapshot([assertion])])


def test_crosswalk_without_its_target_reference_blocks_publication():
    with pytest.raises(ReferenceValidationError, match="unknown target concept or model"):
        validate_reference_snapshot_batch(
            [_snapshot([_concept()]), _snapshot(_candidate_assertions())]
        )


def test_crosswalk_cannot_be_promoted_as_accepted_mapping():
    assertions = list(_candidate_assertions())
    status_index = next(
        index for index, row in enumerate(assertions) if row.predicate.endswith("matchStatus")
    )
    assertions[status_index] = replace(assertions[status_index], literal_value="accepted")

    with pytest.raises(ReferenceValidationError, match="candidate-only"):
        validate_reference_snapshot_batch(
            [_snapshot([_concept()]), _snapshot([_model()]), _snapshot(assertions)]
        )


def test_crosswalk_status_must_belong_to_a_typed_crosswalk():
    assertions = [row for row in _candidate_assertions() if not row.predicate.endswith("#type")]

    with pytest.raises(ReferenceValidationError, match="not attached to a typed crosswalk"):
        validate_reference_snapshot_batch(
            [_snapshot([_concept()]), _snapshot([_model()]), _snapshot(assertions)]
        )
