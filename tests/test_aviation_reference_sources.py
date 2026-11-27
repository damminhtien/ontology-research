"""Offline checks for aviation reference source adapters."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

from foundry.reference import (
    WIKIDATA_LICENSE_ID,
    WIKIDATA_LICENSE_URL,
    WIKIDATA_SOURCE_ID,
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceLabel,
    read_reference_snapshot,
    write_reference_snapshot,
)
from foundry.reference_sources.icao_doc8643 import (
    ICAO_LICENSE_ID,
    ICAO_SCHEME_ID,
    IcaoDoc8643Error,
    import_icao_doc8643_file,
    load_latest_icao_doc8643_from_raw,
    parse_icao_doc8643_records,
)
from foundry.reference_sources.icao_doc8643_mirror import (
    MIRROR_LICENSE_ID,
    MIRROR_RAW_URL,
    MIRROR_SOURCE_ID,
    IcaoDoc8643MirrorError,
    fetch_latest_icao_doc8643_mirror_records,
    load_latest_icao_doc8643_mirror_from_raw,
    parse_icao_doc8643_mirror_records,
)
from foundry.reference_sources.raw import read_raw_snapshot, write_raw_snapshot
from foundry.reference_sources.wikidata_vehicles import (
    WIKIDATA_P176,
    WIKIDATA_P279,
    WIKIDATA_SOURCE_VERSION,
    WikidataVehicleError,
    build_vehicle_query,
    collect_wikidata_aviation_records,
    load_wikidata_aviation_records_from_raw,
)


def _binding(value: str) -> dict[str, str]:
    return {"value": value}


def _sparql_json(bindings: list[dict[str, object]]) -> bytes:
    return json.dumps({"results": {"bindings": bindings}}).encode("utf-8")


def test_wikidata_aviation_query_keeps_family_model_kinds_distinct() -> None:
    family_query = build_vehicle_query("aircraft_family", cursor="", limit=25)
    model_query = build_vehicle_query("aircraft_model", cursor="Q100", limit=25)

    assert "?item wdt:P31 wd:Q15056993" in family_query
    assert "?item wdt:P31 wd:Q15056995" in model_query
    assert 'FILTER(?qid > "Q100")' in model_query
    with pytest.raises(ValueError, match="taxonomy kind"):
        build_vehicle_query("aircraft", cursor="", limit=25)


def test_wikidata_aviation_adapter_archives_and_replays_typed_records(
    tmp_path: Path,
) -> None:
    family_page = _sparql_json(
        [
            {
                "item": _binding("http://www.wikidata.org/entity/Q6475"),
                "labelEn": _binding("Airbus A320 family"),
                "manufacturer": _binding("http://www.wikidata.org/entity/Q67"),
                "manufacturerLabelEn": _binding("Airbus"),
            }
        ]
    )
    model_page = _sparql_json(
        [
            {
                "item": _binding("http://www.wikidata.org/entity/Q18784360"),
                "labelEn": _binding("Airbus A320"),
                "parent": _binding("http://www.wikidata.org/entity/Q6475"),
                "manufacturer": _binding("http://www.wikidata.org/entity/Q67"),
                "manufacturerLabelEn": _binding("Airbus"),
            }
        ]
    )
    responses = [family_page, model_page]
    request_kinds: list[str] = []

    def fetcher(url: str, timeout: float) -> bytes:
        request_kinds.append(parse_qs(urlparse(url).query)["query"][0])
        assert timeout == 4.0
        return responses.pop(0)

    retrieved_at = "2026-11-24T00:00:00Z"
    records, raw_infos = collect_wikidata_aviation_records(
        root=tmp_path,
        page_size=10,
        max_records=10,
        timeout=4.0,
        retries=0,
        fetcher=fetcher,
        retrieved_at=retrieved_at,
    )
    family = next(record for record in records if record.entity_kind == "vehicle_family")
    model = next(record for record in records if record.entity_kind == "vehicle_model")
    manufacturer = next(record for record in records if record.entity_kind == "manufacturer")

    assert isinstance(family, ReferenceEntity)
    assert family.external_ids[0].identifier == "Q6475"
    assert isinstance(model, ReferenceEntity)
    assert model.external_ids[0].identifier == "Q18784360"
    assert {relation.predicate_iri for relation in model.relations} == {
        WIKIDATA_P279,
        WIKIDATA_P176,
    }
    model_parent = next(
        relation for relation in model.relations if relation.predicate_iri == WIKIDATA_P279
    )
    assert model_parent.target_id == "Q6475"
    assert isinstance(manufacturer, ReferenceEntity)
    assert manufacturer.names[0].value == "Airbus"
    assert len(raw_infos) == 2
    assert len(request_kinds) == 2
    assert load_wikidata_aviation_records_from_raw(root=tmp_path) == records
    assert read_raw_snapshot(tmp_path, "wikidata", raw_infos[0].id) == family_page


def test_wikidata_aviation_raw_replay_requires_both_taxonomies(tmp_path: Path) -> None:
    requests = 0

    def fetcher(_url: str, _timeout: float) -> bytes:
        nonlocal requests
        requests += 1
        if requests == 2:
            raise WikidataVehicleError("simulated incomplete source run")
        return _sparql_json([])

    with pytest.raises(WikidataVehicleError, match="query failed"):
        collect_wikidata_aviation_records(
            root=tmp_path,
            max_records=1,
            retries=0,
            fetcher=fetcher,
            retrieved_at="2026-11-24T00:00:00Z",
        )
    with pytest.raises(WikidataVehicleError, match="no complete archived"):
        load_wikidata_aviation_records_from_raw(root=tmp_path)


def test_wikidata_aviation_partial_replay_accepts_one_taxonomy(tmp_path: Path) -> None:
    retrieved_at = "2026-11-24T00:00:00Z"
    query = build_vehicle_query("aircraft_family", cursor="", limit=10)
    source_url = "https://query.wikidata.org/sparql?" + urlencode(
        {"query": query, "format": "json"}
    )
    write_raw_snapshot(
        _sparql_json(
            [
                {
                    "item": _binding("https://www.wikidata.org/entity/Q6475"),
                    "labelEn": _binding("Airbus A320 family"),
                }
            ]
        ),
        root=tmp_path,
        source_id=WIKIDATA_SOURCE_ID,
        source_version=WIKIDATA_SOURCE_VERSION,
        source_url=source_url,
        license_id=WIKIDATA_LICENSE_ID,
        license_url=WIKIDATA_LICENSE_URL,
        content_type="application/json",
        retrieved_at=retrieved_at,
    )

    with pytest.raises(WikidataVehicleError, match="no complete archived"):
        load_wikidata_aviation_records_from_raw(root=tmp_path)
    records = load_wikidata_aviation_records_from_raw(root=tmp_path, allow_partial=True)
    assert len(records) == 1
    assert records[0].entity_kind == "vehicle_family"
    assert records[0].retrieved_at == retrieved_at


def test_icao_doc8643_import_retains_concepts_assertions_and_raw_bytes(tmp_path: Path) -> None:
    source = tmp_path / "doc8643.csv"
    payload = (
        b"tdesig,manufacturer_code,model_no,model_name,model_version,engine_count,"
        b"engine_type,aircraft_desc,description,wtc\n"
        b"B738,BOE,737,737-800,737-800,2,J,LandPlane,L2J,M\n"
    )
    source.write_bytes(payload)

    records, raw_info = import_icao_doc8643_file(
        path=source,
        root=tmp_path,
        source_version="2026-11-export",
        retrieved_at="2026-11-24T00:00:00Z",
    )
    concept = next(record for record in records if isinstance(record, ReferenceConcept))
    engine_count = next(
        record
        for record in records
        if isinstance(record, ReferenceAssertion) and record.predicate.endswith("icaoEngineCount")
    )

    assert concept.code == "B738"
    assert concept.scheme_id == ICAO_SCHEME_ID
    assert concept.labels[0].value == "737-800"
    assert engine_count.literal_value == "2"
    assert engine_count.datatype_iri.endswith("#integer")
    assert all(record.license_id == ICAO_LICENSE_ID == "NOASSERTION" for record in records)
    assert raw_info.path.endswith(".csv")
    assert read_raw_snapshot(tmp_path, "icao-doc8643", raw_info.id) == payload
    assert load_latest_icao_doc8643_from_raw(root=tmp_path) == records

    snapshot = write_reference_snapshot(records, root=tmp_path)
    restored = read_reference_snapshot(tmp_path, "icao-doc8643", snapshot.id)
    assert restored.concepts == (concept,)
    expected_assertions = sorted(
        (record for record in records if isinstance(record, ReferenceAssertion)),
        key=lambda record: record.source_record_key,
    )
    assert (
        sorted(restored.assertions, key=lambda record: record.source_record_key)
        == expected_assertions
    )
    assert restored.entities == ()


def test_icao_doc8643_json_parser_does_not_infer_a_model_crosswalk() -> None:
    records = parse_icao_doc8643_records(
        b'[{"tdesig":"A320","model_name":"A320","manufacturer_code":"AIR"}]',
        content_type="application/json",
        source_version="2026-11",
        retrieved_at="2026-11-24T00:00:00Z",
    )

    assert len(records) == 3
    assert isinstance(records[0], ReferenceConcept)
    assert isinstance(records[1], ReferenceAssertion)
    assert all(not isinstance(record, ReferenceEntity) for record in records)


def _icao_mirror_payload() -> bytes:
    return json.dumps(
        {
            "source": "https://doc8643.icao.int/external/aircrafttypes",
            "fetchedAt": "2026-11-13T19:09:00.447Z",
            "columns": [
                "designator",
                "manufacturer",
                "model",
                "classCode",
                "wakeCategory",
                "engineCount",
                "engineType",
                "aircraftKind",
            ],
            "rows": [
                ["A320", "AIRBUS", "A320-200", "L2J", "M", 2, "Jet", "LandPlane"],
                ["A320", "AIRBUS", "A320-214", "L2J", "M", 2, "Jet", "LandPlane"],
            ],
        }
    ).encode()


def test_icao_doc8643_public_mirror_archives_pinned_source_as_distinct_provisional_data(
    tmp_path: Path,
) -> None:
    revision = "a" * 40
    payload = _icao_mirror_payload()
    requested_urls: list[str] = []

    def fetcher(url: str, timeout: float, max_bytes: int) -> bytes:
        assert timeout == 4.0
        requested_urls.append(url)
        if "api.github.com" in url:
            assert max_bytes == 64 * 1024
            return json.dumps({"sha": revision}).encode()
        assert max_bytes == 8 * 1024 * 1024
        return payload

    retrieved_at = "2026-11-27T00:00:00Z"
    source_version = f"{revision}|2026-11-13T19:09:00.447Z"
    records, raw_info = fetch_latest_icao_doc8643_mirror_records(
        root=tmp_path,
        timeout=4.0,
        retrieved_at=retrieved_at,
        fetcher=fetcher,
    )
    concept = next(record for record in records if isinstance(record, ReferenceConcept))
    assertions = [record for record in records if isinstance(record, ReferenceAssertion)]
    engine_counts = [
        assertion for assertion in assertions if assertion.predicate.endswith("icaoEngineCount")
    ]

    assert concept.source_id == MIRROR_SOURCE_ID
    assert concept.source_version == source_version
    assert concept.scheme_id == ICAO_SCHEME_ID
    assert concept.labels == (
        ReferenceLabel(language="en", value="A320-200"),
        ReferenceLabel(language="en", value="A320-214"),
    )
    assert len(records) == 9
    assert len(engine_counts) == 1
    assert engine_counts[0].literal_value == "2"
    assert len({record.source_record_key for record in records}) == len(records)
    assert all(record.license_id == MIRROR_LICENSE_ID == "NOASSERTION" for record in records)
    assert raw_info.source_id == MIRROR_SOURCE_ID
    assert raw_info.source_version == source_version
    assert raw_info.license_id == "NOASSERTION"
    assert requested_urls == [
        "https://api.github.com/repos/tedtop/icao-aircraft-types/commits/master",
        MIRROR_RAW_URL.format(revision=revision),
    ]
    assert load_latest_icao_doc8643_mirror_from_raw(root=tmp_path) == records


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda data: data.update(source="https://example.com"), "expected upstream"),
        (lambda data: data.update(columns=["designator"]), "unsupported column schema"),
        (lambda data: data.update(rows=[["A320"]]), "malformed row"),
    ],
)
def test_icao_doc8643_mirror_rejects_unsupported_source_payloads(mutate, message: str) -> None:
    payload = json.loads(_icao_mirror_payload())
    mutate(payload)
    with pytest.raises(IcaoDoc8643MirrorError, match=message):
        parse_icao_doc8643_mirror_records(
            json.dumps(payload).encode(),
            source_version="a" * 40,
            retrieved_at="2026-11-27T00:00:00Z",
        )


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"tdesig,model_name\n,Unknown\n", "invalid or missing tdesig"),
        (b"tdesig,engine_count\nA320,2.5\n", "non-integer engine_count"),
    ],
)
def test_icao_doc8643_rejects_invalid_rows(content: bytes, message: str) -> None:
    with pytest.raises(IcaoDoc8643Error, match=message):
        parse_icao_doc8643_records(
            content,
            content_type="text/csv",
            source_version="2026-11",
            retrieved_at="2026-11-24T00:00:00Z",
        )
