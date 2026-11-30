"""Vehicle reference QueryService lookups over offline source snapshots."""

from __future__ import annotations

from pathlib import Path

import pytest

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
from foundry.reference_query import MemoryReferenceReadModel
from foundry.reference_resolution import (
    propose_reference_concept_crosswalks,
    propose_vehicle_model_crosswalks,
)
from foundry.reference_sources.icao_doc8643 import ICAO_SCHEME_ID

WIKIDATA = normalize_source_id("wikidata")
ICAO = normalize_source_id("icao-doc8643")
ICAO_SCHEME = ICAO_SCHEME_ID
WIKIDATA_SCHEME = "https://www.wikidata.org/"
VEHICLE_NS = "https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#"
XSD_DECIMAL = "http://www.w3.org/2001/XMLSchema#decimal"
AT = "2026-11-24T00:00:00Z"


def _concept() -> ReferenceConcept:
    return ReferenceConcept(
        source_record_key=stable_source_record_key(ICAO, "designator:A320"),
        source_id=ICAO,
        source_version="icao-v1",
        license_id="NOASSERTION",
        license_url=None,
        retrieved_at=AT,
        concept_id="urn:icao:designator:A320",
        scheme_id=ICAO_SCHEME,
        code="A320",
        labels=(ReferenceLabel("en", "Airbus A320"),),
    )


def _model(qid: str, name: str, relations: tuple[ReferenceRelation, ...] = ()) -> ReferenceEntity:
    return ReferenceEntity(
        source_record_key=stable_source_record_key(WIKIDATA, f"aircraft-model:{qid}"),
        source_id=WIKIDATA,
        source_version="wikidata-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at=AT,
        entity_kind="vehicle_model",
        external_ids=(ReferenceIdentifier(WIKIDATA_SCHEME, qid),),
        names=(ReferenceLabel("en", name),),
        relations=relations,
    )


def _design_class(qid: str, name: str) -> ReferenceEntity:
    return ReferenceEntity(
        source_record_key=stable_source_record_key(WIKIDATA, f"ship-design-class:{qid}"),
        source_id=WIKIDATA,
        source_version="wikidata-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at=AT,
        entity_kind="design_class",
        external_ids=(ReferenceIdentifier(WIKIDATA_SCHEME, qid),),
        names=(ReferenceLabel("en", name),),
    )


def _fixture_query_service(tmp_path: Path) -> QueryService:
    concept = _concept()
    model = _model("Q100", "Airbus A320")
    variant = _model(
        "Q101",
        "Airbus A320-214",
        (ReferenceRelation(f"{VEHICLE_NS}variantOf", "Q100"),),
    )
    design_class = _design_class("Q1061474", "Invincible class")
    specification_id = "urn:vehicle:specification:a320-length"
    design_class_specification_id = "urn:vehicle:specification:invincible-class-length"
    assertions = (
        ReferenceAssertion(
            source_record_key=stable_source_record_key(WIKIDATA, "spec-link:Q100:length"),
            source_id=WIKIDATA,
            source_version="wikidata-v1",
            license_id="CC0-1.0",
            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            retrieved_at=AT,
            subject="https://www.wikidata.org/entity/Q100",
            predicate=f"{VEHICLE_NS}hasSpecification",
            object_kind="entity",
            object_id=specification_id,
        ),
        ReferenceAssertion(
            source_record_key=stable_source_record_key(WIKIDATA, "spec-value:Q100:length"),
            source_id=WIKIDATA,
            source_version="wikidata-v1",
            license_id="CC0-1.0",
            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            retrieved_at=AT,
            subject=specification_id,
            predicate=f"{VEHICLE_NS}specificationValue",
            object_kind="literal",
            literal_value="37.57",
            datatype_iri=XSD_DECIMAL,
            evidence_locator="Q100$statement-length",
        ),
        ReferenceAssertion(
            source_record_key=stable_source_record_key(WIKIDATA, "spec-link:Q1061474:length"),
            source_id=WIKIDATA,
            source_version="wikidata-v1",
            license_id="CC0-1.0",
            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            retrieved_at=AT,
            subject="https://www.wikidata.org/entity/Q1061474",
            predicate=f"{VEHICLE_NS}hasSpecification",
            object_kind="entity",
            object_id=design_class_specification_id,
        ),
        ReferenceAssertion(
            source_record_key=stable_source_record_key(WIKIDATA, "spec-value:Q1061474:length"),
            source_id=WIKIDATA,
            source_version="wikidata-v1",
            license_id="CC0-1.0",
            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            retrieved_at=AT,
            subject=design_class_specification_id,
            predicate=f"{VEHICLE_NS}specificationValue",
            object_kind="literal",
            literal_value="210",
            datatype_iri=XSD_DECIMAL,
            evidence_locator="Q1061474$statement-length",
        ),
    )
    source_info = write_reference_snapshot([concept], root=tmp_path)
    target_info = write_reference_snapshot(
        [model, variant, design_class, *assertions], root=tmp_path
    )
    crosswalks = propose_vehicle_model_crosswalks([concept], [model])
    resolution_info = write_reference_snapshot(
        [assertion for candidate in crosswalks for assertion in candidate.to_assertions()],
        root=tmp_path,
    )
    snapshots = (
        read_reference_snapshot(tmp_path, ICAO, source_info.id),
        read_reference_snapshot(tmp_path, WIKIDATA, target_info.id),
        read_reference_snapshot(tmp_path, "vehicle-reference-resolution", resolution_info.id),
    )
    return QueryService(ReadModel(), MemoryReferenceReadModel(snapshots))


