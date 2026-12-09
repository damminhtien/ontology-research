"""Versioned benchmark manifests and deterministic offline dataset loaders."""

from __future__ import annotations

import csv
import hashlib
import json
import random
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from foundry.evaluation.entity_resolution.protocols import (
    EntityRecord,
    EvaluationDataset,
    LabelSource,
    MatchLabel,
    PairLabel,
)


class DatasetUnavailable(RuntimeError):
    """Raised when a manifest is known but its licensed data is not local."""


@dataclass(frozen=True)
class DatasetManifest:
    """Validated metadata needed to reproduce one benchmark."""

    path: Path
    raw: Mapping[str, Any]

    @property
    def name(self) -> str:
        """Return the stable manifest dataset identifier."""
        return str(self.raw["dataset"])

    @property
    def version(self) -> str:
        """Return the pinned source/version string."""
        return str(self.raw["version"])

    @property
    def status(self) -> str:
        """Return the current local integration status."""
        return str(self.raw.get("status", "unknown"))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe manifest copy."""
        return dict(self.raw)


def _load_json(path: Path) -> dict[str, Any]:
    """Read one JSON object and validate the top-level type."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DatasetUnavailable(f"could not read manifest {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise DatasetUnavailable(f"manifest {path} must contain a JSON object")
    return value


def read_manifest(path: Path) -> DatasetManifest:
    """Read and validate required manifest fields without downloading data."""
    raw = _load_json(path)
    required = ("dataset", "version", "source", "license", "schema", "known_limitations")
    missing = [field for field in required if field not in raw]
    if missing:
        raise DatasetUnavailable(f"manifest {path} is missing required fields: {missing}")
    if not isinstance(raw["known_limitations"], list):
        raise DatasetUnavailable(f"manifest {path} known_limitations must be a list")
    return DatasetManifest(path=path, raw=raw)


def list_manifests(directory: Path) -> tuple[DatasetManifest, ...]:
    """Read all JSON manifests in lexical order."""
    return tuple(read_manifest(path) for path in sorted(directory.glob("*.json")))


def sha256_file(path: Path) -> str:
    """Hash a file in bounded chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_manifest_file(manifest: DatasetManifest, relative: str) -> Path:
    """Resolve a data file beneath the manifest directory."""
    path = (manifest.path.parent / relative).resolve()
    data_root = manifest.path.parent.parent.resolve()
    try:
        path.relative_to(data_root)
    except ValueError as exc:
        raise DatasetUnavailable(f"manifest path escapes its dataset root: {relative}") from exc
    return path


def verify_manifest_files(manifest: DatasetManifest) -> dict[str, str]:
    """Verify all checksum-pinned local loader files."""
    loader = manifest.raw.get("loader")
    if not isinstance(loader, dict):
        return {}
    files = loader.get("files", {})
    if not isinstance(files, dict):
        raise DatasetUnavailable(f"manifest {manifest.path} loader.files must be an object")
    observed: dict[str, str] = {}
    for relative, expected in sorted(files.items()):
        path = _resolve_manifest_file(manifest, str(relative))
        if not path.is_file():
            raise DatasetUnavailable(f"dataset file is not available: {path}")
        digest = sha256_file(path)
        if expected and digest != expected:
            raise DatasetUnavailable(
                f"checksum mismatch for {path}: expected {expected}, observed {digest}"
            )
        observed[str(relative)] = digest
    return observed


def _parse_datetime(value: Any) -> datetime | None:
    """Parse an ISO instant while normalizing naive values to UTC."""
    if value in (None, ""):
        return None
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return result.replace(tzinfo=result.tzinfo or UTC)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read non-empty JSON Lines objects with line-numbered errors."""
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DatasetUnavailable(f"invalid JSONL at {path}:{line_number}: {exc}") from exc
            if not isinstance(value, dict):
                raise DatasetUnavailable(f"JSONL row at {path}:{line_number} is not an object")
            rows.append(value)
    return rows


def _record_from_row(row: Mapping[str, Any]) -> EntityRecord:
    """Convert one manifest JSONL record to the typed contract."""
    return EntityRecord(
        record_id=str(row["record_id"]),
        source_id=str(row["source_id"]),
        entity_type=str(row["entity_type"]),
        attributes=dict(row.get("attributes") or {}),
        ontology_types=tuple(str(value) for value in row.get("ontology_types") or ()),
        relationships={
            str(predicate): tuple(str(target) for target in targets)
            for predicate, targets in (row.get("relationships") or {}).items()
        },
        valid_from=_parse_datetime(row.get("valid_from")),
        valid_until=_parse_datetime(row.get("valid_until")),
        evidence_quality=float(row.get("evidence_quality", 0.5)),
    )


def load_jsonl_dataset(manifest_path: Path) -> EvaluationDataset:
    """Load a checksum-pinned JSONL benchmark and its independent gold file."""
    manifest = read_manifest(manifest_path)
    loader = manifest.raw.get("loader")
    if not isinstance(loader, dict) or loader.get("kind") != "jsonl":
        raise DatasetUnavailable(f"manifest {manifest_path} does not define a JSONL loader")
    verify_manifest_files(manifest)
    records_path = _resolve_manifest_file(manifest, str(loader["records"]))
    labels_path = _resolve_manifest_file(manifest, str(loader["labels"]))
    clusters_path = _resolve_manifest_file(manifest, str(loader["clusters"]))
    records = tuple(_record_from_row(row) for row in _read_jsonl(records_path))
    labels = tuple(
        PairLabel(
            left_record_id=str(row["left_record_id"]),
            right_record_id=str(row["right_record_id"]),
            label=MatchLabel(str(row["label"])),
            source=LabelSource(str(row["source"])),
            split=str(row["split"]),
            evidence_ref=str(row["evidence_ref"]),
            rationale=str(row["rationale"]),
            cannot_link=bool(row.get("cannot_link", False)),
        )
        for row in _read_jsonl(labels_path)
    )
    clusters = _load_json(clusters_path)
    gold_clusters = {str(record_id): str(cluster_id) for record_id, cluster_id in clusters.items()}
    return EvaluationDataset(
        name=manifest.name,
        version=manifest.version,
        records=records,
        labels=labels,
        gold_clusters=gold_clusters,
        manifest=manifest.to_dict(),
    )


def load_febrl4_dataset(data_directory: Path, *, seed: int = 42) -> EvaluationDataset:
    """Load local FEBRL4 files with entity-disjoint deterministic splits."""
    paths = {name: data_directory / name for name in ("dataset4a.csv", "dataset4b.csv")}
    if any(not path.is_file() for path in paths.values()):
        missing = [path.as_posix() for path in paths.values() if not path.is_file()]
        raise DatasetUnavailable(f"FEBRL4 files are not available: {missing}")
    rows: list[EntityRecord] = []
    row_groups: dict[str, list[str]] = {}
    for side, filename in (("a", "dataset4a.csv"), ("b", "dataset4b.csv")):
        with paths[filename].open(encoding="utf-8", newline="") as handle:
            for index, raw in enumerate(csv.DictReader(handle, skipinitialspace=True)):
                row = {key.strip(): (value or "").strip() for key, value in raw.items()}
                source_record_id = row.pop("rec_id")
                parts = source_record_id.split("-")
                if len(parts) < 2 or parts[0] != "rec":
                    raise DatasetUnavailable(f"unexpected FEBRL4 rec_id: {source_record_id}")
                group_id = f"rec-{parts[1]}"
                record_id = f"febrl4-{side}-{index:05d}"
                identifiers = (
                    {"soc_sec_id": [row.pop("soc_sec_id", "")]} if row.get("soc_sec_id") else {}
                )
                row.pop("cluster", None)
                rows.append(
                    EntityRecord(
                        record_id=record_id,
                        source_id=f"febrl4-{side}",
                        entity_type="Person",
                        attributes={**row, "identifiers": identifiers},
                        evidence_quality=0.5,
                    )
                )
                row_groups.setdefault(group_id, []).append(record_id)
    if (
        len(rows) != 10_000
        or len(row_groups) != 5_000
        or any(len(ids) != 2 for ids in row_groups.values())
    ):
        raise DatasetUnavailable("FEBRL4 must contain 5,000 two-record entities")
    group_ids = sorted(row_groups)
    random.Random(seed).shuffle(group_ids)
    cut_train = int(len(group_ids) * 0.6)
    cut_validation = int(len(group_ids) * 0.8)
    split_by_group = {
        group_id: (
            "train" if index < cut_train else "validation" if index < cut_validation else "test"
        )
        for index, group_id in enumerate(group_ids)
    }
    labels = tuple(
        PairLabel(
            left_record_id=record_ids[0],
            right_record_id=record_ids[1],
            label=MatchLabel.MATCH,
            source=LabelSource.GOLD,
            split=split_by_group[group_id],
            evidence_ref=f"febrl4:{group_id}",
            rationale=(
                "official FEBRL4 rec_id grouping retained only as independent benchmark truth"
            ),
        )
        for group_id, record_ids in sorted(row_groups.items())
    )
    return EvaluationDataset(
        name="febrl4",
        version="splink_datasets@75876d806d9eff72072d21878150ee50a96d5f41",
        records=tuple(rows),
        labels=labels,
        gold_clusters={
            record_id: group_id for group_id, ids in row_groups.items() for record_id in ids
        },
        manifest={
            "dataset": "FEBRL4",
            "version": "splink_datasets@75876d806d9eff72072d21878150ee50a96d5f41",
            "files": {name: sha256_file(path) for name, path in paths.items()},
            "split_seed": seed,
        },
    )


def load_named_dataset(
    name: str,
    *,
    manifest_directory: Path,
    febrl4_directory: Path | None = None,
) -> EvaluationDataset:
    """Load an offline dataset or fail closed with its manifest status."""
    if name == "febrl4":
        manifest = read_manifest(manifest_directory / "febrl4.json")
        if manifest.status != "integrated":
            raise DatasetUnavailable(
                f"dataset {name} is not integrated ({manifest.status}); see {manifest.path}"
            )
        dataset = load_febrl4_dataset(febrl4_directory or Path("build/splink-evaluation/datasets"))
        expected_files = manifest.raw.get("files", {})
        if not isinstance(expected_files, Mapping):
            raise DatasetUnavailable(f"manifest {manifest.path} files must be an object")
        observed_files = dataset.manifest.get("files", {})
        for relative, metadata in sorted(expected_files.items()):
            expected = metadata.get("sha256") if isinstance(metadata, Mapping) else metadata
            observed = observed_files.get(relative) if isinstance(observed_files, Mapping) else None
            if expected and observed != expected:
                raise DatasetUnavailable(
                    f"checksum mismatch for {relative}: expected {expected}, observed {observed}"
                )
        return EvaluationDataset(
            name=dataset.name,
            version=dataset.version,
            records=dataset.records,
            labels=dataset.labels,
            gold_clusters=dataset.gold_clusters,
            manifest={**manifest.to_dict(), "observed_files": dict(observed_files)},
        )
    manifest_path = manifest_directory / f"{name}.json"
    manifest = read_manifest(manifest_path)
    if manifest.status not in {"offline_fixture", "integrated"}:
        raise DatasetUnavailable(
            f"dataset {name} is manifest-only ({manifest.status}); see {manifest.path}"
        )
    return load_jsonl_dataset(manifest_path)
