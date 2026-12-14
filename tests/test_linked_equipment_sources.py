"""Offline tests for linked-data equipment and maritime vocabulary adapters."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from foundry.reference import ReferenceAssertion, ReferenceConcept, ReferenceEntity
from foundry.reference_sources.linked_data import (
    DBPEDIA_SOURCE_ID,
    LinkedDataSourceError,
    build_dbpedia_sparql_url,
    parse_dbpedia_sparql_json,
    parse_skos_rdf,
    parse_xml_schema_vocabulary,
)

RETRIEVED_AT = "2026-12-10T00:00:00+00:00"


def test_skos_parser_preserves_iri_labels_and_broader_links() -> None:
    content = b"""
        @prefix skos: <http://www.w3.org/2004/02/skos/core#> .
        @prefix ex: <https://example.test/icst/> .
        ex:root a skos:Concept ; skos:notation "10" ;
            skos:prefLabel "Liquid bulk"@en .
        ex:tanker a skos:Concept ; skos:notation "11" ;
            skos:prefLabel "Oil tanker"@en ; skos:altLabel "Tanker"@en ;
            skos:broader ex:root ; skos:inScheme ex:scheme .
    """

    records = parse_skos_rdf(
        content,
        source_id="icst-com",
        source_version="test-v1",
        license_id="NOASSERTION",
        retrieved_at=RETRIEVED_AT,
        rdf_format="turtle",
    )

    assert len(records) == 2
    tanker = next(record for record in records if record.code == "11")
    assert tanker.concept_id == "https://example.test/icst/tanker"
    assert {label.value for label in tanker.labels} == {"Oil tanker", "Tanker"}
    assert tanker.broader_ids == ("https://example.test/icst/root",)
    assert tanker.source_record_key.startswith("urn:source-record:")


def test_xml_schema_parser_maps_named_cise_declarations_without_identity_claims() -> None:
    content = b"""
        <xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">
          <xs:element name="Vessel"><xs:annotation><xs:documentation>
            CISE vessel entity
          </xs:documentation></xs:annotation></xs:element>
          <xs:complexType name="Movement" />
          <xs:simpleType name="AssetKind">
            <xs:restriction base="xs:string">
              <xs:enumeration value="Vessel" />
              <xs:enumeration value="Aircraft" />
            </xs:restriction>
          </xs:simpleType>
        </xs:schema>
    """

    records = parse_xml_schema_vocabulary(
        content,
        source_id="emsa-cise",
        source_version="cise-test",
        license_id="NOASSERTION",
        retrieved_at=RETRIEVED_AT,
        scheme_id="urn:source:emsa-cise",
    )

    assert {record.code for record in records} >= {
        "Vessel",
        "Movement",
        "AssetKind",
        "value:Vessel",
        "value:Aircraft",
    }
    assert all(isinstance(record, ReferenceConcept) for record in records)
    assert all(record.source_id == "urn:source:emsa-cise" for record in records)


def test_dbpedia_parser_merges_labels_and_keeps_enrichment_assertions() -> None:
    content = json.dumps(
        {
            "head": {"vars": ["entity", "label", "abstract", "sameAs"]},
            "results": {
                "bindings": [
                    {
                        "entity": {
                            "type": "uri",
                            "value": "https://dbpedia.org/resource/Airbus_A320",
                        },
                        "label": {
                            "type": "literal",
                            "xml:lang": "en",
                            "value": "Airbus A320",
                        },
                        "abstract": {
                            "type": "literal",
                            "xml:lang": "en",
                            "value": "A family of jet airliners.",
                        },
                        "sameAs": {
                            "type": "uri",
                            "value": "https://www.wikidata.org/entity/Q123",
                        },
                    },
                    {
                        "entity": {
                            "type": "uri",
                            "value": "https://dbpedia.org/resource/Airbus_A320",
                        },
                        "label": {
                            "type": "literal",
                            "xml:lang": "fr",
                            "value": "Airbus A320",
                        },
                    },
                ]
            },
        }
    ).encode()

    records = parse_dbpedia_sparql_json(content, retrieved_at=RETRIEVED_AT)
    entities = [record for record in records if isinstance(record, ReferenceEntity)]
    assertions = [record for record in records if isinstance(record, ReferenceAssertion)]

    assert len(entities) == 1
    assert entities[0].source_id == DBPEDIA_SOURCE_ID
    assert {label.language for label in entities[0].names} == {"en", "fr"}
    assert {assertion.object_kind for assertion in assertions} == {"entity", "literal"}
    assert all(assertion.evidence_locator for assertion in assertions)


def test_linked_data_bounds_and_dbpedia_url_are_explicit() -> None:
    with pytest.raises(LinkedDataSourceError, match="DOCTYPE"):
        parse_xml_schema_vocabulary(
            b"<!DOCTYPE schema [<!ENTITY x 'x'>]><schema/>",
            source_id="emsa-cise",
            source_version="test",
            license_id="NOASSERTION",
            retrieved_at=RETRIEVED_AT,
        )

    url = build_dbpedia_sparql_url(
        query="SELECT ?entity WHERE { ?entity a <http://dbpedia.org/ontology/Aircraft> . }",
        max_rows=2,
    )
    assert "format=json" in url
    assert "LIMIT+2" in url


def test_linked_data_cli_replays_local_payload(tmp_path: Path) -> None:
    payload = tmp_path / "vocab.ttl"
    payload.write_text(
        "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .\n"
        '<https://example.test/c/1> a skos:Concept ; skos:prefLabel "Aircraft"@en .\n',
        encoding="utf-8",
    )
    root = tmp_path / "reference"
    result = subprocess.run(
        [
            sys.executable,
            "tools/ingest_global_equipment.py",
            "--source",
            "icst-com",
            "--path",
            str(payload),
            "--root",
            str(root),
            "--source-version",
            "icst-test",
            "--rdf-format",
            "turtle",
            "--retrieved-at",
            RETRIEVED_AT,
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert "icst-com:" in result.stdout
    assert list((root / "sources").rglob("manifest.json"))