def test_reference_queries_preserve_scheme_model_variant_spec_and_crosswalk(tmp_path: Path):
    query = _fixture_query_service(tmp_path)

    types = query.vehicle_types(scheme_id=ICAO_SCHEME, code="A320")
    model = query.vehicle_model("Q100")
    variants = query.vehicle_model_variants("Q100")
    specifications = query.vehicle_model_specifications("Q100")
    identifier = query.vehicle_identifier(ICAO_SCHEME, "A320")
    evidence = query.vehicle_model_evidence("Q100")
    crosswalks = query.vehicle_crosswalks(status="candidate")

    assert types.total == 1
    assert types.items[0]["concept_id"] == "urn:icao:designator:A320"
    assert model is not None and model["entity_id"] == "https://www.wikidata.org/entity/Q100"
    assert [item["entity_id"] for item in variants.items] == [
        "https://www.wikidata.org/entity/Q101"
    ]
    assert specifications.total == 1
    assert specifications.items[0]["object"]["value"] == "37.57"
    assert identifier["concepts"][0]["code"] == "A320"
    assert identifier["crosswalks"][0]["match_status"] == "candidate"
    assert any(item["record_type"] == "crosswalk" for item in evidence.items)
    assert crosswalks.total == 1


def test_memory_reference_queries_reuse_prebuilt_indexes(tmp_path: Path, monkeypatch):
    query = _fixture_query_service(tmp_path)
    adapter = query._reference_adapter
    assert isinstance(adapter, MemoryReferenceReadModel)
    model_index = adapter._models_by_id_index
    concept_index = adapter._concepts_by_scheme_code

    def fail_rebuild():
        pytest.fail("a read query rebuilt the snapshot indexes")

    monkeypatch.setattr(adapter, "_rebuild_indexes", fail_rebuild)

    assert query.vehicle_model("Q100") is not None
    assert query.vehicle_types(scheme_id=ICAO_SCHEME, code="A320").total == 1
    assert query.vehicle_crosswalks(status="candidate").total == 1
    assert adapter._models_by_id_index is model_index
    assert adapter._concepts_by_scheme_code is concept_index


def test_reference_queries_validate_exact_scheme_and_bounded_pages(tmp_path: Path):
    query = _fixture_query_service(tmp_path)

    assert query.vehicle_types(scheme_id="urn:wrong:scheme", code="A320").total == 0
    assert query.vehicle_identifier("urn:wrong:scheme", "A320")["concepts"] == []
    assert query.vehicle_types(scheme_id=ICAO_SCHEME, code="A320", limit=1).has_more is False


def test_design_class_specifications_use_the_shared_reference_query(tmp_path: Path):
    query = _fixture_query_service(tmp_path)

    specifications = query.vehicle_reference_specifications("Q1061474")

    assert specifications.total == 1
    assert specifications.items[0]["object"]["value"] == "210"
    assert specifications.items[0]["subject"] == (
        "urn:vehicle:specification:invincible-class-length"
    )


def test_classification_concept_crosswalk_is_queryable_as_review_candidate(tmp_path: Path):
    source_id = normalize_source_id("itu-r-m1371")
    source = ReferenceConcept(
        source_record_key=stable_source_record_key(source_id, "ship-type:76"),
        source_id=source_id,
        source_version="itu-test-v1",
        license_id="NOASSERTION",
        license_url=None,
        retrieved_at=AT,
        concept_id="urn:ais:ship-type:76",
        scheme_id="urn:ais:ship-type",
        code="76",
        labels=(ReferenceLabel("en", "Cargo ship, container ship"),),
    )
    target = ReferenceConcept(
        source_record_key=stable_source_record_key(WIKIDATA, "ship-type:Q17210"),
        source_id=WIKIDATA,
        source_version="wikidata-v1",
        license_id="CC0-1.0",
        license_url="https://creativecommons.org/publicdomain/zero/1.0/",
        retrieved_at=AT,
        concept_id="urn:wikidata:ship-type:Q17210",
        scheme_id="urn:wikidata:ship-type",
        code="Q17210",
        labels=(ReferenceLabel("en", "container ship"),),
    )
    source_info = write_reference_snapshot([source], root=tmp_path)
    target_info = write_reference_snapshot([target], root=tmp_path)
    candidates = propose_reference_concept_crosswalks([source], [target])
    resolution_info = write_reference_snapshot(
        [assertion for candidate in candidates for assertion in candidate.to_assertions()],
        root=tmp_path,
    )
    query = QueryService(
        ReadModel(),
        MemoryReferenceReadModel(
            [
                read_reference_snapshot(tmp_path, source_id, source_info.id),
                read_reference_snapshot(tmp_path, WIKIDATA, target_info.id),
                read_reference_snapshot(
                    tmp_path, "vehicle-reference-resolution", resolution_info.id
                ),
            ]
        ),
    )

    result = query.vehicle_identifier("urn:ais:ship-type", "76")

    assert len(result["crosswalks"]) == 1
    assert result["crosswalks"][0]["target_entity"] == target.concept_id
    assert result["crosswalks"][0]["match_status"] == "candidate"
