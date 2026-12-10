"""Offline tests for document-only equipment source evidence."""

from __future__ import annotations

import gzip
import json
import subprocess
import sys
from pathlib import Path

import pytest

from foundry.events import EventLog
from foundry.reference_sources.document_evidence import (
    DocumentEvidenceError,
    parse_document_manifest_csv,
    parse_document_manifest_json,
    parse_wikipedia_xml_dump,
)

RETRIEVED_AT = "2026-12-10T00:00:00+00:00"


def wikipedia_dump() -> bytes:
    """Build a small namespaced MediaWiki XML fixture."""
    return b"""
      <mediawiki xmlns="http://www.mediawiki.org/xml/export-0.11/">
        <page>
          <title>Example Aircraft</title>
          <id>101</id>
          <revision>
            <id>202</id>
            <timestamp>2026-12-09T12:00:00Z</timestamp>
            <text xml:space="preserve">An aircraft article.\n{{Infobox aircraft}}</text>
          </revision>
        </page>
      </mediawiki>
    """


def test_wikipedia_dump_parser_is_bounded_and_preserves_revision_text() -> None:
    records = parse_wikipedia_xml_dump(
        gzip.compress(wikipedia_dump()),
        source_version="enwiki-20261201",
        retrieved_at=RETRIEVED_AT,
    )

    assert len(records) == 1
    record = records[0]
    assert record.record_id == "page:101"
    assert record.revision_id == "202"
    assert record.revision_timestamp == "2026-12-09T12:00:00Z"
    assert record.text == "An aircraft article.\n{{Infobox aircraft}}"
    assert record.source_id == "urn:source:wikipedia-dump"
    assert record.content_hash


def test_document_manifests_preserve_rows_and_reject_conflicts() -> None:
    payload = json.dumps(
        {
            "documents": [
                {
                    "record_id": "report-1",
                    "title": "Transfer register",
                    "uri": "https://example.test/report-1",
                    "text": "Supplier; recipient; designation",
                }
            ]
        }
    ).encode()
    records = parse_document_manifest_json(
        payload,
        source_id="sipri-arms-transfers",
        source_version="sipri-test",
        license_id="NOASSERTION",
        retrieved_at=RETRIEVED_AT,
    )
    assert records[0].text == "Supplier; recipient; designation"
    assert records[0].source_record_key.startswith("urn:source-record:")

    csv_records = parse_document_manifest_csv(
        b"record_id,title,uri\nrow-1,UN report,https://example.test/un-report\n",
        source_id="unroca",
        source_version="unroca-test",
        license_id="NOASSERTION",
        retrieved_at=RETRIEVED_AT,
    )
    assert csv_records[0].title == "UN report"
    with pytest.raises(DocumentEvidenceError, match="conflicting duplicate"):
        parse_document_manifest_json(
            json.dumps(
                {
                    "documents": [
                        {
                            "record_id": "same",
                            "title": "one",
                            "uri": "https://example.test/one",
                        },
                        {
                            "record_id": "same",
                            "title": "two",
                            "uri": "https://example.test/two",
                        },
                    ]
                }
            ).encode(),
            source_id="unroca",
            source_version="unroca-test",
            license_id="NOASSERTION",
            retrieved_at=RETRIEVED_AT,
        )


def test_document_cli_archives_evidence_and_registers_only_documents(tmp_path: Path) -> None:
    payload = tmp_path / "dump.xml.gz"
    payload.write_bytes(gzip.compress(wikipedia_dump()))
    root = tmp_path / "reference"
    event_log = tmp_path / "events.jsonl"
    result = subprocess.run(
        [
            sys.executable,
            "tools/ingest_equipment_documents.py",
            "--source",
            "wikipedia-dump",
            "--path",
            str(payload),
            "--root",
            str(root),
            "--output",
            str(tmp_path / "evidence.jsonl"),
            "--event-log",
            str(event_log),
            "--retrieved-at",
            RETRIEVED_AT,
            "--include-text",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    output = json.loads((tmp_path / "evidence.jsonl").read_text().splitlines()[0])
    assert output["record_id"] == "page:101"
    assert output["text"].startswith("An aircraft article")
    events = EventLog(event_log).read_all()
    assert [event.event_type for event in events] == ["DocumentRegistered"]


def test_sipri_redistribution_requires_an_explicit_clearance(tmp_path: Path) -> None:
    payload = b'{"documents":[{"record_id":"r","title":"t","uri":"https://example.test/r"}]}'
    source = tmp_path / "sipri.json"
    source.write_bytes(payload)
    result = subprocess.run(
        [
            sys.executable,
            "tools/ingest_equipment_documents.py",
            "--source",
            "sipri-arms-transfers",
            "--path",
            str(source),
            "--root",
            str(tmp_path / "reference"),
            "--allow-redistribution",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "explicit cleared --license-id" in result.stderr
