"""PostgreSQL projection checks for vehicle reference snapshots."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from foundry.postgres import PostgresDatabase
from foundry.postgres_reference import PostgresVehicleReferenceReadModel, _record_fingerprint
from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.query_service import QueryService
from foundry.readmodel import ReadModel
from foundry.reference import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
    ReferenceRelation,
    read_reference_snapshot,
    write_reference_snapshot,
)
from foundry.reference_resolution import propose_vehicle_model_crosswalks

SOURCE_ID = normalize_source_id("reference-postgres-readmodel-test")
MODEL_SOURCE_ID = normalize_source_id("reference-postgres-model-test")
SCHEME_ID = "urn:test:vehicle-reference-scheme"
WIKIDATA_SCHEME = "https://www.wikidata.org/"
VEHICLE_NS = "https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#"
AT = "2026-11-24T00:00:00Z"


def test_reference_record_fingerprint_ignores_retrieval_metadata():
    record = ReferenceEntity(
        source_record_key=stable_source_record_key(MODEL_SOURCE_ID, "model:Q999"),
        source_id=MODEL_SOURCE_ID,
        source_version="test-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at=AT,
        entity_kind="vehicle_model",
        names=(ReferenceLabel("en", "Example Model"),),
    )

    refreshed = replace(record, retrieved_at="2026-11-25T00:00:00Z", source_version="test-v2")
    renamed = replace(record, names=(ReferenceLabel("en", "Changed Model"),))

    assert _record_fingerprint(refreshed) == _record_fingerprint(record)
    assert _record_fingerprint(renamed) != _record_fingerprint(record)


@pytest.fixture()
def reference_read_model(tmp_path: Path):
    """Use the explicitly configured isolated PostgreSQL integration database."""
    dsn = os.environ.get("FOUNDRY_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("set FOUNDRY_TEST_DATABASE_URL to run PostgreSQL integration tests")
    database = PostgresDatabase(dsn)
    database.migrate()
    concept = ReferenceConcept(
        source_record_key=stable_source_record_key(SOURCE_ID, "type:A320"),
        source_id=SOURCE_ID,
        source_version="test-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at=AT,
        concept_id="urn:test:concept:A320",
        scheme_id=SCHEME_ID,
        code="A320",
        labels=(ReferenceLabel("en", "Airbus A320"),),
    )
    model = ReferenceEntity(
        source_record_key=stable_source_record_key(MODEL_SOURCE_ID, "model:Q900"),
        source_id=MODEL_SOURCE_ID,
        source_version="test-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at=AT,
        entity_kind="vehicle_model",
        external_ids=(ReferenceIdentifier(WIKIDATA_SCHEME, "Q900"),),
        names=(ReferenceLabel("en", "Airbus A320"),),
    )
    variant = ReferenceEntity(
        source_record_key=stable_source_record_key(MODEL_SOURCE_ID, "model:Q901"),
        source_id=MODEL_SOURCE_ID,
        source_version="test-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at=AT,
        entity_kind="vehicle_model",
        external_ids=(ReferenceIdentifier(WIKIDATA_SCHEME, "Q901"),),
        names=(ReferenceLabel("en", "Airbus A320-214"),),
        relations=(
            ReferenceRelation(
                f"{VEHICLE_NS}variantOf",
                "https://www.wikidata.org/entity/Q900",
            ),
        ),
    )
    specification_id = "urn:test:specification:Q900:length"
    specifications = (
        ReferenceAssertion(
            source_record_key=stable_source_record_key(SOURCE_ID, "spec-link:Q900:length"),
            source_id=SOURCE_ID,
            source_version="test-v1",
            license_id="CC0-1.0",
            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            retrieved_at=AT,
            subject="https://www.wikidata.org/entity/Q900",
            predicate=f"{VEHICLE_NS}hasSpecification",
            object_kind="entity",
            object_id=specification_id,
        ),
        ReferenceAssertion(
            source_record_key=stable_source_record_key(SOURCE_ID, "spec-value:Q900:length"),
            source_id=SOURCE_ID,
            source_version="test-v1",
            license_id="CC0-1.0",
            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            retrieved_at=AT,
            subject=specification_id,
            predicate=f"{VEHICLE_NS}specificationValue",
            object_kind="literal",
            literal_value="37.57",
            datatype_iri="http://www.w3.org/2001/XMLSchema#decimal",
            evidence_locator="Q900$length",
        ),
    )
    concept_info = write_reference_snapshot([concept, *specifications], root=tmp_path)
    model_info = write_reference_snapshot([model, variant], root=tmp_path)
    snapshots = (
        read_reference_snapshot(tmp_path, SOURCE_ID, concept_info.id),
        read_reference_snapshot(tmp_path, MODEL_SOURCE_ID, model_info.id),
    )
    crosswalks = propose_vehicle_model_crosswalks([concept], [model])
    crosswalk_assertions = [
        assertion for candidate in crosswalks for assertion in candidate.to_assertions()
    ]
    status_assertion = next(
        assertion
        for assertion in crosswalk_assertions
        if assertion.predicate.endswith("#matchStatus")
    )
    crosswalk_assertions.append(
        replace(
            status_assertion,
            source_record_key=stable_source_record_key(
                status_assertion.source_id, "duplicate-match-status"
            ),
            evidence_locator="duplicate-review-evidence",
        )
    )
    resolution_info = write_reference_snapshot(
        crosswalk_assertions,
        root=tmp_path,
    )
    resolution_snapshot = read_reference_snapshot(
        tmp_path, "vehicle-reference-resolution", resolution_info.id
    )
    adapter = PostgresVehicleReferenceReadModel(database)
    try:
        yield adapter, QueryService(ReadModel(), adapter), snapshots, resolution_snapshot
    finally:
        for source_id in (
            SOURCE_ID,
            MODEL_SOURCE_ID,
            normalize_source_id("vehicle-reference-resolution"),
        ):
            with database.transaction() as connection:
                connection.execute(
                    "DELETE FROM reference_source_records WHERE source_id = %s", (source_id,)
                )
                connection.execute(
                    "DELETE FROM reference_snapshot_state WHERE source_id = %s", (source_id,)
                )


def test_postgres_reference_projection_is_atomic_and_idempotent(reference_read_model):
    adapter, query, snapshots, resolution = reference_read_model

    with adapter.database.connection() as connection:
        statistics = connection.execute(
            """SELECT 1 FROM pg_statistic_ext
               WHERE stxname = 'reference_assertions_predicate_status_mcv'
                 AND stxrelid = 'public.reference_assertions'::regclass"""
        ).fetchone()
    assert statistics is not None

    for snapshot in snapshots:
        assert adapter.replace_snapshot(snapshot) is True
        assert adapter.replace_snapshot(snapshot) is False
    assert adapter.replace_snapshot(resolution) is True
    assert adapter.replace_snapshot(resolution) is False
    assert query.vehicle_types(scheme_id=SCHEME_ID, code="A320").total == 1
    assert query.vehicle_model("Q900")["names"][0]["value"] == "Airbus A320"
    assert query.vehicle_model_variants("Q900").items[0]["entity_id"] == (
        "https://www.wikidata.org/entity/Q901"
    )
    assert query.vehicle_model_specifications("Q900").items[0]["object"]["value"] == "37.57"
    assert query.vehicle_identifier(SCHEME_ID, "A320")["crosswalks"][0]["match_status"] == (
        "candidate"
    )
    candidate_page = query.vehicle_crosswalks(status="candidate")
    assert candidate_page.total == 1
    assert len(candidate_page.items) == 1
    evidence_first = query.vehicle_model_evidence("Q900", limit=2, offset=0)
    evidence_second = query.vehicle_model_evidence("Q900", limit=2, offset=2)
    assert evidence_first.total == evidence_second.total
    assert evidence_first.has_more
    assert evidence_first.items + evidence_second.items
    assert any(
        item["record_type"] == "crosswalk" for item in evidence_first.items + evidence_second.items
    )

    model_snapshot = snapshots[1]
    refreshed_snapshot = replace(
        model_snapshot,
        info=replace(
            model_snapshot.info,
            id=f"{model_snapshot.info.id}-metadata-refresh",
            source_version="test-v2",
            content_sha256="a" * 64,
        ),
        entities=tuple(
            replace(
                row,
                source_version="test-v2",
                retrieved_at="2026-11-25T00:00:00Z",
            )
            for row in model_snapshot.entities
        ),
    )
    entity_key = model_snapshot.entities[0].source_record_key
    with adapter.database.connection() as connection:
        before_fingerprint = connection.execute(
            """SELECT xmin::text FROM reference_entities
               WHERE source_id = %s AND source_record_key = %s""",
            (MODEL_SOURCE_ID, entity_key),
        ).fetchone()[0]
    assert adapter.replace_snapshot(refreshed_snapshot) is True
    with adapter.database.connection() as connection:
        after_fingerprint = connection.execute(
            """SELECT xmin::text FROM reference_entities
               WHERE source_id = %s AND source_record_key = %s""",
            (MODEL_SOURCE_ID, entity_key),
        ).fetchone()[0]
    assert after_fingerprint == before_fingerprint
