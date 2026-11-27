"""Offline checks for raw, AIS, and Wikidata maritime source adapters."""

from __future__ import annotations

import json
import zipfile
from email.message import Message
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlparse
from xml.etree import ElementTree

import pytest

from foundry.reference import (
    WIKIDATA_LICENSE_ID,
    WIKIDATA_LICENSE_URL,
    WIKIDATA_SOURCE_ID,
    ReferenceConcept,
    ReferenceEntity,
    read_reference_snapshot,
    write_reference_snapshot,
)
from foundry.reference_sources.ais_types import (
    AIS_SCHEME_ID,
    AISSourceError,
    parse_ais_ship_type_concepts,
)
from foundry.reference_sources.raw import (
    RawSnapshotError,
    read_raw_snapshot,
    write_raw_snapshot,
)
from foundry.reference_sources.wikidata_vehicles import (
    MAX_WIKIDATA_PAGE_SIZE,
    MAX_WIKIDATA_RECORDS_PER_KIND,
    WIKIDATA_SOURCE_VERSION,
    WikidataVehicleError,
    _get_with_retry,
    _http_get_bytes,
    _RequestPacer,
    build_vehicle_query,
    collect_wikidata_maritime_records,
    load_wikidata_maritime_records_from_raw,
    merge_wikidata_records_with_latest_snapshot,
    parse_vehicle_page,
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"


def _cell(text: str) -> ElementTree.Element:
    cell = ElementTree.Element(f"{_W}tc")
    paragraph = ElementTree.SubElement(cell, f"{_W}p")
    run = ElementTree.SubElement(paragraph, f"{_W}r")
    node = ElementTree.SubElement(run, f"{_W}t")
    node.text = text
    return cell


def _table(rows: list[list[str]]) -> ElementTree.Element:
    table = ElementTree.Element(f"{_W}tbl")
    for values in rows:
        row = ElementTree.SubElement(table, f"{_W}tr")
        for value in values:
            row.append(_cell(value))
    return table


def _ais_docx(*, complete: bool = True) -> bytes:
    document = ElementTree.Element(f"{_W}document")
    body = ElementTree.SubElement(document, f"{_W}body")
    body.append(_table([["Identifier No.", "Type of ship"], ["Special purpose ship"]]))
    rows = [["Identifier No.", "Type of ship"]]
    for number in range(1, 100 if complete else 3):
        if number in {10, 20, 30, 40, 50, 60, 70, 80, 90}:
            heading = {
                10: "Support vessel",
                20: "Wing-in-ground vessel",
                30: "Special craft",
                40: "High-speed craft (HSC)",
                50: "Special craft",
                60: "Passenger ships",
                70: "Cargo ships",
                80: "Tanker(s)",
                90: "Other types of ship",
            }[number]
            rows.append([heading])
        label = "Tanker(s), all ships of this type" if number == 80 else f"Type {number:02}"
        rows.append([f"{number:02}", label])
    body.append(_table(rows))
    body.append(_table([["Parameter", "Number of bits", "Description"]]))
    xml = ElementTree.tostring(document, encoding="utf-8", xml_declaration=True)
    archive_buffer = BytesIO()
    with zipfile.ZipFile(archive_buffer, mode="w") as archive:
        archive.writestr("word/document.xml", xml)
    return archive_buffer.getvalue()


def _binding(value: str) -> dict[str, dict[str, str]]:
    return {"value": value}


def _sparql_json(bindings: list[dict[str, object]]) -> bytes:
    return json.dumps({"results": {"bindings": bindings}}).encode("utf-8")


def test_ais_parser_keeps_codes_and_category_hierarchy_separate() -> None:
    records = parse_ais_ship_type_concepts(_ais_docx(), retrieved_at="2026-11-24T00:00:00Z")
    type_concepts = [record for record in records if record.scheme_id == AIS_SCHEME_ID]
    by_code = {record.code: record for record in type_concepts}

    assert len(type_concepts) == 100
    assert set(by_code) == {"0", *(f"{number:02}" for number in range(1, 100))}
    assert by_code["80"].labels[0].value == "Tanker(s), all ships of this type"
    assert by_code["80"].broader_ids == (
        "urn:vehicle:scheme:ais:itu-r-m1371-6:2026-02:groups#tankers",
    )
    assert by_code["0"].labels[0].value == "Not available or no ship (default)"
    assert by_code["80"].license_id == "NOASSERTION"
    assert all(isinstance(record, ReferenceConcept) for record in records)


def test_ais_parser_rejects_incomplete_table() -> None:
    with pytest.raises(AISSourceError, match="must contain codes 01-99"):
        parse_ais_ship_type_concepts(_ais_docx(complete=False))


def test_raw_snapshot_is_idempotent_and_hash_verified(tmp_path: Path) -> None:
    kwargs = {
        "root": tmp_path,
        "source_id": "test-source",
        "source_version": "v1",
        "source_url": "https://example.test/source",
        "license_id": "NOASSERTION",
        "license_url": None,
        "content_type": "application/json",
        "retrieved_at": "2026-11-24T00:00:00Z",
    }
    first = write_raw_snapshot(b'{"ok": true}', **kwargs)
    second = write_raw_snapshot(b'{"ok": true}', **kwargs)

    assert first.created
    assert not second.created
    assert first.id == second.id
    assert read_raw_snapshot(tmp_path, "test-source", first.id) == b'{"ok": true}'

    path = tmp_path / first.path
    path.write_bytes(b"changed")
    with pytest.raises(RawSnapshotError, match="hash does not match"):
        read_raw_snapshot(tmp_path, "test-source", first.id)
    with pytest.raises(RawSnapshotError, match="missing or corrupt"):
        write_raw_snapshot(b'{"ok": true}', **kwargs)


def test_raw_snapshot_keeps_distinct_request_urls_for_same_response(tmp_path: Path) -> None:
    shared = {
        "root": tmp_path,
        "source_id": "test-source",
        "source_version": "v1",
        "license_id": "NOASSERTION",
        "license_url": None,
        "content_type": "application/json",
        "retrieved_at": "2026-11-24T00:00:00Z",
    }
    first = write_raw_snapshot(b"{}", source_url="https://example.test/query-a", **shared)
    second = write_raw_snapshot(b"{}", source_url="https://example.test/query-b", **shared)

    assert first.id != second.id
    assert read_raw_snapshot(tmp_path, "test-source", first.id) == b"{}"
    assert read_raw_snapshot(tmp_path, "test-source", second.id) == b"{}"


def test_wikidata_maritime_adapter_archives_pages_and_preserves_roles(tmp_path: Path) -> None:
    responses = [
        _sparql_json(
            [
                {
                    "item": _binding("http://www.wikidata.org/entity/Q100"),
                    "labelEn": _binding("Ship type A"),
                    "parent": _binding("http://www.wikidata.org/entity/Q2235308"),
                }
            ]
        ),
        _sparql_json(
            [
                {
                    "item": _binding("http://www.wikidata.org/entity/Q200"),
                    "labelEn": _binding("Example ship class"),
                    "parent": _binding("http://www.wikidata.org/entity/Q201"),
                    "manufacturer": _binding("http://www.wikidata.org/entity/Q300"),
                    "manufacturerLabelEn": _binding("Example Shipbuilding"),
                }
            ]
        ),
    ]
    requested_urls: list[str] = []

    def fetcher(url: str, timeout: float) -> bytes:
        requested_urls.append(url)
        assert timeout == 4.0
        return responses.pop(0)

    records, raw_infos = collect_wikidata_maritime_records(
        root=tmp_path,
        page_size=10,
        max_records=10,
        timeout=4.0,
        retries=0,
        fetcher=fetcher,
        retrieved_at="2026-11-24T00:00:00Z",
    )

    concept = next(record for record in records if isinstance(record, ReferenceConcept))
    ship_class = next(
        record
        for record in records
        if isinstance(record, ReferenceEntity) and record.entity_kind == "design_class"
    )
    manufacturer = next(
        record
        for record in records
        if isinstance(record, ReferenceEntity) and record.entity_kind == "manufacturer"
    )
    assert concept.code == "Q100"
    assert concept.broader_ids == ("https://www.wikidata.org/entity/Q2235308",)
    assert ship_class.external_ids[0].identifier == "Q200"
    assert {relation.predicate_iri for relation in ship_class.relations} == {
        "http://www.wikidata.org/prop/direct/P279",
        "http://www.wikidata.org/prop/direct/P176",
    }
    assert manufacturer.names[0].value == "Example Shipbuilding"
    assert len(raw_infos) == len(requested_urls) == 2
    assert read_raw_snapshot(tmp_path, "wikidata", raw_infos[0].id) == _sparql_json(
        [
            {
                "item": _binding("http://www.wikidata.org/entity/Q100"),
                "labelEn": _binding("Ship type A"),
                "parent": _binding("http://www.wikidata.org/entity/Q2235308"),
            }
        ]
    )
    assert parse_qs(urlparse(requested_urls[0]).query)["format"] == ["json"]
    assert "manufacturerLabelEn" in parse_qs(urlparse(requested_urls[1]).query)["query"][0]
    assert load_wikidata_maritime_records_from_raw(root=tmp_path) == records


def test_wikidata_query_uses_source_kind_and_validated_cursor() -> None:
    query = build_vehicle_query("ship_class", cursor="Q100", limit=25)
    assert "?item wdt:P31 wd:Q559026" in query
    assert 'FILTER(?qid > "Q100")' in query
    assert "LIMIT 25" in query
    assert "manufacturerLabelEn" in query
    with pytest.raises(ValueError, match="cursor"):
        build_vehicle_query("ship_class", cursor='Q1") } UNION { ?s ?p ?o', limit=25)


def test_wikidata_page_and_record_limits_bound_refresh_memory(tmp_path: Path, monkeypatch):
    import foundry.reference_sources.wikidata_vehicles as wikidata

    with pytest.raises(ValueError, match="page_size"):
        collect_wikidata_maritime_records(root=tmp_path, page_size=MAX_WIKIDATA_PAGE_SIZE + 1)
    with pytest.raises(ValueError, match="max_records"):
        collect_wikidata_maritime_records(
            root=tmp_path,
            max_records=MAX_WIKIDATA_RECORDS_PER_KIND + 1,
        )
    with pytest.raises(ValueError, match="limit"):
        build_vehicle_query("ship_class", cursor="", limit=MAX_WIKIDATA_PAGE_SIZE + 1)

    monkeypatch.setattr(wikidata, "MAX_WIKIDATA_PAGE_BYTES", 8)
    with pytest.raises(WikidataVehicleError, match="byte limit"):
        parse_vehicle_page(b"x" * 9)


def test_wikidata_request_pacer_spaces_queries_by_a_minute(monkeypatch) -> None:
    import foundry.reference_sources.wikidata_vehicles as wikidata

    clock = {"now": 0.0}
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(wikidata.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(wikidata.time, "sleep", sleep)
    pacer = _RequestPacer()

    pacer.request_succeeded()
    pacer.before_request()

    assert sleeps == [60.0]


def test_wikidata_rejects_unbounded_retry_after(monkeypatch) -> None:
    import foundry.reference_sources.wikidata_vehicles as wikidata

    headers = Message()
    headers["Retry-After"] = "301"

    def limited_request(*_args, **_kwargs):
        raise HTTPError("https://query.wikidata.org/sparql", 429, "rate limited", headers, None)

    monkeypatch.setattr(wikidata.urllib.request, "urlopen", limited_request)

    with pytest.raises(WikidataVehicleError, match="300-second refresh limit"):
        _http_get_bytes("https://query.wikidata.org/sparql", timeout=1)


def test_wikidata_retry_after_above_limit_fails_without_sleep(monkeypatch) -> None:
    import foundry.reference_sources.wikidata_vehicles as wikidata

    sleeps: list[float] = []
    monkeypatch.setattr(wikidata.time, "sleep", lambda seconds: sleeps.append(seconds))
    pacer = _RequestPacer(minimum_interval=0)

    def rate_limited(_url: str, _timeout: float) -> bytes:
        raise WikidataVehicleError("rate limited", retry_after_seconds=301)

    with pytest.raises(WikidataVehicleError, match="300-second limit"):
        _get_with_retry(
            "https://query.wikidata.org/sparql",
            timeout=1,
            retries=2,
            backoff=0,
            fetcher=rate_limited,
            pacer=pacer,
        )
    assert sleeps == []


def test_wikidata_collector_advances_between_keyset_pages(tmp_path: Path) -> None:
    responses = [
        _sparql_json([{"item": _binding("https://www.wikidata.org/entity/Q100")}]),
        _sparql_json([{"item": _binding("https://www.wikidata.org/entity/Q101")}]),
        _sparql_json([{"item": _binding("https://www.wikidata.org/entity/Q200")}]),
        _sparql_json([]),
    ]
    requested_queries: list[str] = []

    def fetcher(url: str, timeout: float) -> bytes:
        requested_queries.append(parse_qs(urlparse(url).query)["query"][0])
        return responses.pop(0)

    records, _raw_infos = collect_wikidata_maritime_records(
        root=tmp_path,
        page_size=1,
        max_records=2,
        retries=0,
        fetcher=fetcher,
        retrieved_at="2026-11-24T00:00:00Z",
    )

    type_codes = {record.code for record in records if isinstance(record, ReferenceConcept)}
    assert type_codes == {"Q100", "Q101"}
    assert 'FILTER(?qid > "Q100")' in requested_queries[1]


def test_wikidata_replay_does_not_mix_incomplete_query_batches(tmp_path: Path) -> None:
    empty_page = _sparql_json([])
    base_url = "https://query.wikidata.org/sparql"
    for kind, retrieved_at in (
        ("ship_type", "2026-11-24T00:00:00Z"),
        ("ship_class", "2026-11-24T00:01:00Z"),
    ):
        query = build_vehicle_query(kind, cursor="", limit=10)
        source_url = f"{base_url}?{urlencode({'query': query, 'format': 'json'})}"
        write_raw_snapshot(
            empty_page,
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
        load_wikidata_maritime_records_from_raw(root=tmp_path)


def test_wikidata_partial_replay_preserves_times_and_merges_taxonomies(
    tmp_path: Path,
) -> None:
    batches = (
        (
            "ship_type",
            "2026-11-24T00:00:00Z",
            _sparql_json(
                [
                    {
                        "item": _binding("https://www.wikidata.org/entity/Q100"),
                        "labelEn": _binding("Example vessel type"),
                    }
                ]
            ),
        ),
        (
            "ship_class",
            "2026-11-24T00:01:00Z",
            _sparql_json(
                [
                    {
                        "item": _binding("https://www.wikidata.org/entity/Q200"),
                        "labelEn": _binding("Example design class"),
                        "manufacturer": _binding("https://www.wikidata.org/entity/Q300"),
                        "manufacturerLabelEn": _binding("Example shipbuilder"),
                    }
                ]
            ),
        ),
    )
    for kind, retrieved_at, payload in batches:
        source_url = "https://query.wikidata.org/sparql?" + urlencode(
            {"query": build_vehicle_query(kind, cursor="", limit=10), "format": "json"}
        )
        write_raw_snapshot(
            payload,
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
        load_wikidata_maritime_records_from_raw(root=tmp_path)

    partial = load_wikidata_maritime_records_from_raw(root=tmp_path, allow_partial=True)
    concept = next(record for record in partial if isinstance(record, ReferenceConcept))
    design_class = next(record for record in partial if isinstance(record, ReferenceEntity))
    assert concept.retrieved_at == batches[0][1]
    assert design_class.retrieved_at == batches[1][1]

    previous = write_reference_snapshot((concept,), root=tmp_path)
    assert previous.rows["concepts"] == 1
    merged = merge_wikidata_records_with_latest_snapshot(root=tmp_path, records=partial)
    updated = write_reference_snapshot(merged, root=tmp_path)
    restored = read_reference_snapshot(tmp_path, WIKIDATA_SOURCE_ID, updated.id)
    assert len(restored.concepts) == 1
    assert {record.entity_kind for record in restored.entities} == {
        "design_class",
        "manufacturer",
    }


def test_wikidata_page_rejects_invalid_json() -> None:
    from foundry.reference_sources.wikidata_vehicles import parse_vehicle_page

    with pytest.raises(WikidataVehicleError, match="invalid UTF-8 SPARQL JSON"):
        parse_vehicle_page(b"not json")
