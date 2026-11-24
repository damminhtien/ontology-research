"""PostgreSQL projection checks for vehicle reference snapshots."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from foundry.postgres import PostgresDatabase
from foundry.postgres_reference import PostgresVehicleReferenceReadModel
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
    resolution_info = write_reference_snapshot(
        [assertion for candidate in crosswalks for assertion in candidate.to_assertions()],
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
    assert query.vehicle_crosswalks(status="candidate").total == 1
    assert any(
        item["record_type"] == "crosswalk" for item in query.vehicle_model_evidence("Q900").items
    )
