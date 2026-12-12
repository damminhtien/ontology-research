"""Versioned benchmark manifests and deterministic offline dataset loaders."""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import random
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from typing import Any

from foundry.evaluation.entity_resolution.alignment import (
    AlignmentDataset,
    AlignmentFold,
    AlignmentLink,
    OpenWorldAlignmentDataset,
    parse_alignment_links,
    parse_dbp2_graph,
    parse_openea_graph,
)
from foundry.evaluation.entity_resolution.mappings import (
    CrossVocabularyMapping,
    MappingEvidence,
    MappingKind,
    MappingRelation,
    MappingReview,
    MappingStatus,
    ReviewRole,
    SchemaAssertion,
    SemanticConstraint,
    ValidatedMappingCatalog,
)
from foundry.evaluation.entity_resolution.protocols import (
    EntityRecord,
    EvaluationDataset,
    LabelSource,
    MatchLabel,
    PairKey,
    PairLabel,
    canonical_pair,
)

DEFAULT_EXTERNAL_DATA_DIRECTORY = (
    Path(__file__).resolve().parents[3] / "build" / "entity-resolution" / "data"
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


def _resolve_data_file(data_directory: Path, relative: str) -> Path:
    """Resolve an externally downloaded file without allowing path traversal."""
    root = data_directory.resolve()
    path = (root / relative).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise DatasetUnavailable(f"dataset file escapes its data directory: {relative}") from exc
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


def verify_data_files(
    manifest: DatasetManifest,
    data_directory: Path,
) -> dict[str, str]:
    """Verify checksum-pinned files in an external, non-versioned data directory."""
    loader = manifest.raw.get("loader")
    if not isinstance(loader, dict):
        return {}
    files = loader.get("files", {})
    if not isinstance(files, dict):
        raise DatasetUnavailable(f"manifest {manifest.path} loader.files must be an object")
    if not data_directory.is_dir():
        raise DatasetUnavailable(f"dataset data directory is not available: {data_directory}")
    observed: dict[str, str] = {}
    for relative, expected in sorted(files.items()):
        path = _resolve_data_file(data_directory, str(relative))
        if not path.is_file():
            raise DatasetUnavailable(f"dataset file is not available: {path}")
        digest = sha256_file(path)
        expected_hash = expected.get("sha256") if isinstance(expected, Mapping) else expected
        if expected_hash and digest != expected_hash:
            raise DatasetUnavailable(
                f"checksum mismatch for {path}: expected {expected_hash}, observed {digest}"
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


def _optional_mapping_relation(value: Any) -> MappingRelation | None:
    """Parse an optional relation while preserving unresolved mappings."""
    return None if value in (None, "") else MappingRelation(str(value))


def _load_mapping_catalog(
    manifest: DatasetManifest,
    mapping_config: Mapping[str, Any],
) -> ValidatedMappingCatalog:
    """Load and validate a mapping catalog declared by one dataset manifest."""
    required_paths = (
        "mappings",
        "evidence",
        "reviews",
        "schema_assertions",
        "semantic_constraints",
    )
    missing = [name for name in required_paths if not mapping_config.get(name)]
    if missing:
        raise DatasetUnavailable(f"mapping catalog is missing files: {missing}")
    mappings = tuple(
        CrossVocabularyMapping(
            mapping_id=str(row["mapping_id"]),
            kind=MappingKind(str(row["kind"])),
            source_vocabulary=str(row["source_vocabulary"]),
            source_term=str(row["source_term"]),
            target_vocabulary=str(row["target_vocabulary"]),
            target_term=str(row["target_term"]),
            relation=_optional_mapping_relation(row.get("relation")),
            validation_status=MappingStatus(str(row["validation_status"])),
            split=str(row["split"]),
            evidence_refs=tuple(str(value) for value in row.get("evidence_refs") or ()),
            reviewer_refs=tuple(str(value) for value in row.get("reviewer_refs") or ()),
            rationale=str(row["rationale"]),
        )
        for row in _read_jsonl(_resolve_manifest_file(manifest, str(mapping_config["mappings"])))
    )
    evidence = {}
    for row in _read_jsonl(_resolve_manifest_file(manifest, str(mapping_config["evidence"]))):
        item = MappingEvidence(
            evidence_id=str(row["evidence_id"]),
            side=str(row["side"]),
            source_id=str(row["source_id"]),
            source_version=str(row["source_version"]),
            license_id=str(row["license_id"]),
            source_url=str(row["source_url"]),
            locator=str(row["locator"]),
            retrieved_at=str(row["retrieved_at"]),
            content_sha256=str(row["content_sha256"]),
        )
        evidence[item.evidence_id] = item
    reviews = tuple(
        MappingReview(
            review_id=str(row["review_id"]),
            mapping_id=str(row["mapping_id"]),
            reviewer_id=str(row["reviewer_id"]),
            role=ReviewRole(str(row["role"])),
            decision=MappingStatus(str(row["decision"])),
            relation=_optional_mapping_relation(row.get("relation")),
            evidence_refs=tuple(str(value) for value in row.get("evidence_refs") or ()),
            rationale=str(row["rationale"]),
        )
        for row in _read_jsonl(_resolve_manifest_file(manifest, str(mapping_config["reviews"])))
    )
    schema_assertions = tuple(
        SchemaAssertion(
            vocabulary=str(row["vocabulary"]),
            subject=str(row["subject"]),
            relation=str(row["relation"]),
            object_term=str(row["object_term"]),
            evidence_refs=tuple(str(value) for value in row.get("evidence_refs") or ()),
        )
        for row in _read_jsonl(
            _resolve_manifest_file(manifest, str(mapping_config["schema_assertions"]))
        )
    )
    semantic_constraints = tuple(
        SemanticConstraint(
            left_record_id=str(row["left_record_id"]),
            right_record_id=str(row["right_record_id"]),
            evidence_refs=tuple(str(value) for value in row.get("evidence_refs") or ()),
            basis=str(row["basis"]),
            source=str(row["source"]),
        )
        for row in _read_jsonl(
            _resolve_manifest_file(manifest, str(mapping_config["semantic_constraints"]))
        )
    )
    return ValidatedMappingCatalog(
        mappings=tuple(sorted(mappings, key=lambda item: item.mapping_id)),
        evidence=evidence,
        reviews=tuple(sorted(reviews, key=lambda item: item.review_id)),
        schema_assertions=tuple(
            sorted(schema_assertions, key=lambda item: (item.vocabulary, item.subject))
        ),
        semantic_constraints=tuple(sorted(semantic_constraints, key=lambda item: item.pair)),
        metadata=dict(mapping_config.get("metadata") or {}),
    )


def _read_gzip_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read gzip-compressed JSON Lines with the same strict contract as JSONL."""
    rows: list[dict[str, Any]] = []
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DatasetUnavailable(
                    f"invalid gzip JSONL at {path}:{line_number}: {exc}"
                ) from exc
            if not isinstance(value, dict):
                raise DatasetUnavailable(f"gzip JSONL row at {path}:{line_number} is not an object")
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
    mapping_config = loader.get("mapping_catalog")
    mapping_catalog = (
        _load_mapping_catalog(manifest, mapping_config)
        if isinstance(mapping_config, Mapping)
        else None
    )
    return EvaluationDataset(
        name=manifest.name,
        version=manifest.version,
        records=records,
        labels=labels,
        gold_clusters=gold_clusters,
        manifest=manifest.to_dict(),
        mapping_catalog=mapping_catalog,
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


def _wdc_record(row: Mapping[str, Any], side: str) -> tuple[EntityRecord, str]:
    """Convert one WDC pair side without exposing the publisher cluster as a feature."""
    raw_id = row.get(f"id_{side}")
    raw_cluster = row.get(f"cluster_id_{side}")
    if raw_id in (None, "") or raw_cluster in (None, ""):
        raise DatasetUnavailable(f"WDC Products row is missing id or cluster_id for side {side}")
    record_id = f"wdc-{raw_id}"
    attributes = {
        "name": row.get(f"title_{side}") or "",
        "description": row.get(f"description_{side}"),
        "brand": row.get(f"brand_{side}"),
        "price": row.get(f"price_{side}"),
        "priceCurrency": row.get(f"priceCurrency_{side}"),
    }
    return (
        EntityRecord(
            record_id=record_id,
            source_id="wdc-products",
            entity_type="Product",
            attributes=attributes,
            evidence_quality=0.5,
        ),
        str(raw_cluster),
    )


def load_wdc_products_dataset(
    manifest_path: Path,
    data_directory: Path,
) -> EvaluationDataset:
    """Load one official WDC Products pairwise configuration.

    WDC's pairwise benchmark is a sampled evaluation universe.  The loader
    therefore keeps the publisher's pair IDs as the only pair universe and
    never treats every combination of offers as an observed negative.
    """
    manifest = read_manifest(manifest_path)
    loader = manifest.raw.get("loader")
    if not isinstance(loader, dict) or loader.get("kind") != "wdc_products_pairwise":
        raise DatasetUnavailable(f"manifest {manifest_path} does not define a WDC pairwise loader")
    observed_files = verify_data_files(manifest, data_directory)
    split_files = loader.get("split_files")
    if not isinstance(split_files, dict) or set(split_files) != {"train", "validation", "test"}:
        raise DatasetUnavailable("WDC loader.split_files must define train, validation, and test")

    records: dict[str, EntityRecord] = {}
    clusters: dict[str, str] = {}
    labels: list[PairLabel] = []
    pair_universe: dict[str, set[tuple[str, str]]] = {split: set() for split in split_files}
    split_record_ids: dict[str, set[str]] = {split: set() for split in split_files}
    records_by_split: dict[str, set[str]] = {split: set() for split in split_files}

    for split in ("train", "validation", "test"):
        relative = str(split_files[split])
        path = _resolve_data_file(data_directory, relative)
        rows = _read_gzip_jsonl(path)
        for row in rows:
            if "pair_id" not in row or "label" not in row:
                raise DatasetUnavailable(f"WDC row in {path} is missing pair_id or label")
            left, left_cluster = _wdc_record(row, "left")
            right, right_cluster = _wdc_record(row, "right")
            for record, cluster in ((left, left_cluster), (right, right_cluster)):
                existing = records.get(record.record_id)
                if existing is not None and dict(existing.attributes) != dict(record.attributes):
                    raise DatasetUnavailable(
                        f"WDC offer {record.record_id} has conflicting attributes"
                    )
                records[record.record_id] = existing or record
                previous_cluster = clusters.setdefault(record.record_id, cluster)
                if previous_cluster != cluster:
                    raise DatasetUnavailable(
                        f"WDC offer {record.record_id} has conflicting clusters"
                    )
                split_record_ids[split].add(record.record_id)
                records_by_split[split].add(record.record_id)
            pair = canonical_pair(left.record_id, right.record_id)
            pair_universe[split].add(pair)
            labels.append(
                PairLabel(
                    left_record_id=left.record_id,
                    right_record_id=right.record_id,
                    label=(MatchLabel.MATCH if int(row["label"]) == 1 else MatchLabel.NON_MATCH),
                    source=LabelSource.SILVER,
                    split=split,
                    evidence_ref=f"wdc-products:{row['pair_id']}",
                    rationale=(
                        "official WDC Products pair label derived from publisher cluster IDs; "
                        "the cluster ID is retained only as independent evaluation truth"
                    ),
                )
            )

    train_clusters = {clusters[record_id] for record_id in records_by_split["train"]}
    validation_clusters = {clusters[record_id] for record_id in records_by_split["validation"]}
    test_clusters = {clusters[record_id] for record_id in records_by_split["test"]}
    if records_by_split["train"] & records_by_split["validation"]:
        raise DatasetUnavailable("WDC train and validation offer IDs overlap")
    if records_by_split["train"] & records_by_split["test"]:
        raise DatasetUnavailable("WDC train and test offer IDs overlap")
    if loader.get("require_test_entity_disjoint") and (
        train_clusters & test_clusters or validation_clusters & test_clusters
    ):
        raise DatasetUnavailable("WDC test entities overlap the development entities")
    observed_manifest = {
        **manifest.to_dict(),
        "observed_files": observed_files,
        "observed_statistics": {
            "records": len(records),
            "labels": len(labels),
            "pairs_by_split": {split: len(pairs) for split, pairs in pair_universe.items()},
            "clusters": len(set(clusters.values())),
        },
    }
    return EvaluationDataset(
        name=manifest.name,
        version=manifest.version,
        records=tuple(records[record_id] for record_id in sorted(records)),
        labels=tuple(labels),
        gold_clusters=clusters,
        manifest=observed_manifest,
        pair_universe=pair_universe,
        split_record_ids=split_record_ids,
    )


def _wdc_block_record(row: Mapping[str, Any], side: str) -> tuple[EntityRecord, str]:
    """Convert one WDC Block table row without exposing its cluster as a feature."""
    raw_id = str(row.get("id", "")).strip()
    raw_cluster = str(row.get("cluster_id", "")).strip()
    if not raw_id or not raw_cluster:
        raise DatasetUnavailable(f"WDC Block row is missing id or cluster_id for table {side}")
    record_id = f"wdc-block-{side}-{raw_id}"
    attributes = {
        "name": row.get("title") or "",
        "description": row.get("description") or "",
        "brand": row.get("brand") or "",
        "price": row.get("price") or "",
        "priceCurrency": row.get("pricecurrency") or "",
        "page_url": row.get("page_url") or "",
    }
    return (
        EntityRecord(
            record_id=record_id,
            source_id=f"wdc-block-{side}",
            entity_type="Product",
            attributes=attributes,
            evidence_quality=0.5,
        ),
        f"wdc-block-{side}-cluster-{raw_cluster}",
    )


def load_wdc_block_dataset(
    manifest_path: Path,
    data_directory: Path,
) -> EvaluationDataset:
    """Load one official WDC Block configuration and its split labels."""
    manifest = read_manifest(manifest_path)
    loader = manifest.raw.get("loader")
    if not isinstance(loader, dict) or loader.get("kind") != "wdc_block":
        raise DatasetUnavailable(f"manifest {manifest_path} does not define a WDC Block loader")
    observed_files = verify_data_files(manifest, data_directory)
    tables = loader.get("tables")
    split_files = loader.get("split_files")
    if not isinstance(tables, dict) or set(tables) != {"a", "b"}:
        raise DatasetUnavailable("WDC Block loader.tables must define table a and b")
    if not isinstance(split_files, dict) or set(split_files) != {"train", "validation", "test"}:
        raise DatasetUnavailable(
            "WDC Block loader.split_files must define train, validation, and test"
        )

    records: dict[str, EntityRecord] = {}
    clusters: dict[str, str] = {}
    for side in ("a", "b"):
        path = _resolve_data_file(data_directory, str(tables[side]))
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            required = {"id", "brand", "title", "description", "price", "cluster_id"}
            if not required <= set(reader.fieldnames or ()):
                raise DatasetUnavailable(f"WDC Block table {path} is missing required columns")
            for row in reader:
                record, cluster = _wdc_block_record(row, side)
                if record.record_id in records:
                    raise DatasetUnavailable(f"duplicate WDC Block record: {record.record_id}")
                records[record.record_id] = record
                clusters[record.record_id] = cluster

    labels: list[PairLabel] = []
    label_rows: dict[PairKey, list[tuple[str, int, str]]] = {}
    pair_universe: dict[str, set[PairKey]] = {split: set() for split in split_files}
    split_statistics: dict[str, dict[str, int]] = {}
    for split, filename in split_files.items():
        path = _resolve_data_file(data_directory, str(filename))
        row_count = 0
        positive_count = 0
        negative_count = 0
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            required = {"ltable_id", "rtable_id", "label", "pair_id"}
            if not required <= set(reader.fieldnames or ()):
                raise DatasetUnavailable(f"WDC Block split {path} is missing required columns")
            for row in reader:
                left_id = f"wdc-block-a-{str(row['ltable_id']).strip()}"
                right_id = f"wdc-block-b-{str(row['rtable_id']).strip()}"
                if left_id not in records or right_id not in records:
                    raise DatasetUnavailable(f"WDC Block split references unknown records: {row}")
                try:
                    label_value = int(str(row["label"]).strip())
                except ValueError as exc:
                    raise DatasetUnavailable(f"invalid WDC Block label in {path}: {row}") from exc
                if label_value not in (0, 1):
                    raise DatasetUnavailable(f"WDC Block labels must be 0 or 1: {row}")
                pair = canonical_pair(left_id, right_id)
                pair_universe[split].add(pair)
                label_rows.setdefault(pair, []).append((split, label_value, str(row["pair_id"])))
                row_count += 1
                if label_value:
                    positive_count += 1
                else:
                    negative_count += 1
        split_statistics[split] = {
            "labels": row_count,
            "positive": positive_count,
            "negative": negative_count,
        }
    split_priority = {"test": 0, "validation": 1, "train": 2}
    for pair, rows in sorted(label_rows.items()):
        if len({label_value for _, label_value, _ in rows}) != 1:
            raise DatasetUnavailable(f"WDC Block duplicate labels disagree for pair {pair}")
        split, label_value, pair_id = min(rows, key=lambda row: split_priority[row[0]])
        labels.append(
            PairLabel(
                left_record_id=pair[0],
                right_record_id=pair[1],
                label=MatchLabel.MATCH if label_value == 1 else MatchLabel.NON_MATCH,
                source=LabelSource.SILVER,
                split=split,
                evidence_ref=f"wdc-block:{pair_id}",
                rationale=(
                    "official WDC Block split label; duplicate pairs are assigned to the "
                    "highest-priority evaluation split without using cluster IDs as features"
                ),
            )
        )
    observed_manifest = {
        **manifest.to_dict(),
        "observed_files": observed_files,
        "observed_statistics": {
            "table_a_records": sum(record.source_id.endswith("-a") for record in records.values()),
            "table_b_records": sum(record.source_id.endswith("-b") for record in records.values()),
            "clusters": len(set(clusters.values())),
            "splits": split_statistics,
            "unique_labeled_pairs": len(labels),
            "overlapping_labeled_pairs": sum(len(rows) > 1 for rows in label_rows.values()),
        },
    }
    all_record_ids = frozenset(records)
    return EvaluationDataset(
        name=manifest.name,
        version=manifest.version,
        records=tuple(records[record_id] for record_id in sorted(records)),
        labels=tuple(labels),
        gold_clusters=clusters,
        manifest=observed_manifest,
        pair_universe=pair_universe,
        split_record_ids=dict.fromkeys(split_files, all_record_ids),
    )


_GEOGRAPHIC_SOURCE_NAMES = {
    "http://dbpedia.org/": "dbpedia",
    "http://rdf.freebase.com/": "freebase",
    "http://data.nytimes.com/": "nytimes",
    "http://sws.geonames.org/": "geonames",
}


def _geographic_source(value: Any) -> str:
    """Normalize the publisher's source URI for provenance and source scoping."""
    source = str(value or "").strip()
    return _GEOGRAPHIC_SOURCE_NAMES.get(source, source.rstrip("/").rsplit("/", 1)[-1])


def _stable_cluster_split(cluster_id: str, seed: int) -> str:
    """Assign a cluster to an entity-disjoint split using a stable hash."""
    digest = hashlib.sha256(f"{seed}:{cluster_id}".encode()).digest()
    bucket = int.from_bytes(digest[:2], "big") % 100
    return "train" if bucket < 60 else "validation" if bucket < 80 else "test"


def load_geographic_settlements_dataset(
    manifest_path: Path,
    data_directory: Path,
    *,
    split_seed: int = 42,
) -> EvaluationDataset:
    """Load GeoSet and create a deterministic entity-disjoint clustering split."""
    manifest = read_manifest(manifest_path)
    loader = manifest.raw.get("loader")
    if not isinstance(loader, dict) or loader.get("kind") != "geographic_settlements":
        raise DatasetUnavailable(
            f"manifest {manifest_path} does not define a geographic settlements loader"
        )
    observed_files = verify_data_files(manifest, data_directory)
    records_path = _resolve_data_file(data_directory, str(loader["records"]))
    clusters_path = _resolve_data_file(data_directory, str(loader["clusters"]))
    raw_records = _read_jsonl(records_path)
    records: dict[str, EntityRecord] = {}
    numeric_to_record: dict[str, str] = {}
    for row in raw_records:
        raw_id = str(row.get("id", "")).strip()
        data = row.get("data")
        if not raw_id or not isinstance(data, Mapping) or not str(data.get("label", "")).strip():
            raise DatasetUnavailable(f"invalid Geographic Settlements record in {records_path}")
        record_id = f"geoset-{raw_id}"
        if record_id in records:
            raise DatasetUnavailable(f"duplicate Geographic Settlements record ID: {raw_id}")
        attributes: dict[str, Any] = {"name": str(data["label"])}
        for field_name in ("lat", "lon"):
            if data.get(field_name) is not None:
                attributes[field_name] = data[field_name]
        source = _geographic_source(data.get("ontology"))
        records[record_id] = EntityRecord(
            record_id=record_id,
            source_id=f"geoset:{source}",
            entity_type="Settlement",
            attributes=attributes,
            evidence_quality=0.5,
        )
        numeric_to_record[raw_id] = record_id

    raw_clusters = _read_jsonl(clusters_path)
    assignments: dict[str, str] = {}
    cluster_members: dict[str, tuple[str, ...]] = {}
    singleton_conflicts: list[str] = []
    for index, row in enumerate(raw_clusters):
        data = row.get("data")
        members = data.get("clusteredVertices") if isinstance(data, Mapping) else None
        if not isinstance(members, list) or not members:
            raise DatasetUnavailable(f"invalid Geographic Settlements cluster at line {index + 1}")
        cluster_id = f"geoset-cluster-{index:04d}"
        member_ids = tuple(numeric_to_record.get(str(member)) for member in members)
        if any(member_id is None for member_id in member_ids):
            raise DatasetUnavailable("Geographic Settlements cluster references an unknown record")
        normalized_members = tuple(sorted({member_id for member_id in member_ids if member_id}))
        cluster_members[cluster_id] = normalized_members
        for record_id in normalized_members:
            previous_cluster = assignments.get(record_id)
            if previous_cluster is None:
                assignments[record_id] = cluster_id
                continue
            previous_members = cluster_members[previous_cluster]
            if len(normalized_members) == 1 and len(previous_members) > 1:
                singleton_conflicts.append(record_id)
                continue
            if len(previous_members) == 1 and len(normalized_members) > 1:
                assignments[record_id] = cluster_id
                singleton_conflicts.append(record_id)
                continue
            raise DatasetUnavailable(
                f"Geographic Settlements has overlapping non-singleton clusters for {record_id}"
            )

    if set(assignments) != set(records):
        missing = sorted(set(records) - set(assignments))
        raise DatasetUnavailable(f"Geographic Settlements clusters omit records: {missing[:3]}")
    effective_members: dict[str, list[str]] = {}
    for record_id, cluster_id in assignments.items():
        effective_members.setdefault(cluster_id, []).append(record_id)
    effective_members = {
        cluster_id: sorted(member_ids) for cluster_id, member_ids in effective_members.items()
    }
    gold_clusters = {
        record_id: cluster_id
        for cluster_id, member_ids in effective_members.items()
        for record_id in member_ids
    }
    split_by_cluster = {
        cluster_id: _stable_cluster_split(cluster_id, split_seed)
        for cluster_id in effective_members
    }
    split_record_ids: dict[str, set[str]] = {
        split: set() for split in ("train", "validation", "test")
    }
    labels: list[PairLabel] = []
    for cluster_id, member_ids in sorted(effective_members.items()):
        split = split_by_cluster[cluster_id]
        split_record_ids[split].update(member_ids)
        for left_id, right_id in combinations(member_ids, 2):
            labels.append(
                PairLabel(
                    left_record_id=left_id,
                    right_record_id=right_id,
                    label=MatchLabel.MATCH,
                    source=LabelSource.SILVER,
                    split=split,
                    evidence_ref=f"geographic-settlements:{cluster_id}",
                    rationale=(
                        "publisher perfect-match cluster; independently normalized here as "
                        "silver truth because no new manual adjudication was performed"
                    ),
                )
            )
    observed_manifest = {
        **manifest.to_dict(),
        "observed_files": observed_files,
        "observed_statistics": {
            "records": len(records),
            "source_counts": {
                source: sum(record.source_id == f"geoset:{source}" for record in records.values())
                for source in sorted(
                    {record.source_id.removeprefix("geoset:") for record in records.values()}
                )
            },
            "publisher_cluster_rows": len(raw_clusters),
            "effective_cluster_count": len(effective_members),
            "positive_pairs": len(labels),
            "singleton_overlap_resolution_record_ids": sorted(set(singleton_conflicts)),
            "split_seed": split_seed,
            "split_cluster_counts": {
                split: sum(value == split for value in split_by_cluster.values())
                for split in split_record_ids
            },
        },
    }
    return EvaluationDataset(
        name=manifest.name,
        version=manifest.version,
        records=tuple(records[record_id] for record_id in sorted(records)),
        labels=tuple(labels),
        gold_clusters=gold_clusters,
        manifest=observed_manifest,
        split_record_ids=split_record_ids,
    )


def load_openea_alignment_dataset(
    manifest_path: Path,
    data_directory: Path,
) -> AlignmentDataset:
    """Load a checksum-pinned OpenEA two-graph alignment release."""
    manifest = read_manifest(manifest_path)
    loader = manifest.raw.get("loader")
    if not isinstance(loader, dict) or loader.get("kind") != "openea_alignment":
        raise DatasetUnavailable(
            f"manifest {manifest_path} does not define an OpenEA alignment loader"
        )
    observed_files = verify_data_files(manifest, data_directory)
    paths = loader.get("paths")
    if not isinstance(paths, dict):
        raise DatasetUnavailable(f"manifest {manifest_path} loader.paths must be an object")
    required_paths = {
        "attr_triples_1",
        "attr_triples_2",
        "rel_triples_1",
        "rel_triples_2",
        "ent_links",
    }
    if set(paths) != required_paths:
        raise DatasetUnavailable(
            f"manifest {manifest_path} loader.paths must define {sorted(required_paths)}"
        )
    graph_left = parse_openea_graph(
        _resolve_data_file(data_directory, str(paths["attr_triples_1"])),
        _resolve_data_file(data_directory, str(paths["rel_triples_1"])),
        source_id="dbpedia",
    )
    graph_right = parse_openea_graph(
        _resolve_data_file(data_directory, str(paths["attr_triples_2"])),
        _resolve_data_file(data_directory, str(paths["rel_triples_2"])),
        source_id="wikidata",
    )
    links = parse_alignment_links(_resolve_data_file(data_directory, str(paths["ent_links"])))
    fold_numbers = loader.get("folds", (1, 2, 3, 4, 5))
    if not isinstance(fold_numbers, list) or not fold_numbers:
        raise DatasetUnavailable(f"manifest {manifest_path} loader.folds must be a non-empty list")
    fold_directory = str(loader.get("fold_directory", "721_5fold"))
    folds: dict[int, AlignmentFold] = {}
    for raw_number in fold_numbers:
        number = int(raw_number)
        split_paths = {
            split: _resolve_data_file(
                data_directory,
                f"{fold_directory}/{number}/{filename}",
            )
            for split, filename in (
                ("train", "train_links"),
                ("validation", "valid_links"),
                ("test", "test_links"),
            )
        }
        folds[number] = AlignmentFold(
            fold=number,
            train_links=parse_alignment_links(split_paths["train"]),
            validation_links=parse_alignment_links(split_paths["validation"]),
            test_links=parse_alignment_links(split_paths["test"]),
        )
    observed_manifest = {
        **manifest.to_dict(),
        "observed_files": observed_files,
        "observed_statistics": {
            "left_records": len(graph_left.records),
            "right_records": len(graph_right.records),
            "alignment_links": len(links),
            "attribute_triples": {
                "dbpedia": graph_left.attribute_triples,
                "wikidata": graph_right.attribute_triples,
            },
            "relation_triples": {
                "dbpedia": graph_left.relation_triples,
                "wikidata": graph_right.relation_triples,
            },
            "folds": {
                str(number): {
                    "train": len(fold.train_links),
                    "validation": len(fold.validation_links),
                    "test": len(fold.test_links),
                }
                for number, fold in sorted(folds.items())
            },
        },
    }
    return AlignmentDataset(
        name=manifest.name,
        version=manifest.version,
        left_records=graph_left.records,
        right_records=graph_right.records,
        links=links,
        folds=folds,
        manifest=observed_manifest,
    )


def _parse_entity_list(path: Path) -> tuple[str, ...]:
    """Read one-column DBP2.0 unlinked-entity files."""
    values = []
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            value = line.strip()
            if not value:
                continue
            if "\t" in value:
                raise ValueError(f"invalid DBP2.0 entity list at {path}:{line_number}")
            values.append(value)
    return tuple(values)


def load_dbp2_alignment_dataset(
    manifest_path: Path,
    data_directory: Path,
) -> OpenWorldAlignmentDataset:
    """Load checksum-pinned DBP2.0 settings with explicit unmatched truth."""
    manifest = read_manifest(manifest_path)
    loader = manifest.raw.get("loader")
    if not isinstance(loader, dict) or loader.get("kind") != "dbp2_alignment":
        raise DatasetUnavailable(
            f"manifest {manifest_path} does not define a DBP2.0 alignment loader"
        )
    observed_files = verify_data_files(manifest, data_directory)
    raw_settings = loader.get("settings")
    if not isinstance(raw_settings, dict) or not raw_settings:
        raise DatasetUnavailable(f"manifest {manifest_path} loader.settings must be an object")

    settings: dict[str, AlignmentDataset] = {}
    observed_statistics: dict[str, Any] = {}
    for setting, raw_setting in sorted(raw_settings.items()):
        if not isinstance(raw_setting, Mapping):
            raise DatasetUnavailable(
                f"manifest {manifest_path} setting {setting} must be an object"
            )
        relation_one = _resolve_data_file(data_directory, str(raw_setting["rel_triples_1"]))
        relation_two = _resolve_data_file(data_directory, str(raw_setting["rel_triples_2"]))
        links_path = _resolve_data_file(data_directory, str(raw_setting["ent_links"]))
        split_directory = _resolve_data_file(data_directory, str(raw_setting["split_directory"]))
        links = parse_alignment_links(links_path)
        split_links: dict[str, tuple[AlignmentLink, ...]] = {}
        unlinked_left: dict[str, tuple[str, ...]] = {}
        unlinked_right: dict[str, tuple[str, ...]] = {}
        left_entities = {left for left, _ in links}
        right_entities = {right for _, right in links}
        for split, filename in (("train", "train"), ("validation", "valid"), ("test", "test")):
            split_links[split] = parse_alignment_links(split_directory / f"{filename}_links")
            unlinked_left[split] = _parse_entity_list(split_directory / f"{filename}_unlinked_ent1")
            unlinked_right[split] = _parse_entity_list(
                split_directory / f"{filename}_unlinked_ent2"
            )
            left_entities.update(unlinked_left[split])
            right_entities.update(unlinked_right[split])

        graph_left = parse_dbp2_graph(
            relation_one,
            source_id=f"dbp2:{setting}:left",
            known_entities=left_entities,
        )
        graph_right = parse_dbp2_graph(
            relation_two,
            source_id=f"dbp2:{setting}:right",
            known_entities=right_entities,
        )
        fold = AlignmentFold(
            fold=1,
            train_links=split_links["train"],
            validation_links=split_links["validation"],
            test_links=split_links["test"],
            unlinked_left_by_split=unlinked_left,
            unlinked_right_by_split=unlinked_right,
        )
        setting_manifest = {
            **manifest.to_dict(),
            "setting": setting,
            "observed_files": observed_files,
            "observed_statistics": {
                "left_records": len(graph_left.records),
                "right_records": len(graph_right.records),
                "alignment_links": len(links),
                "relation_triples": {
                    "left": graph_left.relation_triples,
                    "right": graph_right.relation_triples,
                },
                "splits": {
                    split: {
                        "links": len(split_links[split]),
                        "unlinked_left": len(unlinked_left[split]),
                        "unlinked_right": len(unlinked_right[split]),
                    }
                    for split in ("train", "validation", "test")
                },
            },
        }
        settings[setting] = AlignmentDataset(
            name=f"{manifest.name}:{setting}",
            version=f"{manifest.version}:{setting}",
            left_records=graph_left.records,
            right_records=graph_right.records,
            links=links,
            folds={1: fold},
            manifest=setting_manifest,
        )
        observed_statistics[setting] = setting_manifest["observed_statistics"]

    return OpenWorldAlignmentDataset(
        name=manifest.name,
        version=manifest.version,
        settings=settings,
        manifest={
            **manifest.to_dict(),
            "observed_files": observed_files,
            "observed_statistics": observed_statistics,
        },
    )


def load_named_dataset(
    name: str,
    *,
    manifest_directory: Path,
    febrl4_directory: Path | None = None,
    data_directory: Path | None = None,
) -> EvaluationDataset | AlignmentDataset:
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
    loader = manifest.raw.get("loader")
    if isinstance(loader, dict) and loader.get("kind") == "wdc_products_pairwise":
        return load_wdc_products_dataset(
            manifest_path,
            data_directory or DEFAULT_EXTERNAL_DATA_DIRECTORY / name,
        )
    if isinstance(loader, dict) and loader.get("kind") == "wdc_block":
        return load_wdc_block_dataset(
            manifest_path,
            data_directory or DEFAULT_EXTERNAL_DATA_DIRECTORY / name,
        )
    if isinstance(loader, dict) and loader.get("kind") == "geographic_settlements":
        return load_geographic_settlements_dataset(
            manifest_path,
            data_directory or DEFAULT_EXTERNAL_DATA_DIRECTORY / name,
            split_seed=int(loader.get("split_seed", 42)),
        )
    if isinstance(loader, dict) and loader.get("kind") == "openea_alignment":
        return load_openea_alignment_dataset(
            manifest_path,
            data_directory or DEFAULT_EXTERNAL_DATA_DIRECTORY / name,
        )
    if isinstance(loader, dict) and loader.get("kind") == "dbp2_alignment":
        return load_dbp2_alignment_dataset(
            manifest_path,
            data_directory or DEFAULT_EXTERNAL_DATA_DIRECTORY / name,
        )
    return load_jsonl_dataset(manifest_path)
