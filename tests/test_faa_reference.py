"""Offline source and replay checks for FAA aircraft reference data."""

from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path

import pytest

from foundry.provenance import stable_source_record_key
from foundry.reference import (
    WIKIDATA_LICENSE_ID,
    WIKIDATA_LICENSE_URL,
    WIKIDATA_SOURCE_ID,
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
    read_reference_snapshot,
    write_reference_snapshot,
)
from foundry.reference_resolution import (
    VEHICLE_NS,
    WIKIDATA_ENTITY_SCHEME,
    propose_vehicle_model_crosswalks,
    reference_entity_iri,
)
from foundry.reference_sources.faa_aircraft import (
    FAA_LICENSE_ID,
    FAA_MAKE_MODEL_SERIES_SCHEME_ID,
    FAA_MANUFACTURER_SCHEME_ID,
    FAA_SOURCE_ID,
    FaaAircraftReferenceError,
    import_faa_acftref_file,
    load_latest_faa_acftref_from_raw,
    parse_faa_acftref_records,
)
from foundry.reference_sources.raw import read_raw_snapshot

_HEADER = (
    "CODE,MFR,MODEL,TYPE-ACFT,TYPE-ENG,AC-CAT,BUILD-CERT-IND,NO-ENG,NO-SEATS,"
    "AC-WEIGHT,SPEED,TC-DATA-SHEET,TC-DATA-HOLDER,\n"
)


