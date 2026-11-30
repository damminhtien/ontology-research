"""Contracts and replay checks for normalized vehicle reference snapshots."""

from __future__ import annotations

from pathlib import Path

import pytest

from foundry.provenance import stable_source_record_key
from foundry.reference import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceError,
    ReferenceIdentifier,
    ReferenceLabel,
    ReferenceQualifier,
    ReferenceRelation,
    iter_reference_snapshot_records,
    read_reference_manifest,
    read_reference_snapshot,
    write_reference_snapshot,
)

SOURCE_ID = "wikidata"
SOURCE_VERSION = "wikidata-live-query"
LICENSE_ID = "CC0-1.0"
LICENSE_URL = "https://creativecommons.org/publicdomain/zero/1.0/"
RETRIEVED_AT = "2026-11-24T00:00:00Z"
XSD_DECIMAL = "http://www.w3.org/2001/XMLSchema#decimal"


def _concept() -> ReferenceConcept:
    return ReferenceConcept(
        concept_id="urn:ais:ship-type:80",
        scheme_id="urn:ais:ship-type",
        code="80",
        labels=(ReferenceLabel("en", "Tanker"),),
        broader_ids=("urn:ais:ship-type:80-89",),
        source_record_key=stable_source_record_key(SOURCE_ID, "ais-80"),
        source_id=SOURCE_ID,
        source_version=SOURCE_VERSION,
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        retrieved_at=RETRIEVED_AT,
    )


def _entity() -> ReferenceEntity:
    return ReferenceEntity(
        entity_kind="vehicle_model",
        external_ids=(ReferenceIdentifier("wikidata", "Q123"),),
        names=(ReferenceLabel("en", "Example model"),),
        relations=(
            ReferenceRelation("https://example.org/vehicle#belongsToFamily", "urn:family:example"),
        ),
        source_record_key=stable_source_record_key(SOURCE_ID, "Q123"),
        source_id=SOURCE_ID,
        source_version=SOURCE_VERSION,
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        retrieved_at=RETRIEVED_AT,
    )


def _assertion() -> ReferenceAssertion:
    return ReferenceAssertion(
        subject="urn:vehicle:model:example",
        predicate="https://example.org/vehicle#length",
        object_kind="literal",
        literal_value="250.5",
        datatype_iri=XSD_DECIMAL,
        unit_iri="http://qudt.org/vocab/unit/M",
        valid_from="2020-01-01",
        valid_until="2025-01-01",
        evidence_locator="https://example.org/specs/model#page-4",
        evidence_text="Length overall: 250.5 m",
        qualifiers=(ReferenceQualifier("measurement_basis", "length overall"),),
        source_record_key=stable_source_record_key(SOURCE_ID, "Q123-P2043-250.5"),
        source_id=SOURCE_ID,
        source_version=SOURCE_VERSION,
        license_id=LICENSE_ID,
        license_url=LICENSE_URL,
        retrieved_at=RETRIEVED_AT,
    )


def test_normalized_records_round_trip_through_typed_parquet(tmp_path: Path):
    records = [_concept(), _entity(), _assertion()]

    info = write_reference_snapshot((record for record in records), root=tmp_path)
    replayed = read_reference_snapshot(tmp_path, SOURCE_ID, info.id)

    assert replayed.info == info
    assert replayed.concepts == (_concept(),)
    assert replayed.entities == (_entity(),)
    assert replayed.assertions == (_assertion(),)
    assert info.rows == {"concepts": 1, "entities": 1, "assertions": 1}
    manifest = read_reference_manifest(tmp_path, SOURCE_ID)
    assert manifest["schema_version"] == 2
    assert manifest["latest"] == info.id


def test_reference_snapshot_writer_uses_bounded_parquet_batches(tmp_path: Path, monkeypatch):
    import pyarrow.parquet as pq

    row_counts = []
    original_writer = pq.ParquetWriter

    class TrackingWriter:
        def __init__(self, *args, **kwargs):
            self._writer = original_writer(*args, **kwargs)

        def write_table(self, table):
            row_counts.append(table.num_rows)
            self._writer.write_table(table)

        def close(self):
            self._writer.close()

    monkeypatch.setattr(pq, "ParquetWriter", TrackingWriter)

    def records():
        for index in range(2_001):
            yield ReferenceEntity(
                entity_kind="vehicle_model",
                external_ids=(ReferenceIdentifier("wikidata", f"Q{index + 1}"),),
                names=(ReferenceLabel("en", f"Example model {index}"),),
                source_record_key=stable_source_record_key(SOURCE_ID, f"Q{index + 1}"),
                source_id=SOURCE_ID,
                source_version=SOURCE_VERSION,
                license_id=LICENSE_ID,
                license_url=LICENSE_URL,
                retrieved_at=RETRIEVED_AT,
            )

    info = write_reference_snapshot(records(), root=tmp_path)

    assert info.rows["entities"] == 2_001
    assert row_counts == [1_000, 1_000, 1]


