"""Offline tests for source-preserving Wikidata vehicle quantities."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from foundry.provenance import stable_source_record_key
from foundry.reference import (
    WIKIDATA_LICENSE_ID,
    WIKIDATA_LICENSE_URL,
    WIKIDATA_SOURCE_ID,
    ReferenceAssertion,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
    read_reference_snapshot,
    write_reference_snapshot,
)
from foundry.reference_sources.wikidata_vehicle_specs import (
    VEHICLE_HAS_SPECIFICATION,
    VEHICLE_SPECIFICATION_VALUE,
    VehicleSpecificationBatch,
    WikidataVehicleError,
    build_vehicle_specification_url,
    collect_wikidata_vehicle_specifications,
    load_latest_wikidata_vehicle_specifications_from_raw,
    merge_vehicle_specification_batch,
    parse_vehicle_specification_page,
    select_vehicle_model_qids,
    select_vehicle_reference_qids,
)

AT = "2026-11-24T00:00:00Z"
WIKIDATA_SCHEME = "https://www.wikidata.org/"
LENGTH_UNIT = "http://www.wikidata.org/entity/Q11573"
SOURCE_VERSION = "wikidata-sparql-live"
VEHICLE_NS = "https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#"


def _snak(value: object, *, kind: str) -> dict[str, object]:
    return {"snaktype": "value", "datavalue": {"type": kind, "value": value}}


def _response() -> bytes:
    statement = {
        "id": "Q5830$abc",
        "rank": "preferred",
        "mainsnak": _snak(
            {
                "amount": "+79.8",
                "unit": LENGTH_UNIT,
                "lowerBound": "79.8",
                "upperBound": "79.8",
            },
            kind="quantity",
        ),
        "qualifiers": {
            "P518": [
                _snak(
                    {"entity-type": "item", "numeric-id": 123, "id": "Q123"},
                    kind="wikibase-entityid",
                )
            ],
            "P585": [
                _snak(
                    {
                        "time": "+2020-01-01T00:00:00Z",
                        "timezone": 0,
                        "before": 0,
                        "after": 0,
                        "precision": 11,
                        "calendarmodel": "http://www.wikidata.org/entity/Q1985727",
                    },
                    kind="time",
                )
            ],
        },
    }
    return json.dumps(
        {
            "entities": {
                "Q5830": {"claims": {"P2050": [statement]}},
                "Q100": {"claims": {}},
            }
        }
    ).encode("utf-8")


def _model(qid: str) -> ReferenceEntity:
    return _reference_entity(qid, entity_kind="vehicle_model")


def _design_class(qid: str) -> ReferenceEntity:
    return _reference_entity(qid, entity_kind="design_class")


def _reference_entity(qid: str, *, entity_kind: str) -> ReferenceEntity:
    return ReferenceEntity(
        source_record_key=stable_source_record_key(WIKIDATA_SOURCE_ID, f"{entity_kind}:{qid}"),
        source_id=WIKIDATA_SOURCE_ID,
        source_version=SOURCE_VERSION,
        license_id=WIKIDATA_LICENSE_ID,
        license_url=WIKIDATA_LICENSE_URL,
        retrieved_at=AT,
        entity_kind=entity_kind,
        external_ids=(ReferenceIdentifier(WIKIDATA_SCHEME, qid),),
        names=(ReferenceLabel("en", f"Aircraft {qid}"),),
    )


def _old_specification(qid: str, statement_id: str) -> tuple[ReferenceAssertion, ...]:
    model_id = f"https://www.wikidata.org/entity/{qid}"
    specification_id = f"urn:vehicle:specification:{qid}:old"
    shared = {
        "source_id": WIKIDATA_SOURCE_ID,
        "source_version": SOURCE_VERSION,
        "license_id": WIKIDATA_LICENSE_ID,
        "license_url": WIKIDATA_LICENSE_URL,
        "retrieved_at": AT,
        "evidence_locator": statement_id,
    }
    return (
        ReferenceAssertion(
            source_record_key=stable_source_record_key(WIKIDATA_SOURCE_ID, f"link:{qid}"),
            subject=model_id,
            predicate=VEHICLE_HAS_SPECIFICATION,
            object_kind="entity",
            object_id=specification_id,
            **shared,
        ),
        ReferenceAssertion(
            source_record_key=stable_source_record_key(WIKIDATA_SOURCE_ID, f"value:{qid}"),
            subject=specification_id,
            predicate=VEHICLE_SPECIFICATION_VALUE,
            object_kind="literal",
            literal_value="10.0",
            datatype_iri="http://www.w3.org/2001/XMLSchema#decimal",
            unit_iri=LENGTH_UNIT,
            **shared,
        ),
    )


def test_specification_api_request_is_bounded_and_selects_claims():
    source_url = build_vehicle_specification_url(["Q5830", "Q100"])
    params = parse_qs(urlparse(source_url).query)

    assert params["action"] == ["wbgetentities"]
    assert params["ids"] == ["Q100|Q5830"]
    assert params["props"] == ["claims"]
    assert params["formatversion"] == ["2"]
    with pytest.raises(ValueError, match="QIDs"):
        build_vehicle_specification_url(["not-a-qid"])
    with pytest.raises(ValueError, match="at most 50"):
        build_vehicle_specification_url([f"Q{qid}" for qid in range(1, 52)])


def test_parser_preserves_units_statement_ids_bounds_and_qualifiers():
    batch = parse_vehicle_specification_page(_response(), retrieved_at=AT)

    assert batch.model_qids == ("Q100", "Q5830")
    assert len(batch.assertions) == 4
    value = next(row for row in batch.assertions if row.predicate == VEHICLE_SPECIFICATION_VALUE)
    assert value.literal_value == "+79.8"
    assert value.datatype_iri == "http://www.w3.org/2001/XMLSchema#decimal"
    assert value.unit_iri == LENGTH_UNIT
    assert value.evidence_locator == "https://www.wikidata.org/entity/statement/Q5830$abc"
    assert {(item.name, item.value) for item in value.qualifiers} >= {
        ("P518", "https://www.wikidata.org/entity/Q123"),
        (
            "P585",
            '{"after":0,"before":0,"calendarmodel":"http://www.wikidata.org/entity/Q1985727",'
            '"precision":11,"time":"+2020-01-01T00:00:00Z","timezone":0}',
        ),
        ("quantityLowerBound", "79.8"),
        ("quantityUpperBound", "79.8"),
    }


def test_parser_keeps_unitless_quantities_and_ignores_deprecated_claims():
    unitless = {
        "id": "Q100$unitless",
        "rank": "normal",
        "mainsnak": _snak({"amount": "+10", "unit": "1"}, kind="quantity"),
    }
    deprecated = {
        "id": "Q100$deprecated",
        "rank": "deprecated",
        "mainsnak": _snak({"amount": "+20", "unit": LENGTH_UNIT}, kind="quantity"),
    }
    payload = json.dumps(
        {"entities": {"Q100": {"claims": {"P2048": [unitless, deprecated]}}}}
    ).encode("utf-8")

    batch = parse_vehicle_specification_page(payload, retrieved_at=AT)

    assert batch.model_qids == ("Q100",)
    assert len(batch.assertions) == 3
    value = next(row for row in batch.assertions if row.predicate == VEHICLE_SPECIFICATION_VALUE)
    assert value.literal_value == "+10"
    assert value.unit_iri is None


def test_raw_query_replays_and_selected_models_replace_only_their_old_specs(tmp_path: Path):
    content = _response()
    batch, raw_info = collect_wikidata_vehicle_specifications(
        root=tmp_path,
        model_qids=("Q5830", "Q100"),
        fetcher=lambda _url, _timeout: content,
        retrieved_at=AT,
    )
    replayed = load_latest_wikidata_vehicle_specifications_from_raw(root=tmp_path)
    assert replayed == batch
    assert raw_info.id == batch.raw_snapshot_ids[0]

    q100_old = _old_specification("Q100", "Q123")
    q200_old = _old_specification("Q200", "Q456")
    base_info = write_reference_snapshot(
        [_model("Q100"), _model("Q200"), *q100_old, *q200_old],
        root=tmp_path,
    )
    base = read_reference_snapshot(tmp_path, WIKIDATA_SOURCE_ID, base_info.id)
    selected = VehicleSpecificationBatch(model_qids=("Q100",), assertions=())

    merged = merge_vehicle_specification_batch(base, selected)

    links = [
        row
        for row in merged
        if isinstance(row, ReferenceAssertion) and row.predicate == VEHICLE_HAS_SPECIFICATION
    ]
    assert {(row.subject.rsplit("/", 1)[-1], row.object_id) for row in links} == {
        ("Q200", "urn:vehicle:specification:Q200:old")
    }


def test_model_selection_is_numeric_bounded_and_rejects_non_model_qids():
    from foundry.reference import ReferenceSnapshot, ReferenceSnapshotInfo

    models = (_model("Q100"), _model("Q2"), _model("Q10"))
    info = ReferenceSnapshotInfo(
        id="snapshot",
        created_at=AT,
        source_id=WIKIDATA_SOURCE_ID,
        source_version=SOURCE_VERSION,
        license_id=WIKIDATA_LICENSE_ID,
        license_url=WIKIDATA_LICENSE_URL,
        paths={},
        rows={},
        content_sha256="0" * 64,
    )
    snapshot = ReferenceSnapshot(info=info, concepts=(), entities=models, assertions=())

    assert select_vehicle_model_qids(snapshot, max_models=2) == ("Q2", "Q10")
    assert select_vehicle_model_qids(snapshot, requested_qids=["Q100"]) == ("Q100",)
    with pytest.raises(WikidataVehicleError, match="exceeds max_entities"):
        select_vehicle_model_qids(snapshot, max_models=1, requested_qids=["Q2", "Q100"])


def test_design_class_quantities_keep_design_class_subject_and_replay(tmp_path: Path):
    content = json.dumps(
        {
            "entities": {
                "Q1061474": {
                    "claims": {
                        "P2043": [
                            {
                                "id": "Q1061474$length",
                                "rank": "normal",
                                "mainsnak": _snak(
                                    {"amount": "+210", "unit": LENGTH_UNIT}, kind="quantity"
                                ),
                            }
                        ]
                    }
                }
            }
        }
    ).encode()
    source_snapshot_info = write_reference_snapshot([_design_class("Q1061474")], root=tmp_path)
    source_snapshot = read_reference_snapshot(tmp_path, WIKIDATA_SOURCE_ID, source_snapshot_info.id)

    qids = select_vehicle_reference_qids(
        source_snapshot, entity_kind="design_class", requested_qids=["Q1061474"]
    )
    batch, raw_info = collect_wikidata_vehicle_specifications(
        root=tmp_path,
        entity_qids=qids,
        fetcher=lambda _url, _timeout: content,
        retrieved_at=AT,
    )
    replayed = load_latest_wikidata_vehicle_specifications_from_raw(root=tmp_path)
    link = next(row for row in batch.assertions if row.predicate == VEHICLE_HAS_SPECIFICATION)

    assert batch.entity_qids == ("Q1061474",)
    assert link.subject == "https://www.wikidata.org/entity/Q1061474"
    assert raw_info.id == batch.raw_snapshot_ids[0]
    assert replayed == batch


def test_design_class_spec_refresh_leaves_model_assertions_untouched(tmp_path: Path):
    model_specs = _old_specification("Q100", "model-statement")
    design_specs = _old_specification("Q1061474", "design-statement")
    info = write_reference_snapshot(
        [_model("Q100"), _design_class("Q1061474"), *model_specs, *design_specs],
        root=tmp_path,
    )
    snapshot = read_reference_snapshot(tmp_path, WIKIDATA_SOURCE_ID, info.id)
    batch = VehicleSpecificationBatch(entity_qids=("Q1061474",), assertions=())

    merged = merge_vehicle_specification_batch(snapshot, batch)

    links = {
        row.subject: row.object_id
        for row in merged
        if isinstance(row, ReferenceAssertion) and row.predicate == VEHICLE_HAS_SPECIFICATION
    }
    assert links == {"https://www.wikidata.org/entity/Q100": "urn:vehicle:specification:Q100:old"}
