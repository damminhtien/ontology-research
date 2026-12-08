"""Incremental metadata collectors behind a common MetadataCollector interface."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from foundry.catalog.models import (
    AssetDescriptor,
    DatasetSnapshot,
    LineageEdge,
    StorageObjectDescriptor,
)
from foundry.events import EventLog
from foundry.lake import MANIFEST_NAME, LakeError, LakeWriter, default_lake_root
from foundry.paths import (
    crawl_path,
    data_root,
    demo_event_log_path,
    production_event_log_path,
    reference_path,
)
from foundry.provenance import normalize_source_id
from foundry.source_adapters import SourceAdapterError, load_source_contracts

REPO_ROOT = Path(__file__).resolve().parents[2]
if (REPO_ROOT / "tools").as_posix() not in sys.path:
    sys.path.insert(0, (REPO_ROOT / "tools").as_posix())


def _catalog_location(namespace: str, root: Path, path: Path) -> str:
    """Return a stable root-relative catalog URI after rejecting path escape."""
    resolved_root = root.expanduser().resolve()
    resolved_path = path.expanduser().resolve()
    try:
        relative = resolved_path.relative_to(resolved_root).as_posix()
    except ValueError as exc:
        raise ValueError("catalog object is outside its registered root") from exc
    return f"catalog://{namespace}/{relative}"


@dataclass
class CollectorResult:
    """Normalized metadata output from one MetadataCollector."""

    assets: list[AssetDescriptor] = field(default_factory=list)
    storage_objects: list[StorageObjectDescriptor] = field(default_factory=list)
    snapshots: list[DatasetSnapshot] = field(default_factory=list)
    lineage_edges: list[LineageEdge] = field(default_factory=list)


class MetadataCollector(ABC):
    """Common interface for storage- and layer-specific catalog metadata collectors."""

    collector_id: str = "base"

    @abstractmethod
    def collect(self, now_iso: str) -> CollectorResult:
        """Collect metadata descriptors without scanning full raw payloads."""


def _inventory_gap(asset_id: str, name: str, now_iso: str) -> CollectorResult:
    """Represent unenumerated storage so totals cannot be mistaken for complete."""
    return CollectorResult(
        assets=[
            AssetDescriptor(
                asset_id=asset_id,
                name=name,
                description="Storage inventory is incomplete.",
                asset_type="inventory_gap",
                data_layer="inventory",
                source_id=None,
                storage_backend="local_fs",
                data_format="unknown",
                availability_status="unknown",
                freshness_status="unknown",
                collected_at=now_iso,
                metadata={"inventory_complete": False},
            )
        ],
        storage_objects=[
            StorageObjectDescriptor(
                object_id=f"obj:{asset_id}",
                asset_id=asset_id,
                storage_backend="local_fs",
                data_layer="inventory",
                data_format="unknown",
                location_key=f"inventory://{asset_id}",
                size_bytes=None,
                exists_on_disk=None,
                metadata={"inventory_complete": False},
            )
        ],
    )


class SourceRegistryCollector(MetadataCollector):
    """Collect source contracts from config/source_registry.json without exposing secrets."""

    collector_id = "source_registry"

    def collect(self, now_iso: str) -> CollectorResult:
        """Load source contracts and combine with durable crawl run status."""
        registry_path = REPO_ROOT / "config" / "source_registry.json"
        if not registry_path.exists():
            return CollectorResult()

        try:
            contracts = load_source_contracts(registry_path)
        except SourceAdapterError:
            return CollectorResult()

        crawl_runs_by_source: dict[str, dict[str, Any]] = {}
        try:
            from foundry.console.crawl_control import get_crawl_manager

            runs = get_crawl_manager().list_runs(limit=50)
            for run in runs:
                sid = str(run.get("source_id", ""))
                if sid and sid not in crawl_runs_by_source:
                    crawl_runs_by_source[sid] = run
        except Exception:
            crawl_runs_by_source = {}

        assets: list[AssetDescriptor] = []
        for sid, contract in contracts.items():
            last_run = crawl_runs_by_source.get(sid)
            status = "never_ingested"
            last_ingested_at = None
            if last_run:
                run_status = str(last_run.get("status", "")).lower()
                if run_status in ("running", "queued"):
                    status = "ingestion_running"
                elif run_status == "failed":
                    status = "ingestion_failed"
                elif run_status == "completed":
                    # The registry policy is descriptive prose, not a machine
                    # freshness threshold. Keep availability and freshness apart.
                    status = "unknown"
                last_ingested_at = last_run.get("finished_at") or last_run.get("started_at")

            assets.append(
                AssetDescriptor(
                    asset_id=f"source:{sid}",
                    name=f"Source: {sid}",
                    description=f"{contract.identifier} ({contract.record_schema})",
                    asset_type="data_source",
                    data_layer="source",
                    source_id=normalize_source_id(sid),
                    storage_backend="source_registry",
                    data_format="contract",
                    schema_version=contract.record_schema,
                    contract_version="v1",
                    logical_record_count=None,
                    physical_row_count=None,
                    physical_size_bytes=None,
                    created_at=None,
                    updated_at=last_ingested_at,
                    last_ingested_at=last_ingested_at,
                    availability_status=(
                        "available"
                        if status == "unknown"
                        and last_run
                        and last_run.get("status") == "completed"
                        else "degraded"
                        if status in {"ingestion_failed", "ingestion_running"}
                        else "unknown"
                    ),
                    freshness_status=status,
                    quality_status="not_evaluated",
                    collected_at=now_iso,
                    tags=("source", "contract", contract.license),
                    metadata={
                        "identifier": contract.identifier,
                        "license": contract.license,
                        "storage_policy": contract.storage_policy,
                        "redistribution_policy": contract.redistribution_policy,
                        "freshness_policy": contract.freshness_policy,
                        "identifier_rules": contract.identifier_rules,
                        "mapping_rules": contract.mapping_rules,
                        "data_quality_checks": list(contract.data_quality_checks),
                        "last_run": {
                            "run_id": last_run.get("run_id"),
                            "status": last_run.get("status"),
                            "started_at": last_run.get("started_at"),
                            "finished_at": last_run.get("finished_at"),
                            "summary": last_run.get("summary"),
                        }
                        if last_run
                        else None,
                    },
                )
            )
        return CollectorResult(assets=assets)


class EventLogCollector(MetadataCollector):
    """Collect metadata for canonical and demo append-only JSONL event logs."""

    collector_id = "event_log"

    def collect(self, now_iso: str) -> CollectorResult:
        """Inspect event log segments using indexed recent_events (never iter_all)."""
        assets: list[AssetDescriptor] = []
        storage_objects: list[StorageObjectDescriptor] = []
        snapshots: list[DatasetSnapshot] = []
        edges: list[LineageEdge] = []

        candidates = [
            ("dataset:event_log:production", "Production Event Log", production_event_log_path()),
            ("dataset:event_log:demo", "Console Demo Event Log", demo_event_log_path()),
        ]
        seen_paths: set[str] = set()

        for asset_id, label, log_path in candidates:
            log_kind = "production" if "production" in asset_id else "demo"
            resolved = log_path.resolve().as_posix()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)

            log = EventLog(log_path)
            exists = log_path.exists() or log.has_data()
            size_bytes = None
            total_events: int | None = None
            latest_ts: str | None = None
            earliest_ts: str | None = None

            if exists:
                try:
                    fingerprint = log.fingerprint()
                    total_events, recent = log.recent_events(limit=5)
                    if fingerprint != log.fingerprint():
                        raise RuntimeError("event log changed during collection")
                    size_bytes = sum(size for _name, size, _mtime in fingerprint)
                    if recent:
                        latest_ts = recent[0].occurred_at
                        snapshots.append(
                            DatasetSnapshot(
                                snapshot_id=f"snap:{asset_id}:{recent[0].event_id}",
                                asset_id=asset_id,
                                parent_snapshot_id=None,
                                created_at=now_iso,
                                record_count=total_events,
                                size_bytes=size_bytes,
                                schema_version="event-v6",
                                event_watermark=str(recent[0].sequence),
                                availability_status="unknown",
                                metadata={"snapshot_kind": "observed_log_checkpoint"},
                            )
                        )
                except Exception:
                    total_events = None

            storage_objects.append(
                StorageObjectDescriptor(
                    object_id=f"obj:{asset_id}",
                    asset_id=asset_id,
                    storage_backend="local_fs",
                    data_layer="canonical_log",
                    data_format="jsonl",
                    location_key=f"catalog://event-log/{log_kind}",
                    size_bytes=size_bytes,
                    row_count=total_events,
                    min_timestamp=earliest_ts,
                    max_timestamp=latest_ts,
                    exists_on_disk=exists,
                    registered_in_manifest=True,
                )
            )

            assets.append(
                AssetDescriptor(
                    asset_id=asset_id,
                    name=label,
                    description="Append-only canonical semantic event log (ADR-0002).",
                    asset_type="canonical_event_log",
                    data_layer="canonical_log",
                    source_id=None,
                    storage_backend="local_fs",
                    data_format="jsonl",
                    schema_version="event-v6",
                    contract_version="adr-0002",
                    logical_record_count=total_events,
                    physical_row_count=total_events,
                    physical_size_bytes=size_bytes,
                    created_at=earliest_ts,
                    updated_at=latest_ts,
                    last_ingested_at=latest_ts,
                    availability_status="available" if exists else "unavailable",
                    freshness_status="unknown",
                    quality_status="not_evaluated",
                    collected_at=now_iso,
                    tags=("event-log", "append-only", "canonical"),
                    schema_fields=(
                        {"name": "event_id", "physical_type": "string", "logical_type": "uuid"},
                        {"name": "event_type", "physical_type": "string", "logical_type": "enum"},
                        {
                            "name": "occurred_at",
                            "physical_type": "string",
                            "logical_type": "datetime",
                        },
                        {"name": "payload", "physical_type": "object", "logical_type": "json"},
                    ),
                    metadata={"location_uri": f"catalog://event-log/{log_kind}"},
                )
            )

        return CollectorResult(
            assets=assets,
            storage_objects=storage_objects,
            snapshots=snapshots,
            lineage_edges=edges,
        )


class ParquetLakeCollector(MetadataCollector):
    """Collect manifest-authoritative Parquet Lake datasets and partitions."""

    collector_id = "parquet_lake"

    def collect(self, now_iso: str) -> CollectorResult:
        """Use the authoritative lake manifest and a bounded orphan-file walk."""
        lake_root = default_lake_root()
        manifest_path = lake_root / MANIFEST_NAME
        asset_id = "dataset:parquet_lake:events"
        storage_objects: list[StorageObjectDescriptor] = []

        manifest_corrupt = False
        manifest_read_valid = False
        files_meta: list[dict[str, Any]] = []
        if manifest_path.exists():
            try:
                files_meta = [
                    entry.to_dict() for entry in LakeWriter(lake_root).read_manifest_metadata()
                ]
                manifest_read_valid = True
            except (LakeError, OSError, ValueError):
                manifest_corrupt = True

        registered_paths: set[str] = set()
        total_rows = 0
        total_manifest_bytes = 0
        total_actual_bytes = 0
        rows_known = manifest_read_valid
        manifest_bytes_known = manifest_read_valid
        actual_bytes_known = manifest_read_valid
        min_ts: str | None = None
        max_ts: str | None = None
        missing_count = 0
        invalid_entries = 0
        size_mismatches = 0

        for idx, entry in enumerate(files_meta):
            rel = entry.get("path")
            if (
                not isinstance(rel, str)
                or not rel
                or Path(rel).is_absolute()
                or ".." in Path(rel).parts
            ):
                invalid_entries += 1
                manifest_corrupt = True
                continue
            full_path = (lake_root / rel).resolve()
            root_resolved = lake_root.resolve()
            if not full_path.is_relative_to(root_resolved):
                invalid_entries += 1
                manifest_corrupt = True
                continue
            try:
                if isinstance(entry.get("rows"), bool) or isinstance(entry.get("bytes"), bool):
                    raise ValueError("boolean manifest count")
                rows = int(entry["rows"])
                manifest_size = int(entry["bytes"])
                if rows < 0 or manifest_size < 0:
                    raise ValueError("negative manifest count")
            except (KeyError, TypeError, ValueError):
                invalid_entries += 1
                manifest_corrupt = True
                rows_known = False
                manifest_bytes_known = False
                rows = manifest_size = None
            part = rel.split("/")[0] if "/" in rel else "root"
            try:
                exists = full_path.is_file()
                actual_size = full_path.stat().st_size if exists else None
            except OSError:
                exists = False
                actual_size = None
            if not exists:
                missing_count += 1
                actual_bytes_known = False
            if exists and actual_size is None:
                actual_bytes_known = False
            if manifest_size is not None:
                total_manifest_bytes += manifest_size
                if actual_size is not None and actual_size != manifest_size:
                    size_mismatches += 1
            else:
                manifest_bytes_known = False
            if actual_size is not None:
                total_actual_bytes += actual_size
            if rows is not None:
                total_rows += rows
            else:
                rows_known = False
            registered_paths.add(rel)
            e_min = entry.get("min_occurred_at")
            e_max = entry.get("max_occurred_at")
            if e_min and (min_ts is None or e_min < min_ts):
                min_ts = e_min
            if e_max and (max_ts is None or e_max > max_ts):
                max_ts = e_max

            storage_objects.append(
                StorageObjectDescriptor(
                    object_id=f"obj:lake:{idx}:{rel}",
                    asset_id=asset_id,
                    storage_backend="parquet_lake",
                    data_layer="lake",
                    data_format="parquet",
                    location_key=f"catalog://lake/{rel}",
                    partition=part,
                    size_bytes=actual_size,
                    row_count=rows,
                    min_timestamp=e_min,
                    max_timestamp=e_max,
                    exists_on_disk=exists,
                    registered_in_manifest=True,
                    metadata={
                        "manifest_size_bytes": manifest_size,
                    },
                )
            )

        # Bound the filesystem metadata walk so a large lake cannot block refresh.
        unregistered_count = 0
        unregistered_complete = True
        if lake_root.exists():
            pending = [lake_root]
            inspected = 0
            while pending and inspected < 20_000:
                directory = pending.pop()
                try:
                    entries = os.scandir(directory)
                except OSError:
                    unregistered_complete = False
                    continue
                with entries:
                    for item in entries:
                        inspected += 1
                        if inspected > 20_000:
                            unregistered_complete = False
                            break
                        try:
                            is_directory = item.is_dir(follow_symlinks=False)
                            is_symlink = item.is_symlink()
                        except OSError:
                            unregistered_complete = False
                            continue
                        if is_directory:
                            pending.append(Path(item.path))
                            continue
                        if not item.name.endswith(".parquet"):
                            continue
                        path = Path(item.path)
                        rel = path.relative_to(lake_root).as_posix()
                        if rel in registered_paths or is_symlink:
                            continue
                        unregistered_count += 1
                        try:
                            size = item.stat(follow_symlinks=False).st_size
                        except OSError:
                            size = None
                        object_digest = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:16]
                        storage_objects.append(
                            StorageObjectDescriptor(
                                object_id=f"obj:lake:unreg:{object_digest}",
                                asset_id=asset_id,
                                storage_backend="parquet_lake",
                                data_layer="lake",
                                data_format="parquet",
                                location_key=f"catalog://lake/{rel}",
                                partition=path.parent.name,
                                size_bytes=size,
                                row_count=None,
                                exists_on_disk=True,
                                registered_in_manifest=False,
                            )
                        )

        availability = (
            "unavailable"
            if manifest_corrupt or not manifest_path.exists()
            else ("degraded" if missing_count > 0 else "empty" if not files_meta else "available")
        )
        asset = AssetDescriptor(
            asset_id=asset_id,
            name="Parquet Event Lake (zstd)",
            description="Manifest-authoritative Hive-partitioned Parquet columnar archive.",
            asset_type="parquet_dataset",
            data_layer="lake",
            source_id=None,
            storage_backend="parquet_lake",
            data_format="parquet",
            schema_version="lake-v1",
            contract_version="manifest-authoritative",
            logical_record_count=total_rows if rows_known else None,
            physical_row_count=total_rows if rows_known else None,
            physical_size_bytes=total_actual_bytes if actual_bytes_known else None,
            created_at=min_ts,
            updated_at=max_ts,
            last_ingested_at=max_ts,
            availability_status=availability,
            freshness_status=(
                "unknown"
                if manifest_corrupt or not manifest_path.exists()
                else "empty"
                if not files_meta
                else "unknown"
            ),
            quality_status="failed" if (manifest_corrupt or missing_count > 0) else "not_evaluated",
            collected_at=now_iso,
            tags=("parquet", "lake", "zstd", "partitioned"),
            metadata={
                "manifest_exists": manifest_path.exists(),
                "manifest_corrupt": manifest_corrupt,
                "registered_files": len(files_meta),
                "missing_files": missing_count,
                "invalid_manifest_entries": invalid_entries,
                "manifest_size_bytes": total_manifest_bytes if manifest_bytes_known else None,
                "manifest_row_count": total_rows if rows_known else None,
                "size_mismatches": size_mismatches,
                "unregistered_files": unregistered_count if unregistered_complete else None,
                "unregistered_scan_complete": unregistered_complete,
                "unregistered_scan_limit": 20_000,
                "small_files_below_1_mib": sum(
                    1
                    for obj in storage_objects
                    if obj.registered_in_manifest
                    and obj.size_bytes is not None
                    and 0 < obj.size_bytes < 1024 * 1024
                ),
                "last_verification_status": (
                    "failed"
                    if manifest_corrupt or missing_count or size_mismatches or unregistered_count
                    else "metadata_size_match"
                    if manifest_read_valid
                    else "unknown"
                ),
            },
        )

        edges = [
            LineageEdge(
                edge_id="edge:event_log_to_lake",
                upstream_id="dataset:event_log:production",
                downstream_id=asset_id,
                relationship_type="projected_to_lake",
                granularity="dataset",
                completeness="complete" if files_meta else "partial",
                evidence_ref="catalog://lake/manifest",
                recorded_at=now_iso,
            )
        ]

        return CollectorResult(
            assets=[asset],
            storage_objects=storage_objects,
            lineage_edges=edges,
        )


class ReadModelCollector(MetadataCollector):
    """Collect metadata from the CQRS ReadModel projection."""

    collector_id = "read_model"

    def collect(self, now_iso: str) -> CollectorResult:
        """Read projection stats without full table or log scans."""
        try:
            from foundry.console.api.projection import _read_model

            model = _read_model()
            stats = model.stats()
            entities = stats.get("entities") if isinstance(stats.get("entities"), int) else None
            assertions = (
                stats.get("assertions") if isinstance(stats.get("assertions"), int) else None
            )
            located = (
                stats.get("with_location") if isinstance(stats.get("with_location"), int) else None
            )
            last_projected = stats.get("last_projected_event_time")
            avail = "available"
        except Exception as exc:
            entities = None
            assertions = None
            located = None
            last_projected = None
            stats = {}
            model = None
            failure_kind = type(exc).__name__
            avail = "unavailable"

        if avail == "available":
            try:
                from foundry.console.api.monitor import event_log_path

                head = EventLog(event_log_path()).last_sequence
                projected_sequence = model.checkpoint_sequence
                freshness = (
                    "unknown"
                    if projected_sequence is None
                    else "current"
                    if projected_sequence == head
                    else "stale"
                    if projected_sequence < head
                    else "inconsistent"
                )
            except (OSError, RuntimeError, ValueError):
                freshness = "unknown"
        else:
            freshness = "unknown"

        asset_id = "dataset:read_model:canonical"
        asset = AssetDescriptor(
            asset_id=asset_id,
            name="Canonical Read-Model Projection",
            description="CQRS read projection of canonical entities, assertions, and locations.",
            asset_type="read_model",
            data_layer="projection",
            source_id=None,
            storage_backend="sqlite_readmodel",
            data_format="relational",
            schema_version="readmodel-v1",
            logical_record_count=entities,
            physical_row_count=assertions,
            physical_size_bytes=None,
            updated_at=last_projected,
            last_ingested_at=last_projected,
            availability_status=avail,
            freshness_status=freshness,
            quality_status="not_evaluated",
            collected_at=now_iso,
            tags=("cqrs", "read-model", "entities", "assertions"),
            schema_fields=(
                {"name": "entity_id", "physical_type": "string", "logical_type": "urn"},
                {"name": "entity_type", "physical_type": "string", "logical_type": "class_iri"},
                {"name": "aliases", "physical_type": "array", "logical_type": "string[]"},
                {"name": "location_uri", "physical_type": "string", "logical_type": "uri"},
            ),
            metadata={
                "entities": entities,
                "assertions": assertions,
                "located": located,
                "last_projected_event_time": last_projected,
                "failure_kind": failure_kind if avail == "unavailable" else None,
            },
        )
        storage = StorageObjectDescriptor(
            object_id=f"obj:{asset_id}:tables",
            asset_id=asset_id,
            storage_backend="sqlite_readmodel",
            data_layer="projection",
            data_format="relational",
            location_key="catalog://read-model/canonical",
            size_bytes=None,
            row_count=entities + assertions
            if entities is not None and assertions is not None
            else None,
            exists_on_disk=None,
            registered_in_manifest=True,
            metadata={"table_count": 2, "counts_are_logical": True},
        )
        edge = LineageEdge(
            edge_id="edge:event_log_to_readmodel",
            upstream_id="dataset:event_log:production",
            downstream_id=asset_id,
            relationship_type="materialized_view",
            granularity="dataset",
            completeness="complete" if avail == "available" else "partial",
            evidence_ref="projection://read-model",
            recorded_at=now_iso,
        )
        return CollectorResult(assets=[asset], storage_objects=[storage], lineage_edges=[edge])


class OntologyAndDatasetCollector(MetadataCollector):
    """Collect ontology modules, benchmark RDF datasets, and reference snapshots."""

    collector_id = "ontology_and_datasets"

    def collect(self, now_iso: str) -> CollectorResult:
        """Discover TTL ontology/benchmark datasets and reference snapshots."""
        assets: list[AssetDescriptor] = []
        storage_objects: list[StorageObjectDescriptor] = []
        snapshots: list[DatasetSnapshot] = []

        # 1. Benchmark & sample RDF datasets
        ds_dir = REPO_ROOT / "benchmarks" / "datasets"
        if ds_dir.exists():
            for ttl in sorted(ds_dir.glob("*.ttl")):
                aid = f"dataset:rdf:{ttl.stem}"
                sz = ttl.stat().st_size
                assets.append(
                    AssetDescriptor(
                        asset_id=aid,
                        name=f"RDF Dataset: {ttl.stem}",
                        description=f"Turtle RDF dataset at {ttl.relative_to(REPO_ROOT)}",
                        asset_type="rdf_dataset",
                        data_layer="semantic",
                        source_id=None,
                        storage_backend="local_fs",
                        data_format="turtle",
                        schema_version="rdf-1.1",
                        logical_record_count=None,
                        physical_row_count=None,
                        physical_size_bytes=sz,
                        availability_status="available",
                        freshness_status="not_applicable",
                        quality_status="not_evaluated",
                        collected_at=now_iso,
                        tags=("rdf", "turtle", "semantic"),
                        metadata={"location_uri": _catalog_location("repo", REPO_ROOT, ttl)},
                    )
                )
                storage_objects.append(
                    StorageObjectDescriptor(
                        object_id=f"obj:{aid}",
                        asset_id=aid,
                        storage_backend="local_fs",
                        data_layer="semantic",
                        data_format="turtle",
                        location_key=_catalog_location("repo", REPO_ROOT, ttl),
                        size_bytes=sz,
                        exists_on_disk=True,
                        registered_in_manifest=True,
                    )
                )

        # 2. Ontology modules from manage_ontology
        try:
            import manage_ontology as mgmt

            for st in mgmt.collect_version_status():
                mod_file = (REPO_ROOT / st["file"]).resolve()
                aid = f"dataset:ontology:{st['module']}"
                sz = mod_file.stat().st_size if mod_file.exists() else None
                assets.append(
                    AssetDescriptor(
                        asset_id=aid,
                        name=f"Ontology Module: {st['module']}",
                        description=f"OWL/RDFS ontology module ({st['module_iri']})",
                        asset_type="ontology_module",
                        data_layer="ontology",
                        source_id=None,
                        storage_backend="git_repo",
                        data_format="turtle",
                        schema_version=st["declared_version"],
                        physical_size_bytes=sz,
                        availability_status="available" if mod_file.exists() else "unavailable",
                        freshness_status="not_applicable",
                        quality_status="not_evaluated",
                        collected_at=now_iso,
                        tags=("ontology", "owl", st["module"]),
                        metadata={
                            "location_uri": _catalog_location("repo", REPO_ROOT, mod_file),
                            "module_iri": st["module_iri"],
                        },
                    )
                )
                storage_objects.append(
                    StorageObjectDescriptor(
                        object_id=f"obj:{aid}",
                        asset_id=aid,
                        storage_backend="git_repo",
                        data_layer="ontology",
                        data_format="turtle",
                        location_key=_catalog_location("repo", REPO_ROOT, mod_file),
                        size_bytes=sz,
                        exists_on_disk=mod_file.is_file(),
                        registered_in_manifest=True,
                    )
                )
                if st.get("latest_version"):
                    snapshots.append(
                        DatasetSnapshot(
                            snapshot_id=f"snap:{aid}:{st['latest_version']}",
                            asset_id=aid,
                            parent_snapshot_id=None,
                            created_at=now_iso,
                            ontology_version=st["latest_version"],
                            size_bytes=sz,
                            availability_status="available",
                            metadata={"snapshot_kind": "ontology_release"},
                        )
                    )
        except Exception:
            pass

        return CollectorResult(assets=assets, storage_objects=storage_objects, snapshots=snapshots)


class RawArchiveCollector(MetadataCollector):
    """Index source-scoped, content-addressed raw archive manifests by crawl run."""

    collector_id = "raw_archives"
    MAX_RUNS = 500
    MAX_SOURCES_PER_RUN = 500
    MAX_BLOBS_PER_SOURCE = 10_000
    MAX_SNAPSHOT_TAIL = 100

    def collect(self, now_iso: str) -> CollectorResult:
        """Collect a bounded index of raw archive manifests and recent records."""
        raw_root = crawl_path() / "osint-vietnam-scs"
        if not raw_root.is_dir():
            return CollectorResult()

        assets: list[AssetDescriptor] = []
        objects: list[StorageObjectDescriptor] = []
        snapshots: list[DatasetSnapshot] = []
        runs, incomplete = self._directories(raw_root, self.MAX_RUNS)
        for run_path in runs:
            run_id = run_path.name
            source_dirs, truncated = self._directories(run_path / "raw", self.MAX_SOURCES_PER_RUN)
            incomplete = incomplete or truncated
            for source_dir in source_dirs:
                source_id = source_dir.name
                manifest = source_dir / "manifest.jsonl"
                if not manifest.is_file():
                    continue
                manifest_stat = manifest.stat()
                latest_retrieved_at, tail = self._manifest_tail(manifest)
                total_size = manifest_stat.st_size
                blobs_known = True
                blob_count = 0
                try:
                    with os.scandir(source_dir) as entries:
                        for entry in entries:
                            if not entry.name.endswith(".raw"):
                                continue
                            blob_count += 1
                            if blob_count > self.MAX_BLOBS_PER_SOURCE:
                                blobs_known = False
                                break
                            try:
                                total_size += entry.stat(follow_symlinks=False).st_size
                            except OSError:
                                blobs_known = False
                except OSError:
                    blobs_known = False

                asset_id = f"dataset:raw_archive:{run_id}:{source_id}"
                normalized_source = normalize_source_id(source_id)
                location = _catalog_location("crawl", raw_root, source_dir)
                assets.append(
                    AssetDescriptor(
                        asset_id=asset_id,
                        name=f"Raw Archive: {source_id} ({run_id})",
                        description=(
                            "Content-addressed source responses captured during this crawl run."
                        ),
                        asset_type="raw_archive",
                        data_layer="raw",
                        source_id=normalized_source,
                        storage_backend="local_fs",
                        data_format="jsonl+raw",
                        schema_version=None,
                        contract_version="raw-archive-manifest-v1",
                        logical_record_count=None,
                        physical_row_count=None,
                        physical_size_bytes=total_size if blobs_known else None,
                        created_at=None,
                        updated_at=latest_retrieved_at,
                        last_ingested_at=latest_retrieved_at,
                        availability_status="available",
                        freshness_status="unknown",
                        quality_status="not_evaluated",
                        collected_at=now_iso,
                        tags=("raw", "archive", "content-addressed"),
                        metadata={
                            "run_id": run_id,
                            "manifest_location": f"{location}/manifest.jsonl",
                            "blob_count": blob_count if blobs_known else None,
                            "blob_scan_complete": blobs_known,
                        },
                    )
                )
                objects.append(
                    StorageObjectDescriptor(
                        object_id=f"obj:raw:{hashlib.sha256(asset_id.encode()).hexdigest()[:16]}",
                        asset_id=asset_id,
                        storage_backend="local_fs",
                        data_layer="raw",
                        data_format="jsonl+raw",
                        location_key=location,
                        size_bytes=total_size if blobs_known else None,
                        row_count=None,
                        exists_on_disk=True,
                        registered_in_manifest=True,
                        metadata={"manifest_bytes": manifest_stat.st_size},
                    )
                )

                prior_snapshot_id = None
                for row in tail:
                    digest = row.get("content_hash")
                    blob = row.get("blob")
                    record_id = row.get("record_id")
                    if (
                        not isinstance(digest, str)
                        or not isinstance(blob, str)
                        or Path(blob).name != blob
                        or not isinstance(record_id, str)
                    ):
                        continue
                    blob_path = source_dir / blob
                    try:
                        blob_size = blob_path.stat().st_size
                    except OSError:
                        blob_size = None
                    identity = f"{run_id}\0{source_id}\0{record_id}\0{digest}"
                    snapshot_id = f"snap:raw:{hashlib.sha256(identity.encode()).hexdigest()[:20]}"
                    snapshots.append(
                        DatasetSnapshot(
                            snapshot_id=snapshot_id,
                            asset_id=asset_id,
                            parent_snapshot_id=prior_snapshot_id,
                            created_at=str(row.get("retrieved_at") or now_iso),
                            source_revision=digest,
                            checksum=digest,
                            record_count=1,
                            size_bytes=blob_size,
                            schema_version=(
                                str(row["schema_version"])
                                if row.get("schema_version") is not None
                                else None
                            ),
                            availability_status="available"
                            if blob_size is not None
                            else "unavailable",
                            metadata={
                                "snapshot_kind": "raw_record_version",
                                "location_uri": f"{location}/{blob}",
                            },
                        )
                    )
                    prior_snapshot_id = snapshot_id
        if incomplete:
            gap = _inventory_gap("dataset:inventory:raw_gap", "Raw archive inventory gap", now_iso)
            assets.extend(gap.assets)
            objects.extend(gap.storage_objects)
        return CollectorResult(assets=assets, storage_objects=objects, snapshots=snapshots)

    @staticmethod
    def _directories(root: Path, limit: int) -> tuple[list[Path], bool]:
        """List direct child directories with a strict entry cap."""
        try:
            with os.scandir(root) as entries:
                directories = []
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        directories.append(Path(entry.path))
                        if len(directories) > limit:
                            return directories[:limit], True
                return directories, False
        except OSError:
            return [], root.exists()

    @classmethod
    def _manifest_tail(cls, path: Path) -> tuple[str | None, list[dict[str, Any]]]:
        """Read only a bounded suffix of an append-only JSONL archive manifest."""
        try:
            with path.open("rb") as handle:
                handle.seek(max(0, path.stat().st_size - 64 * 1024))
                data = handle.read(64 * 1024).decode("utf-8", errors="replace")
        except OSError:
            return None, []
        rows = []
        for line in data.splitlines()[-cls.MAX_SNAPSHOT_TAIL :]:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        latest = rows[-1].get("retrieved_at") if rows else None
        return (str(latest) if latest else None), rows


class ReferenceSnapshotCollector(MetadataCollector):
    """Catalog only manifest-published reference snapshot tables and versions."""

    collector_id = "reference_snapshots"
    MAX_MANIFESTS = 2_000
    MAX_SNAPSHOTS_PER_MANIFEST = 2_000

    def collect(self, now_iso: str) -> CollectorResult:
        """Collect manifest-published reference tables and snapshot versions."""
        root = reference_path()
        if not root.is_dir():
            return CollectorResult()
        assets: list[AssetDescriptor] = []
        objects: list[StorageObjectDescriptor] = []
        snapshots: list[DatasetSnapshot] = []
        manifests, manifest_scan_truncated = self._manifest_paths(root)
        for manifest_path in manifests:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                manifest_scan_truncated = True
                continue
            entries = manifest.get("snapshots") if isinstance(manifest, dict) else None
            if not isinstance(entries, list):
                continue
            source_id = manifest.get("source_id") if isinstance(manifest, dict) else None
            if not source_id:
                source_id = next(
                    (
                        entry.get("source_id")
                        for entry in entries
                        if isinstance(entry, dict) and entry.get("source_id")
                    ),
                    None,
                )
            if not isinstance(source_id, str) or not source_id.strip():
                continue
            normalized_source = normalize_source_id(source_id)
            manifest_rel = manifest_path.relative_to(root).as_posix()
            digest = hashlib.sha256(manifest_rel.encode("utf-8")).hexdigest()[:16]
            asset_id = f"dataset:reference:{digest}"
            all_objects: list[StorageObjectDescriptor] = []
            snapshot_rows: list[DatasetSnapshot] = []
            latest: dict[str, Any] | None = None
            missing_current_file = False
            for entry in entries[-self.MAX_SNAPSHOTS_PER_MANIFEST :]:
                if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                    continue
                entry_paths: list[tuple[str, str, int | None]] = []
                entry_objects: list[StorageObjectDescriptor] = []
                entry_missing = False
                paths = entry.get("paths")
                rows = entry.get("rows")
                if isinstance(paths, dict):
                    for table, relative in paths.items():
                        if (
                            not isinstance(relative, str)
                            or Path(relative).is_absolute()
                            or ".." in Path(relative).parts
                        ):
                            continue
                        path = (root / relative).resolve()
                        if not path.is_relative_to(root.resolve()):
                            continue
                        try:
                            size = path.stat().st_size
                        except OSError:
                            size = None
                            entry_missing = True
                        row_count = (
                            rows[table]
                            if isinstance(rows, dict)
                            and isinstance(rows.get(table), int)
                            and not isinstance(rows.get(table), bool)
                            and rows[table] >= 0
                            else None
                        )
                        entry_paths.append((str(table), relative, row_count))
                        object_id = (
                            f"obj:reference:{hashlib.sha256(relative.encode()).hexdigest()[:20]}"
                        )
                        entry_objects.append(
                            StorageObjectDescriptor(
                                object_id=object_id,
                                asset_id=asset_id,
                                storage_backend="local_fs",
                                data_layer="reference",
                                data_format="parquet",
                                location_key=f"catalog://reference/{relative}",
                                partition=entry["id"],
                                size_bytes=size,
                                row_count=row_count,
                                # Snapshot content hashes are not Parquet file hashes.
                                checksum=None,
                                exists_on_disk=size is not None,
                                registered_in_manifest=True,
                                metadata={"table": str(table)},
                            )
                        )
                elif isinstance(entry.get("path"), str):
                    relative = entry["path"]
                    if Path(relative).is_absolute() or ".." in Path(relative).parts:
                        continue
                    path = (root / relative).resolve()
                    if not path.is_relative_to(root.resolve()):
                        continue
                    try:
                        size = path.stat().st_size
                    except OSError:
                        size = None
                        entry_missing = True
                    row_count = (
                        entry.get("rows")
                        if isinstance(entry.get("rows"), int)
                        and not isinstance(entry.get("rows"), bool)
                        and entry["rows"] >= 0
                        else None
                    )
                    entry_paths.append(("entities", relative, row_count))
                    entry_objects.append(
                        StorageObjectDescriptor(
                            object_id=f"obj:reference:{hashlib.sha256(relative.encode()).hexdigest()[:20]}",
                            asset_id=asset_id,
                            storage_backend="local_fs",
                            data_layer="reference",
                            data_format="parquet",
                            location_key=f"catalog://reference/{relative}",
                            partition=entry["id"],
                            size_bytes=size,
                            row_count=row_count,
                            checksum=None,
                            exists_on_disk=size is not None,
                            registered_in_manifest=True,
                            metadata={"table": "entities"},
                        )
                    )
                else:
                    continue
                if not entry_paths:
                    continue
                all_objects.extend(entry_objects)
                missing_current_file = entry_missing
                snapshot_id = f"snap:reference:{digest}:{entry['id']}"
                rows_by_table = rows if isinstance(rows, dict) else {}
                logical_count = rows_by_table.get("entities", rows_by_table.get("records"))
                if (
                    not isinstance(logical_count, int)
                    or isinstance(logical_count, bool)
                    or logical_count < 0
                ):
                    logical_count = (
                        entry.get("rows")
                        if isinstance(entry.get("rows"), int)
                        and not isinstance(entry.get("rows"), bool)
                        and entry["rows"] >= 0
                        else None
                    )
                snapshot_rows.append(
                    DatasetSnapshot(
                        snapshot_id=snapshot_id,
                        asset_id=asset_id,
                        parent_snapshot_id=(
                            snapshot_rows[-1].snapshot_id if snapshot_rows else None
                        ),
                        created_at=str(entry.get("created_at") or now_iso),
                        source_revision=(
                            str(entry.get("source_version"))
                            if entry.get("source_version")
                            else None
                        ),
                        checksum=(
                            str(entry.get("content_sha256"))
                            if entry.get("content_sha256")
                            else None
                        ),
                        record_count=logical_count,
                        size_bytes=(
                            sum(
                                obj.size_bytes
                                for obj in entry_objects
                                if obj.size_bytes is not None
                            )
                            if entry_objects
                            and all(obj.size_bytes is not None for obj in entry_objects)
                            else None
                        ),
                        schema_version=str(manifest.get("schema_version") or "unknown"),
                        availability_status="unavailable" if entry_missing else "available",
                        metadata={
                            "snapshot_kind": "reference_manifest",
                            "source_id": normalized_source,
                        },
                    )
                )
                latest = entry

            if latest is None:
                continue
            latest_rows = latest.get("rows")
            latest_count = (
                latest_rows.get("entities", latest_rows.get("records"))
                if isinstance(latest_rows, dict)
                else latest_rows
            )
            if (
                not isinstance(latest_count, int)
                or isinstance(latest_count, bool)
                or latest_count < 0
            ):
                latest_count = None
            if isinstance(latest_rows, dict):
                latest_row_values = list(latest_rows.values())
                latest_physical_rows = (
                    sum(latest_row_values)
                    if all(
                        isinstance(value, int) and not isinstance(value, bool) and value >= 0
                        for value in latest_row_values
                    )
                    else None
                )
            else:
                latest_physical_rows = latest_count
            preview_uri = None
            latest_paths = latest.get("paths")
            if isinstance(latest_paths, dict):
                preview_rel = latest_paths.get("entities") or next(
                    iter(latest_paths.values()), None
                )
                if isinstance(preview_rel, str):
                    preview_uri = f"catalog://reference/{preview_rel}"
            elif isinstance(latest.get("path"), str):
                preview_uri = f"catalog://reference/{latest['path']}"
            file_sizes = [obj.size_bytes for obj in all_objects]
            physical_size = (
                sum(size for size in file_sizes if size is not None)
                if all(size is not None for size in file_sizes)
                else None
            )
            assets.append(
                AssetDescriptor(
                    asset_id=asset_id,
                    name=f"Reference Snapshot: {source_id}",
                    description="Versioned external reference data published through its manifest.",
                    asset_type="reference_dataset",
                    data_layer="reference",
                    source_id=normalized_source,
                    storage_backend="local_fs",
                    data_format="parquet",
                    schema_version=str(manifest.get("schema_version") or "unknown"),
                    contract_version=str(manifest.get("schema_version") or "unknown"),
                    logical_record_count=latest_count,
                    physical_row_count=latest_physical_rows,
                    physical_size_bytes=physical_size,
                    updated_at=str(
                        manifest.get("updated_at") or latest.get("created_at") or now_iso
                    ),
                    last_ingested_at=str(latest.get("created_at") or now_iso),
                    availability_status="degraded" if missing_current_file else "available",
                    freshness_status="unknown",
                    quality_status="not_evaluated",
                    collected_at=now_iso,
                    tags=("reference", "snapshot", "manifest-authoritative"),
                    metadata={
                        "manifest_location": _catalog_location("reference", root, manifest_path),
                        "snapshot_count": len(snapshot_rows),
                        "history_truncated": len(entries) > self.MAX_SNAPSHOTS_PER_MANIFEST,
                        "manifest_inventory_complete": not manifest_scan_truncated,
                        "manifest_scan_limit": 20_000,
                        "preview_location": preview_uri,
                        "current_snapshot_id": str(latest.get("id")),
                    },
                )
            )
            objects.extend(all_objects)
            if len(entries) > self.MAX_SNAPSHOTS_PER_MANIFEST:
                objects.append(
                    StorageObjectDescriptor(
                        object_id=f"obj:{asset_id}:history_gap",
                        asset_id=asset_id,
                        storage_backend="local_fs",
                        data_layer="reference",
                        data_format="unknown",
                        location_key=f"inventory://{asset_id}/history_gap",
                        size_bytes=None,
                        exists_on_disk=None,
                        metadata={"inventory_complete": False},
                    )
                )
            snapshots.extend(snapshot_rows)
        if manifest_scan_truncated:
            gap = _inventory_gap(
                "dataset:inventory:reference_gap", "Reference inventory gap", now_iso
            )
            assets.extend(gap.assets)
            objects.extend(gap.storage_objects)
        return CollectorResult(assets=assets, storage_objects=objects, snapshots=snapshots)

    @classmethod
    def _manifest_paths(cls, root: Path) -> tuple[list[Path], bool]:
        """Find manifests while bounding the number of directory entries inspected."""
        found: list[Path] = []
        pending = [root]
        inspected = 0
        truncated = False
        while pending and len(found) < cls.MAX_MANIFESTS:
            current = pending.pop()
            try:
                with os.scandir(current) as entries:
                    names = []
                    for entry in entries:
                        if inspected >= 20_000:
                            truncated = True
                            break
                        inspected += 1
                        names.append((entry.name, entry.is_dir(follow_symlinks=False)))
            except OSError:
                truncated = True
                continue
            for name, is_directory in sorted(names, reverse=True):
                if is_directory:
                    pending.append(current / name)
                elif name == "manifest.json":
                    found.append(current / name)
                    if len(found) >= cls.MAX_MANIFESTS:
                        truncated = bool(pending) or len(names) > 0
                        break
        return found, truncated or bool(pending)


class OSMArtifactCollector(MetadataCollector):
    """Inventory the external Geofabrik artifact tree without reading file content."""

    collector_id = "osm_artifacts"
    MAX_ENTRIES = 20_000

    def collect(self, now_iso: str) -> CollectorResult:
        """List bounded source artifacts and report gaps without reading content."""
        root = data_root() / "data" / "osm" / "geofabrik"
        if not root.is_dir():
            return CollectorResult()
        root = root.resolve()
        asset_id = "dataset:osm:artifacts"
        objects = []
        pending = [root]
        seen_inodes: set[tuple[int, int]] = set()
        inspected = 0
        complete = True
        configured = os.environ.get("FOUNDRY_OXIGRAPH_SNAPSHOT_ROOT")
        oxigraph_root = Path(configured).expanduser().resolve() if configured else None
        while pending:
            directory = pending.pop()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        inspected += 1
                        if inspected > self.MAX_ENTRIES:
                            complete = False
                            pending.clear()
                            break
                        path = Path(entry.path)
                        if entry.is_symlink():
                            complete = False
                            continue
                        if oxigraph_root and path.resolve() == oxigraph_root:
                            continue  # The Oxigraph collector inventories this subtree.
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(path)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            complete = False
                            continue
                        stat = entry.stat(follow_symlinks=False)
                        identity = (stat.st_dev, stat.st_ino)
                        if identity in seen_inodes:
                            continue
                        seen_inodes.add(identity)
                        relative = path.relative_to(root).as_posix()
                        objects.append(
                            StorageObjectDescriptor(
                                object_id=f"obj:osm:{hashlib.sha256(relative.encode()).hexdigest()[:20]}",
                                asset_id=asset_id,
                                storage_backend="local_fs",
                                data_layer="source",
                                data_format="file",
                                location_key=f"catalog://osm/{quote(relative, safe='/')}",
                                size_bytes=stat.st_size,
                                exists_on_disk=True,
                                metadata={
                                    "allocated_bytes": stat.st_blocks * 512,
                                    "registration_basis": "filesystem_inventory",
                                },
                            )
                        )
            except OSError:
                complete = False
        if not complete:
            objects.append(
                StorageObjectDescriptor(
                    object_id="obj:osm:inventory_gap",
                    asset_id=asset_id,
                    storage_backend="local_fs",
                    data_layer="source",
                    data_format="unknown",
                    location_key="inventory://osm/gap",
                    size_bytes=None,
                    exists_on_disk=None,
                    metadata={"inventory_complete": False},
                )
            )
        asset = AssetDescriptor(
            asset_id=asset_id,
            name="OSM Geofabrik artifacts",
            description="Source PBFs, flat-node files, RDF exports, and related artifacts.",
            asset_type="source_artifacts",
            data_layer="source",
            source_id=None,
            storage_backend="local_fs",
            data_format="mixed",
            physical_size_bytes=sum(obj.size_bytes for obj in objects if obj.size_bytes is not None)
            if complete
            else None,
            availability_status="available" if complete else "degraded",
            freshness_status="unknown",
            collected_at=now_iso,
            metadata={
                "inventory_complete": complete,
                "file_count": len(seen_inodes),
                "size_basis": "logical file bytes; allocated bytes recorded per file",
            },
        )
        return CollectorResult(assets=[asset], storage_objects=objects)


class PostgreSQLSourceCollector(MetadataCollector):
    """Inventory OSM and vehicle reference projections without scanning OSM primitives."""

    collector_id = "postgresql_sources"

    def collect(self, now_iso: str) -> CollectorResult:
        """Read validated import counts and current relation/index sizes."""
        import psycopg

        dsn = os.environ.get("FOUNDRY_DATABASE_URL", "postgresql:///ontology_research")
        assets = []
        objects = []
        for kind in ("osm", "vehicle_reference", "canonical_projection"):
            asset_id = f"dataset:postgresql:{kind}"
            size = None
            rows = None
            details: dict[str, Any] = {}
            availability = "unavailable"
            try:
                with psycopg.connect(dsn, connect_timeout=3) as connection:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    connection.execute("SET LOCAL statement_timeout = '10s'")
                    schemas = ["osm", "osm_middle"] if kind == "osm" else ["public"]
                    if kind == "osm":
                        if not connection.execute("SELECT to_regclass('osm.dataset')").fetchone()[
                            0
                        ]:
                            raise ValueError("OSM dataset metadata is missing")
                        dataset = connection.execute(
                            """SELECT dataset_id, object_counts, imported_at
                                 FROM osm.dataset WHERE status = 'complete'
                                 ORDER BY imported_at DESC NULLS LAST LIMIT 1"""
                        ).fetchone()
                        if dataset:
                            counts = dataset[1] or {}
                            if all(
                                isinstance(counts.get(k), int)
                                for k in ("nodes", "ways", "relations")
                            ):
                                rows = sum(counts[k] for k in ("nodes", "ways", "relations"))
                            details = {
                                "dataset_id": dataset[0],
                                "object_counts": counts,
                                "count_scope": "validated import metadata, not a live table scan",
                                "imported_at": str(dataset[2]) if dataset[2] else None,
                            }
                            availability = "available"
                        predicate = (
                            "(n.nspname = ANY(%s) OR starts_with(n.nspname, 'osm_previous_') "
                            "OR starts_with(n.nspname, 'osm_middle_previous_') "
                            "OR starts_with(n.nspname, 'osm_stage_') "
                            "OR starts_with(n.nspname, 'osm_middle_stage_'))"
                        )
                        params = (schemas,)
                        details["storage_scope"] = "active, retained, and staging OSM schemas"
                    else:
                        names = (
                            ["reference_concepts", "reference_entities", "reference_assertions"]
                            if kind == "vehicle_reference"
                            else ["read_entities", "read_assertions"]
                        )
                        counts = {}
                        for name in names:
                            if not connection.execute(
                                "SELECT to_regclass(%s)", (f"public.{name}",)
                            ).fetchone()[0]:
                                raise ValueError(f"Missing reference table {name}")
                            from psycopg import sql

                            counts[name] = connection.execute(
                                sql.SQL("SELECT count(*) FROM public.{}").format(
                                    sql.Identifier(name)
                                )
                            ).fetchone()[0]
                        rows = sum(counts.values())
                        details = {
                            "table_counts": counts,
                            "count_scope": "exact at read transaction",
                        }
                        availability = "available"
                        predicate = (
                            "n.nspname = 'public' AND left(c.relname, 10) = 'reference_'"
                            if kind == "vehicle_reference"
                            else "n.nspname = 'public' AND (left(c.relname, 5) = 'read_' "
                            "OR left(c.relname, 9) = 'identity_' OR c.relname = 'projection_state')"
                        )
                        params = ()
                    size_row = connection.execute(
                        """SELECT COALESCE(sum(pg_total_relation_size(c.oid)), 0)::bigint,
                                  COALESCE(sum(pg_indexes_size(c.oid)), 0)::bigint
                             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                            WHERE c.relkind IN ('r', 'p', 'm') AND """
                        + predicate,
                        params,
                    ).fetchone()
                    size, index_bytes = int(size_row[0]), int(size_row[1])
                    details["index_bytes_included_in_total"] = index_bytes
            except (psycopg.Error, OSError, ValueError) as exc:
                details = {"collection_error": type(exc).__name__}
                availability, size, rows = "unavailable", None, None
            assets.append(
                AssetDescriptor(
                    asset_id=asset_id,
                    name=f"PostgreSQL {kind}",
                    description="Source projection inventory; sizes include indexes.",
                    asset_type="source_projection",
                    data_layer="source",
                    source_id=None,
                    storage_backend="postgresql",
                    data_format="relational",
                    logical_record_count=rows,
                    physical_row_count=rows,
                    physical_size_bytes=size,
                    availability_status=availability,
                    freshness_status="unknown",
                    collected_at=now_iso,
                    metadata=details,
                )
            )
            objects.append(
                StorageObjectDescriptor(
                    object_id=f"obj:{asset_id}",
                    asset_id=asset_id,
                    storage_backend="postgresql",
                    data_layer="source",
                    data_format="relational",
                    location_key=f"postgresql://catalog/{kind}",
                    size_bytes=size,
                    row_count=rows,
                    exists_on_disk=None if availability == "unavailable" else True,
                    metadata={"includes_indexes": True},
                )
            )
        return CollectorResult(assets=assets, storage_objects=objects)


class OxigraphSnapshotCollector(MetadataCollector):
    """Catalog actual Oxigraph CURRENT snapshots when an explicit root is configured."""

    collector_id = "oxigraph_snapshots"

    def collect(self, now_iso: str) -> CollectorResult:
        """Collect the configured immutable Oxigraph snapshot, if present."""
        configured_root = os.environ.get("FOUNDRY_OXIGRAPH_SNAPSHOT_ROOT")
        asset_id = "dataset:oxigraph:current"
        if not configured_root:
            asset = AssetDescriptor(
                asset_id=asset_id,
                name="Oxigraph RDF Snapshots",
                description=(
                    "Optional immutable semantic projection; snapshot root is not configured."
                ),
                asset_type="rdf_snapshot",
                data_layer="semantic",
                source_id=None,
                storage_backend="oxigraph",
                data_format="rdf_store",
                schema_version=None,
                logical_record_count=None,
                physical_row_count=None,
                physical_size_bytes=None,
                availability_status="not_configured",
                freshness_status="unknown",
                quality_status="not_evaluated",
                collected_at=now_iso,
                metadata={"snapshot_root_configured": False},
            )
            return CollectorResult(assets=[asset])

        root = Path(configured_root).expanduser().resolve()
        from foundry.oxigraph_snapshot import current_snapshot

        try:
            current_path = current_snapshot(root)
        except (OSError, ValueError):
            asset = AssetDescriptor(
                asset_id=asset_id,
                name="Oxigraph RDF Snapshots",
                description="Configured Oxigraph snapshot root has no valid CURRENT snapshot.",
                asset_type="rdf_snapshot",
                data_layer="semantic",
                source_id=None,
                storage_backend="oxigraph",
                data_format="rdf_store",
                availability_status="unavailable",
                freshness_status="unknown",
                quality_status="not_evaluated",
                collected_at=now_iso,
                metadata={"snapshot_root_configured": True},
            )
            return CollectorResult(assets=[asset])

        snapshot_paths: list[Path] = []
        try:
            with os.scandir(root) as entries:
                for entry in entries:
                    if entry.name.startswith("snapshot-") and entry.is_dir(follow_symlinks=False):
                        snapshot_paths.append(Path(entry.path))
                        if len(snapshot_paths) == 1_000:
                            break
        except OSError:
            snapshot_paths = []
        if current_path not in snapshot_paths:
            snapshot_paths.append(current_path)
        snapshot_paths.sort()
        snapshots: list[DatasetSnapshot] = []
        objects: list[StorageObjectDescriptor] = []
        current_manifest: dict[str, Any] = {}
        for snapshot_path in snapshot_paths:
            manifest_path = snapshot_path / "manifest.json"
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            projection = manifest.get("projection", {})
            source = manifest.get("source", {})
            if not isinstance(projection, dict) or not isinstance(source, dict):
                continue
            snapshot_id = f"snap:oxigraph:{snapshot_path.name}"
            triples = projection.get("triple_count")
            events = source.get("event_count")
            snapshots.append(
                DatasetSnapshot(
                    snapshot_id=snapshot_id,
                    asset_id=asset_id,
                    parent_snapshot_id=(snapshots[-1].snapshot_id if snapshots else None),
                    created_at=str(manifest.get("created_at") or now_iso),
                    source_revision=str(source.get("sha256") or "") or None,
                    checksum=str(source.get("sha256") or "") or None,
                    record_count=triples if isinstance(triples, int) else None,
                    size_bytes=None,
                    schema_version=f"oxigraph-profile:{manifest.get('profile', 'unknown')}",
                    event_watermark=str(source.get("last_sequence"))
                    if source.get("last_sequence") is not None
                    else None,
                    availability_status="available"
                    if (snapshot_path / "store").is_dir()
                    else "unavailable",
                    metadata={
                        "snapshot_kind": "oxigraph_store",
                        "event_count": events if isinstance(events, int) else None,
                    },
                )
            )
            objects.append(
                StorageObjectDescriptor(
                    object_id=snapshot_id.replace("snap:", "obj:"),
                    asset_id=asset_id,
                    storage_backend="oxigraph",
                    data_layer="semantic",
                    data_format="rdf_store",
                    location_key=f"catalog://oxigraph/{snapshot_path.name}/store",
                    size_bytes=None,
                    row_count=triples if isinstance(triples, int) else None,
                    exists_on_disk=(snapshot_path / "store").is_dir(),
                    registered_in_manifest=True,
                    metadata={"snapshot_id": snapshot_id},
                )
            )
            if snapshot_path == current_path:
                current_manifest = manifest

        projection = current_manifest.get("projection", {})
        source = current_manifest.get("source", {})
        asset = AssetDescriptor(
            asset_id=asset_id,
            name="Oxigraph RDF Snapshots",
            description="Immutable, manifest-published Oxigraph projection snapshots.",
            asset_type="rdf_snapshot",
            data_layer="semantic",
            source_id=None,
            storage_backend="oxigraph",
            data_format="rdf_store",
            schema_version=f"oxigraph-profile:{current_manifest.get('profile', 'unknown')}",
            logical_record_count=source.get("event_count") if isinstance(source, dict) else None,
            physical_row_count=projection.get("triple_count")
            if isinstance(projection, dict)
            else None,
            physical_size_bytes=None,
            updated_at=str(current_manifest.get("created_at") or now_iso),
            availability_status="available",
            freshness_status="unknown",
            quality_status="not_evaluated",
            collected_at=now_iso,
            tags=("rdf", "oxigraph", "snapshot"),
            metadata={
                "snapshot_root": root.as_posix(),
                "current_snapshot_id": f"snap:oxigraph:{current_path.name}",
                "snapshot_count": len(snapshots),
                "source_sha256": source.get("sha256") if isinstance(source, dict) else None,
            },
        )
        edge = LineageEdge(
            edge_id="edge:event_log_to_oxigraph",
            upstream_id="dataset:event_log:production",
            downstream_id=asset_id,
            relationship_type="projected_to_rdf_snapshot",
            granularity="snapshot",
            completeness="complete" if source.get("sha256") else "partial",
            evidence_ref=f"catalog://oxigraph/{current_path.name}/manifest.json",
            recorded_at=now_iso,
        )
        return CollectorResult(
            assets=[asset], storage_objects=objects, snapshots=snapshots, lineage_edges=[edge]
        )


def default_collectors() -> list[MetadataCollector]:
    """Return the standard list of incremental metadata collectors."""
    return [
        SourceRegistryCollector(),
        EventLogCollector(),
        ParquetLakeCollector(),
        ReadModelCollector(),
        OntologyAndDatasetCollector(),
        RawArchiveCollector(),
        ReferenceSnapshotCollector(),
        OSMArtifactCollector(),
        PostgreSQLSourceCollector(),
        OxigraphSnapshotCollector(),
    ]