def test_repeated_normalized_snapshot_is_idempotent(tmp_path: Path):
    records = [_concept(), _entity(), _assertion()]

    first = write_reference_snapshot(records, root=tmp_path)
    repeated = write_reference_snapshot(list(reversed(records)), root=tmp_path)

    assert repeated.id == first.id
    assert not repeated.created
    assert len(read_reference_manifest(tmp_path, SOURCE_ID)["snapshots"]) == 1


def test_normalized_snapshot_replay_checks_content_hash(tmp_path: Path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    info = write_reference_snapshot([_entity()], root=tmp_path)
    entity_path = tmp_path / info.paths["entities"]
    table = pq.read_table(entity_path)
    column = table.schema.get_field_index("entity_kind")
    table = table.set_column(column, "entity_kind", pa.array(["design_class"]))
    pq.write_table(table, entity_path)

    with pytest.raises(ReferenceError, match="content hash does not match"):
        read_reference_snapshot(tmp_path, SOURCE_ID, info.id)


def test_reference_snapshot_iterator_reads_in_bounded_batches(tmp_path: Path, monkeypatch):
    import pyarrow.parquet as pq

    info = write_reference_snapshot([_entity(), _concept(), _assertion()], root=tmp_path)
    original_parquet_file = pq.ParquetFile
    observed_batch_sizes = []

    class TrackingParquetFile:
        def __init__(self, *args, **kwargs):
            self._file = original_parquet_file(*args, **kwargs)
            self.schema_arrow = self._file.schema_arrow
            self.metadata = self._file.metadata

        def iter_batches(self, *, batch_size):
            observed_batch_sizes.append(batch_size)
            yield from self._file.iter_batches(batch_size=batch_size)

    monkeypatch.setattr(pq, "ParquetFile", TrackingParquetFile)
    monkeypatch.setattr(
        pq, "read_table", lambda *_args, **_kwargs: pytest.fail("read_table is unbounded")
    )

    records = tuple(iter_reference_snapshot_records(tmp_path, SOURCE_ID, info.id, batch_size=1))

    assert {type(record) for record in records} == {
        ReferenceConcept,
        ReferenceEntity,
        ReferenceAssertion,
    }
    assert observed_batch_sizes == [1, 1, 1]


def test_exact_duplicate_rows_collapse_and_conflicts_fail(tmp_path: Path):
    entity = _entity()
    info = write_reference_snapshot([entity, entity], root=tmp_path)
    assert info.rows["entities"] == 1

    conflicting = ReferenceEntity(
        **{
            **entity.__dict__,
            "names": (ReferenceLabel("en", "Different model"),),
        }
    )
    with pytest.raises(ReferenceError, match="conflicting entities rows"):
        write_reference_snapshot([entity, conflicting], root=tmp_path / "conflict")


def test_snapshot_rejects_mixed_source_versions(tmp_path: Path):
    concept = _concept()
    entity = ReferenceEntity(**{**_entity().__dict__, "source_version": "different-version"})

    with pytest.raises(ReferenceError, match="share source, version, and license"):
        write_reference_snapshot([concept, entity], root=tmp_path)


def test_assertion_requires_one_valid_object_form():
    with pytest.raises(ValueError, match="require datatype_iri or language"):
        ReferenceAssertion(
            subject="urn:model:1",
            predicate="https://example.org/vehicle#length",
            object_kind="literal",
            literal_value="10",
            source_record_key=stable_source_record_key(SOURCE_ID, "source-row"),
            source_id=SOURCE_ID,
            source_version=SOURCE_VERSION,
            license_id=LICENSE_ID,
            license_url=LICENSE_URL,
            retrieved_at=RETRIEVED_AT,
        )


def test_assertion_rejects_invalid_valid_time_order():
    with pytest.raises(ValueError, match="valid_from must be less than or equal"):
        ReferenceAssertion(
            subject="urn:model:1",
            predicate="https://example.org/vehicle#length",
            object_kind="entity",
            object_id="urn:value:1",
            valid_from="2025-01-01",
            valid_until="2020-01-01",
            source_record_key=stable_source_record_key(SOURCE_ID, "source-row"),
            source_id=SOURCE_ID,
            source_version=SOURCE_VERSION,
            license_id=LICENSE_ID,
            license_url=LICENSE_URL,
            retrieved_at=RETRIEVED_AT,
        )
