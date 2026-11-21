"""Tests for streaming and provenance-preserving vessel corpus construction."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from tools.build_vessel_scale_dataset import build_dataset


def test_build_dataset_preserves_source_records_and_stable_identifiers(tmp_path: Path) -> None:
    csv_path = tmp_path / "itu-export.csv"
    csv_path.write_text(
        "IMO Number,Vessel Name,MMSI,First Observation,Last Observation\n"
        "1000019,LADY K II,235095435,2020-01-01,2024-12-31\n"
        "1000019,LADY K II,235095435,2021-01-01,2025-01-01\n",
        encoding="utf-8",
    )
    jsonl_path = tmp_path / "registry.jsonl"
    jsonl_path.write_text(
        json.dumps({"imo": "1000021", "ship_name": "MONTKAJ", "mmsi": "319904000"}) + "\n",
        encoding="utf-8",
    )

    sources = [("itu-list-v", csv_path), ("registry", jsonl_path)]
    first = build_dataset(sources, tmp_path / "corpus-a", target_records=3)
    second = build_dataset(sources, tmp_path / "corpus-b", target_records=3)

    assert first["record_count"] == 3
    assert first["unique_imo_count"] == 2
    assert first["duplicate_imo_records"] == 1
    assert first["source_record_counts"] == {"itu-list-v": 2, "registry": 1}
    assert first["output"]["sha256"] == second["output"]["sha256"]

    corpus = tmp_path / "corpus-a" / "vessel-source-records.jsonl.gz"
    with gzip.open(corpus, "rt", encoding="utf-8") as stream:
        records = [json.loads(line) for line in stream]
    assert len(records) == 3
    assert records[0]["identifiers"]["imo"] == "1000019"
    assert records[0]["attributes"]["source_observed_from"] == "2020-01-01"
    assert records[0]["valid_time_status"] == "not_adjudicated"
    assert records[0]["source_evidence"]["row_number"] == 2
    assert records[0]["source_record_key"] != records[1]["source_record_key"]


def test_build_dataset_publishes_real_shortfall_in_manifest(tmp_path: Path) -> None:
    source = tmp_path / "small.csv"
    source.write_text("imo,ship_name\n1000019,LADY K II\n", encoding="utf-8")
    output = tmp_path / "corpus"

    manifest = build_dataset([("fixture", source)], output, target_records=2)

    assert manifest["record_count"] == 1
    assert manifest["target_met"] is False
    assert manifest["unique_imo_count"] == 1
    assert "synthetic_policy" not in manifest
    with gzip.open(output / "vessel-source-records.jsonl.gz", "rt", encoding="utf-8") as stream:
        row = json.loads(next(stream))
    assert row["source_id"] == "fixture"
    assert "synthetic" not in row
