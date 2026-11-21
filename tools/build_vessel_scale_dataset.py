#!/usr/bin/env python3
"""Build a source-pinned vessel record corpus outside the repository."""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import re
import sqlite3
import sys
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

REPO_ROOT = Path(__file__).resolve().parents[1]
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

DATASET_ID = "vessel-source-record-scale-v1"
_FIELD_ALIASES = {
    "imo": ("imo", "imonumber", "imonumberofship", "shipimonumber"),
    "mmsi": ("mmsi", "maritimemobileserviceidentity"),
    "callsign": ("callsign", "radiocallsign", "shipcallsign"),
    "name": ("shipname", "vesselname", "name", "shipstationname"),
    "flag": ("flag", "flagstate", "countryofflag"),
    "ship_type": ("shiptype", "vesseltype", "typeofship"),
    "year_built": ("yearbuilt", "yearofbuild", "built"),
    "source_observed_from": ("firstobservation", "firstobserved", "observedfrom"),
    "source_observed_until": ("lastobservation", "lastobserved", "observeduntil"),
}


def _file_sha256(path: Path) -> str:
    """Hash one source file without loading it into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_sha256(value: object) -> str:
    """Hash one canonical JSON value."""
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _normal_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    """Normalize source field names once per row."""
    return {_normal_header(key): value for key, value in row.items()}


def _field(normalized_row: dict[str, Any], aliases: tuple[str, ...]) -> str | None:
    for alias in aliases:
        value = normalized_row.get(alias)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _open_text_csv(path: Path) -> tuple[TextIO, Any]:
    """Open CSV or TSV input, including gzip and zip containers."""
    if path.suffix.casefold() == ".zip":
        archive = zipfile.ZipFile(path)
        candidates = [
            name for name in archive.namelist() if name.casefold().endswith((".csv", ".tsv"))
        ]
        if len(candidates) != 1:
            archive.close()
            raise ValueError(
                f"{path} must contain exactly one CSV/TSV member; found {len(candidates)}"
            )
        binary = archive.open(candidates[0])
        return io.TextIOWrapper(binary, encoding="utf-8-sig", newline=""), archive
    if path.name.casefold().endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8-sig", newline=""), None
    return path.open("r", encoding="utf-8-sig", newline=""), None


def _iter_source(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    """Stream CSV/TSV, zipped CSV/TSV, or JSONL source records."""
    if path.suffix.casefold() in {".jsonl", ".ndjson"} or path.name.casefold().endswith(
        (".jsonl.gz", ".ndjson.gz")
    ):
        opener = gzip.open if path.name.casefold().endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8-sig") as source:
            for row_number, line in enumerate(source, start=1):
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError(f"{path} line {row_number} is not a JSON object")
                yield row_number, row
        return

    if path.suffix.casefold() not in {".csv", ".tsv", ".zip"} and not path.name.casefold().endswith(
        (".csv.gz", ".tsv.gz")
    ):
        raise ValueError(f"unsupported source format: {path.suffix or path.name}")
    handle, archive = _open_text_csv(path)
    delimiter = "\t" if path.name.casefold().endswith((".tsv", ".tsv.gz")) else ","
    if path.suffix.casefold() == ".zip":
        member_names = [
            name for name in archive.namelist() if name.casefold().endswith((".csv", ".tsv"))
        ]
        delimiter = "\t" if member_names[0].casefold().endswith(".tsv") else ","
    reader = csv.DictReader(handle, delimiter=delimiter)
    try:
        for row_number, row in enumerate(reader, start=2):
            yield row_number, {str(key): value for key, value in row.items() if key is not None}
    finally:
        handle.close()
        if archive is not None:
            archive.close()


def _source_spec(value: str) -> tuple[str, Path]:
    """Parse the ``SOURCE_ID=PATH`` command-line format."""
    source_id, separator, path_text = value.partition("=")
    if not separator or not source_id.strip() or not path_text.strip():
        raise argparse.ArgumentTypeError("source must use SOURCE_ID=PATH")
    return source_id.strip(), Path(path_text).expanduser().resolve()


def _normalized_record(
    *, source_id: str, source_sha256: str, row_number: int, raw: dict[str, Any]
) -> dict[str, Any]:
    """Preserve raw source evidence and extract identifiers without merging."""
    normalized = _normalize_row(raw)
    raw_hash = _json_sha256(raw)
    row_key = hashlib.sha256(f"{source_sha256}:{row_number}".encode("ascii")).hexdigest()
    identifiers = {
        name: value
        for name, aliases in (
            ("imo", _FIELD_ALIASES["imo"]),
            ("mmsi", _FIELD_ALIASES["mmsi"]),
            ("callsign", _FIELD_ALIASES["callsign"]),
        )
        if (value := _field(normalized, aliases)) is not None
    }
    attributes = {
        name: value
        for name, aliases in _FIELD_ALIASES.items()
        if name not in {"imo", "mmsi", "callsign"}
        if (value := _field(normalized, aliases)) is not None
    }
    return {
        "source_record_key": f"urn:sha256:{row_key}",
        "source_record_sha256": raw_hash,
        "source_id": source_id,
        "source_evidence": {
            "file_sha256": source_sha256,
            "row_number": row_number,
            "locator": f"row:{row_number}",
        },
        "identifiers": identifiers,
        "attributes": attributes,
        "valid_time_status": "not_adjudicated",
        "raw_record": raw,
    }


def _new_count_index(path: Path) -> sqlite3.Connection:
    """Create a temporary disk-backed distinct-identifier counter."""
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode = OFF")
    connection.execute("PRAGMA synchronous = OFF")
    connection.execute("CREATE TABLE imo (value TEXT PRIMARY KEY) WITHOUT ROWID")
    connection.execute("CREATE TABLE mmsi (value TEXT PRIMARY KEY) WITHOUT ROWID")
    return connection


def build_dataset(
    sources: list[tuple[str, Path]],
    output_dir: Path,
    *,
    target_records: int = 1_000_000,
) -> dict[str, Any]:
    """Stream real, pinned source files into a bounded-memory corpus.

    ``target_records`` is an upper bound. A shortfall is recorded in the manifest
    so the observed crawl size stays measurable without fabricated rows.
    """
    if target_records < 1:
        raise ValueError("target_records must be positive")
    if not sources:
        raise ValueError("at least one source is required")
    if len({source_id for source_id, _path in sources}) != len(sources):
        raise ValueError("source identifiers must be unique")
    for _source_id, path in sources:
        if not path.is_file():
            raise FileNotFoundError(path)

    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "vessel-source-records.jsonl.gz"
    manifest_path = output_dir / "manifest.json"
    if output_path.exists() or manifest_path.exists():
        raise FileExistsError(f"refusing to overwrite an existing dataset in {output_dir}")

    source_metadata = [
        {
            "source_id": source_id,
            "path": str(path),
            "sha256": _file_sha256(path),
        }
        for source_id, path in sources
    ]
    output_tmp = output_dir / ".vessel-source-records.jsonl.gz.tmp"
    counter_tmp = output_dir / ".identifier-counts.sqlite.tmp"
    counts_connection: sqlite3.Connection | None = None
    source_counts = {source_id: 0 for source_id, _path in sources}
    total = 0
    imo_count = 0
    mmsi_count = 0
    source_hashes = {item["source_id"]: item["sha256"] for item in source_metadata}
    truncated_source: str | None = None
    truncated_row: int | None = None
    try:
        counts_connection = _new_count_index(counter_tmp)
        with (
            output_tmp.open("wb") as raw_output,
            gzip.GzipFile(fileobj=raw_output, mode="wb", filename="", mtime=0) as compressed,
        ):
            for source_id, path in sources:
                for row_number, raw in _iter_source(path):
                    record = _normalized_record(
                        source_id=source_id,
                        source_sha256=source_hashes[source_id],
                        row_number=row_number,
                        raw=raw,
                    )
                    encoded = json.dumps(
                        record, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                    ).encode("utf-8")
                    compressed.write(encoded + b"\n")
                    total += 1
                    source_counts[source_id] += 1
                    truncated_source = source_id
                    truncated_row = row_number
                    identifiers = record["identifiers"]
                    if identifiers.get("imo"):
                        imo_count += 1
                        counts_connection.execute(
                            "INSERT OR IGNORE INTO imo(value) VALUES (?)",
                            (identifiers["imo"],),
                        )
                    if identifiers.get("mmsi"):
                        mmsi_count += 1
                        counts_connection.execute(
                            "INSERT OR IGNORE INTO mmsi(value) VALUES (?)",
                            (identifiers["mmsi"],),
                        )
                    if total == target_records:
                        break
                if total == target_records:
                    break
        counts_connection.commit()
        unique_imo = counts_connection.execute("SELECT count(*) FROM imo").fetchone()[0]
        unique_mmsi = counts_connection.execute("SELECT count(*) FROM mmsi").fetchone()[0]
        counts_connection.close()
        counts_connection = None
        output_tmp.replace(output_path)
        output_sha256 = _file_sha256(output_path)
        manifest = {
            "dataset_id": DATASET_ID,
            "schema_version": 1,
            "created_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "record_semantics": (
                "source records remain distinct; no source rows are merged into "
                "canonical identities"
            ),
            "target_records": target_records,
            "target_met": total >= target_records,
            "record_count": total,
            "unique_imo_count": unique_imo,
            "unique_mmsi_count": unique_mmsi,
            "records_with_imo": imo_count,
            "records_with_mmsi": mmsi_count,
            "duplicate_imo_records": imo_count - unique_imo,
            "duplicate_mmsi_records": mmsi_count - unique_mmsi,
            "source_record_counts": source_counts,
            "sources": source_metadata,
            "selection": {
                "source_order": [source_id for source_id, _path in sources],
                "last_included_source_id": truncated_source,
                "last_included_source_row": truncated_row,
            },
            "valid_time_policy": (
                "Source observation timestamps are preserved as observations; they are not "
                "converted into assertion valid-time intervals. Valid time remains unadjudicated."
            ),
            "output": {
                "file": output_path.name,
                "bytes": output_path.stat().st_size,
                "sha256": output_sha256,
            },
        }
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return manifest
    except Exception:
        output_tmp.unlink(missing_ok=True)
        output_path.unlink(missing_ok=True)
        manifest_path.unlink(missing_ok=True)
        raise
    finally:
        if counts_connection is not None:
            counts_connection.close()
        counter_tmp.unlink(missing_ok=True)


def main() -> int:
    """Build a source-record corpus and write its manifest outside Git."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        action="append",
        type=_source_spec,
        required=True,
        metavar="SOURCE_ID=PATH",
        help="pin one input file; repeat to concatenate additional registries",
    )
    parser.add_argument("--target-records", type=int, default=1_000_000)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("/Users/macbook/Data/ontology-research/evaluations/vessel-scale-v1/corpus"),
    )
    args = parser.parse_args()
    try:
        manifest = build_dataset(
            args.source,
            args.output_dir,
            target_records=args.target_records,
        )
    except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
    print(
        json.dumps(
            {
                "manifest": str(args.output_dir / "manifest.json"),
                "records": manifest["record_count"],
                "target_met": manifest["target_met"],
                "unique_imo": manifest["unique_imo_count"],
                "unique_mmsi": manifest["unique_mmsi_count"],
                "sha256": manifest["output"]["sha256"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