def _payload(rows: list[tuple[str, ...]]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(
        [
            "CODE",
            "MFR",
            "MODEL",
            "TYPE-ACFT",
            "TYPE-ENG",
            "AC-CAT",
            "BUILD-CERT-IND",
            "NO-ENG",
            "NO-SEATS",
            "AC-WEIGHT",
            "SPEED",
            "TC-DATA-SHEET",
            "TC-DATA-HOLDER",
            "",
        ]
    )
    writer.writerows((*row, "") for row in rows)
    return output.getvalue().encode("utf-8-sig")


def _rows() -> list[tuple[str, ...]]:
    return [
        (
            "0020901",
            "AAR AIRLIFT GROUP INC",
            "UH-60A",
            "6",
            "01",
            "1",
            "1",
            "02",
            "015",
            "CLASS 3",
            "0000",
            "",
            "EXCLUDED-HOLDER-FIELD",
        ),
        (
            "0020902",
            "AAR AIRLIFT GROUP",
            "UH-60L",
            "6",
            "1",
            "1",
            "1",
            "00",
            "000",
            "CLASS 3",
            "0120",
            "H1WE",
            "EXCLUDED-HOLDER-FIELD",
        ),
    ]


def test_faa_parser_preserves_namespaces_codes_and_unknown_numeric_values() -> None:
    records = parse_faa_acftref_records(
        _payload(_rows()),
        source_version="faa-acftref-test",
        retrieved_at="2026-11-26T00:00:00Z",
        max_models=2,
    )
    models = [
        record
        for record in records
        if isinstance(record, ReferenceEntity) and record.entity_kind == "vehicle_model"
    ]
    manufacturers = [
        record
        for record in records
        if isinstance(record, ReferenceEntity) and record.entity_kind == "manufacturer"
    ]
    concepts = [record for record in records if isinstance(record, ReferenceConcept)]
    assertions = [record for record in records if isinstance(record, ReferenceAssertion)]

    assert len(models) == 2
    model = next(item for item in models if item.external_ids[0].identifier == "0020901")
    # FAA's source code is scoped to its own identifier scheme.
    assert len(model.external_ids) == 1
    assert model.external_ids[0].scheme_id == FAA_MAKE_MODEL_SERIES_SCHEME_ID
    assert model.external_ids[0].identifier == "0020901"
    assert {label.value for label in model.names} == {"UH-60A"}
    assert len(manufacturers) == 1
    assert manufacturers[0].external_ids[0].scheme_id == FAA_MANUFACTURER_SCHEME_ID
    assert {label.value for label in manufacturers[0].names} == {
        "AAR AIRLIFT GROUP",
        "AAR AIRLIFT GROUP INC",
    }
    made_by = next(
        relation for relation in model.relations if relation.predicate_iri.endswith("#madeBy")
    )
    assert made_by.predicate_iri == f"{VEHICLE_NS}madeBy"
    assert made_by.target_id == reference_entity_iri(manufacturers[0])

    engine_type = next(
        concept
        for concept in concepts
        if concept.scheme_id.endswith("faaEngineTypeCodes") and concept.code == "01"
    )
    assert engine_type.concept_id.endswith("faaEngineTypeCodes/01")
    engine_type_assertion = next(
        assertion
        for assertion in assertions
        if assertion.subject == reference_entity_iri(model)
        and assertion.predicate.endswith("faaEngineType")
    )
    assert engine_type_assertion.object_id == engine_type.concept_id
    assert engine_type_assertion.subject == reference_entity_iri(model)
    model_code_concept = next(
        concept
        for concept in concepts
        if concept.scheme_id == FAA_MAKE_MODEL_SERIES_SCHEME_ID and concept.code == "0020901"
    )
    assert model_code_concept.code == "0020901"

    engine_count = next(
        assertion for assertion in assertions if assertion.predicate.endswith("faaEngineCount")
    )
    seats = next(
        assertion for assertion in assertions if assertion.predicate.endswith("faaSeatCount")
    )
    assert engine_count.literal_value == "2"
    assert engine_count.subject == reference_entity_iri(model)
    assert next(q.value for q in engine_count.qualifiers if q.name == "sourceCode") == "02"
    assert seats.literal_value == "15"
    assert next(q.value for q in seats.qualifiers if q.name == "sourceCode") == "015"
    model_assertions = [
        assertion for assertion in assertions if assertion.subject == reference_entity_iri(model)
    ]
    assert not any(
        assertion.predicate.endswith("faaReportedSpeed") for assertion in model_assertions
    )
    assert not any(
        assertion.predicate.endswith("faaTypeCertificateDataSheet")
        for assertion in model_assertions
    )
    assert all(record.license_id == FAA_LICENSE_ID for record in records)
    assert all(assertion.evidence_locator for assertion in assertions)

    reversed_records = parse_faa_acftref_records(
        _payload(list(reversed(_rows()))),
        source_version="faa-acftref-test",
        retrieved_at="2026-11-26T00:00:00Z",
        max_models=1,
    )
    reversed_model = next(
        record
        for record in reversed_records
        if isinstance(record, ReferenceEntity) and record.entity_kind == "vehicle_model"
    )
    forward_records = parse_faa_acftref_records(
        _payload(_rows()),
        source_version="faa-acftref-test",
        retrieved_at="2026-11-26T00:00:00Z",
        max_models=1,
    )
    forward_model = next(
        record
        for record in forward_records
        if isinstance(record, ReferenceEntity) and record.entity_kind == "vehicle_model"
    )
    assert reversed_model.external_ids == forward_model.external_ids


def test_faa_zip_import_reads_and_archives_only_acftref(tmp_path: Path, monkeypatch) -> None:
    archive_path = tmp_path / "faa.zip"
    content = _payload(_rows())
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("ACFTREF.txt", content)
        archive.writestr("MASTER.txt", "SENSITIVE-OWNER-RECORD")
        archive.writestr("DEALER.txt", "SENSITIVE-DEALER-RECORD")

    opened: list[str] = []
    original_open = zipfile.ZipFile.open

    def tracked_open(self, name, *args, **kwargs):
        opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else str(name))
        return original_open(self, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", tracked_open)
    records, raw_info = import_faa_acftref_file(
        path=archive_path,
        root=tmp_path / "reference",
        retrieved_at="2026-11-26T00:00:00Z",
        max_models=1,
    )

    assert opened == ["ACFTREF.txt"]
    assert read_raw_snapshot(tmp_path / "reference", FAA_SOURCE_ID, raw_info.id) == content
    assert raw_info.content_type == "text/csv"
    assert raw_info.path.endswith(".csv")
    model_count = sum(
        isinstance(record, ReferenceEntity) and record.entity_kind == "vehicle_model"
        for record in records
    )
    assert model_count == 1
    assert "SENSITIVE-OWNER-RECORD" not in raw_info.path

    replayed = load_latest_faa_acftref_from_raw(root=tmp_path / "reference", max_models=1)
    assert replayed == records
    snapshot = write_reference_snapshot(records, root=tmp_path / "reference")
    restored = read_reference_snapshot(tmp_path / "reference", FAA_SOURCE_ID, snapshot.id)
    assert restored.entities
    assert restored.assertions


def test_faa_parser_rejects_duplicate_codes_and_invalid_headers() -> None:
    with pytest.raises(FaaAircraftReferenceError, match="duplicate code"):
        parse_faa_acftref_records(
            _payload([_rows()[0], _rows()[0]]),
            source_version="faa-acftref-test",
            retrieved_at="2026-11-26T00:00:00Z",
        )
    with pytest.raises(FaaAircraftReferenceError, match="missing required fields"):
        parse_faa_acftref_records(
            _HEADER.replace("TC-DATA-HOLDER,", "REMOVED,").encode(),
            source_version="faa-acftref-test",
            retrieved_at="2026-11-26T00:00:00Z",
        )


def test_faa_parser_preserves_six_character_legacy_codes() -> None:
    row = ("056387", *_rows()[0][1:])
    records = parse_faa_acftref_records(
        _payload([row]),
        source_version="faa-acftref-test",
        retrieved_at="2026-11-26T00:00:00Z",
    )
    model = next(
        record
        for record in records
        if isinstance(record, ReferenceEntity) and record.entity_kind == "vehicle_model"
    )
    assert model.external_ids[0].identifier == "056387"


def test_faa_parser_omits_zero_sentinels_and_keeps_reported_speed_unit() -> None:
    records = parse_faa_acftref_records(
        _payload(_rows()),
        source_version="faa-acftref-test",
        retrieved_at="2026-11-26T00:00:00Z",
        max_models=2,
    )
    assertions = [record for record in records if isinstance(record, ReferenceAssertion)]
    second_model = next(
        record
        for record in records
        if isinstance(record, ReferenceEntity)
        and record.entity_kind == "vehicle_model"
        and record.external_ids[0].identifier == "0020902"
    )
    model_id = reference_entity_iri(second_model)

    assert not any(
        assertion.subject == model_id
        and assertion.predicate.endswith(("faaEngineCount", "faaSeatCount"))
        for assertion in assertions
    )
    speed = next(
        assertion
        for assertion in assertions
        if assertion.subject == model_id and assertion.predicate.endswith("faaReportedSpeed")
    )
    assert speed.literal_value == "120"
    assert speed.datatype_iri.endswith("#decimal")
    assert speed.unit_iri == "http://qudt.org/vocab/unit/MI-PER-HR"
    assert next(q.value for q in speed.qualifiers if q.name == "sourceCode") == "0120"


def test_faa_model_code_concept_enters_candidate_only_crosswalk_queue() -> None:
    records = parse_faa_acftref_records(
        _payload([_rows()[0]]),
        source_version="faa-acftref-test",
        retrieved_at="2026-11-26T00:00:00Z",
    )
    code_concept = next(
        record
        for record in records
        if isinstance(record, ReferenceConcept)
        and record.scheme_id == FAA_MAKE_MODEL_SERIES_SCHEME_ID
    )
    wikidata_model = ReferenceEntity(
        source_record_key=stable_source_record_key(WIKIDATA_SOURCE_ID, "Q123"),
        source_id=WIKIDATA_SOURCE_ID,
        source_version="wikidata-test",
        license_id=WIKIDATA_LICENSE_ID,
        license_url=WIKIDATA_LICENSE_URL,
        retrieved_at="2026-11-26T00:00:00Z",
        entity_kind="vehicle_model",
        external_ids=(ReferenceIdentifier(WIKIDATA_ENTITY_SCHEME, "Q123"),),
        names=(ReferenceLabel(language="en", value="UH-60A"),),
    )

    candidates = propose_vehicle_model_crosswalks(
        [code_concept], [wikidata_model], retrieved_at="2026-11-26T00:00:00Z"
    )

    assert len(candidates) == 1
    assert candidates[0].status == "candidate"
    status_assertion = next(
        assertion
        for assertion in candidates[0].to_assertions()
        if assertion.predicate.endswith("#matchStatus")
    )
    assert status_assertion.literal_value == "candidate"
    assert any(
        qualifier.name == "reviewRequired" and qualifier.value == "true"
        for qualifier in status_assertion.qualifiers
    )


def test_faa_zip_rejects_ambiguous_acftref_members(tmp_path: Path) -> None:
    archive_path = tmp_path / "duplicate.zip"
    with (
        pytest.warns(UserWarning, match="Duplicate name"),
        zipfile.ZipFile(archive_path, "w") as archive,
    ):
        archive.writestr("ACFTREF.txt", _payload(_rows()))
        archive.writestr("ACFTREF.txt", _payload(_rows()))
    with pytest.raises(FaaAircraftReferenceError, match="exactly one ACFTREF"):
        import_faa_acftref_file(path=archive_path, root=tmp_path / "reference")


def test_faa_parser_caps_reference_snapshot_size() -> None:
    with pytest.raises(FaaAircraftReferenceError, match="between 1 and 5000"):
        parse_faa_acftref_records(
            _payload([_rows()[0]]),
            source_version="faa-acftref-test",
            retrieved_at="2026-11-26T00:00:00Z",
            max_models=5_001,
        )
