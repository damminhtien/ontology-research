"""Incremental metadata collectors behind a common MetadataCollector interface."""

from __future__ import annotations

import json
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from foundry.catalog.models import (
    AssetDescriptor,
    DatasetSnapshot,
    LineageEdge,
    StorageObjectDescriptor,
)
from foundry.events import EventLog
from foundry.lake import MANIFEST_NAME, default_lake_root
from foundry.paths import (
    crawl_path,
    demo_event_log_path,
    production_event_log_path,
    reference_path,
)
from foundry.source_adapters import SourceAdapterError, load_source_contracts

REPO_ROOT = Path(__file__).resolve().parents[2]
if (REPO_ROOT / "tools").as_posix() not in sys.path:
    sys.path.insert(0, (REPO_ROOT / "tools").as_posix())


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
        crawl_root = crawl_path()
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
                    status = "available"
                last_ingested_at = last_run.get("finished_at") or last_run.get("started_at")

            assets.append(
                AssetDescriptor(
                    asset_id=f"source:{sid}",
                    name=f"Source: {sid}",
                    description=f"{contract.identifier} ({contract.record_schema})",
                    asset_type="data_source",
                    data_layer="source",
                    source_id=sid,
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
                    availability_status="available",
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
                        "crawl_root": crawl_root.as_posix(),
                        "last_run": {
                            "run_id": last_run.get("run_id"),
                            "status": last_run.get("status"),
                            "started_at": last_run.get("started_at"),
                            "finished_at": last_run.get("finished_at"),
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
            resolved = log_path.resolve().as_posix()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)

            exists = log_path.exists()
            size_bytes = log_path.stat().st_size if exists else None
            total_events: int | None = None
            latest_ts: str | None = None
            earliest_ts: str | None = None

            if exists:
                try:
                    log = EventLog(log_path)
                    total_events, recent = log.recent_events(limit=5)
                    if recent:
                        latest_ts = recent[0].occurred_at
                        earliest_ts = recent[-1].occurred_at
                except Exception:
                    total_events = None

            storage_objects.append(
                StorageObjectDescriptor(
                    object_id=f"obj:{asset_id}",
                    asset_id=asset_id,
                    storage_backend="local_fs",
                    data_layer="canonical_log",
                    data_format="jsonl",
                    location_key=resolved,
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
                    freshness_status="available" if exists else "unavailable",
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
                    metadata={"file_path": resolved},
                )
            )

            if exists:
                snapshots.append(
                    DatasetSnapshot(
                        snapshot_id=f"snap:{asset_id}:latest",
                        asset_id=asset_id,
                        parent_snapshot_id=None,
                        created_at=latest_ts or now_iso,
                        record_count=total_events,
                        size_bytes=size_bytes,
                        schema_version="event-v6",
                        event_watermark=latest_ts,
                        availability_status="available",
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
        """Read manifest.json without scanning Parquet file contents."""
        lake_root = default_lake_root()
        manifest_path = lake_root / MANIFEST_NAME
        asset_id = "dataset:parquet_lake:events"
        storage_objects: list[StorageObjectDescriptor] = []

        manifest_corrupt = False
        files_meta: list[dict[str, Any]] = []
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(manifest, dict) and isinstance(manifest.get("files"), list):
                    files_meta = manifest["files"]
                else:
                    manifest_corrupt = True
            except (OSError, json.JSONDecodeError):
                manifest_corrupt = True

        registered_paths: set[str] = set()
        total_rows: int | None = 0 if files_meta else None
        total_bytes: int | None = 0 if files_meta else None
        min_ts: str | None = None
        max_ts: str | None = None
        missing_count = 0

        for idx, entry in enumerate(files_meta):
            rel = str(entry.get("path", ""))
            rows = int(entry.get("rows", 0))
            b_size = int(entry.get("bytes", 0))
            part = rel.split("/")[0] if "/" in rel else "root"
            full_path = (lake_root / rel).resolve()
            exists = full_path.exists()
            if not exists:
                missing_count += 1
            registered_paths.add(full_path.as_posix())
            if total_rows is not None:
                total_rows += rows
            if total_bytes is not None:
                total_bytes += b_size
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
                    location_key=full_path.as_posix(),
                    partition=part,
                    size_bytes=b_size,
                    row_count=rows,
                    min_timestamp=e_min,
                    max_timestamp=e_max,
                    exists_on_disk=exists,
                    registered_in_manifest=True,
                )
            )

        # Detect unregistered .parquet files in lake_root
        unregistered_count = 0
        if lake_root.exists():
            for p_file in lake_root.rglob("*.parquet"):
                resolved = p_file.resolve().as_posix()
                if resolved not in registered_paths:
                    unregistered_count += 1
                    storage_objects.append(
                        StorageObjectDescriptor(
                            object_id=f"obj:lake:unreg:{p_file.name}",
                            asset_id=asset_id,
                            storage_backend="parquet_lake",
                            data_layer="lake",
                            data_format="parquet",
                            location_key=resolved,
                            partition=p_file.parent.name,
                            size_bytes=p_file.stat().st_size,
                            row_count=None,
                            exists_on_disk=True,
                            registered_in_manifest=False,
                        )
                    )

        availability = (
            "unavailable"
            if manifest_corrupt or not manifest_path.exists()
            else ("degraded" if missing_count > 0 else "available")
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
            logical_record_count=total_rows,
            physical_row_count=total_rows,
            physical_size_bytes=total_bytes,
            created_at=min_ts,
            updated_at=max_ts,
            last_ingested_at=max_ts,
            availability_status=availability,
            freshness_status="available" if files_meta else "empty",
            quality_status="failed" if (manifest_corrupt or missing_count > 0) else "not_evaluated",
            collected_at=now_iso,
            tags=("parquet", "lake", "zstd", "partitioned"),
            metadata={
                "lake_root": lake_root.as_posix(),
                "manifest_exists": manifest_path.exists(),
                "manifest_corrupt": manifest_corrupt,
                "registered_files": len(files_meta),
                "missing_files": missing_count,
                "unregistered_files": unregistered_count,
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
                evidence_ref=manifest_path.as_posix(),
                recorded_at=now_iso,
            )
        ]

        return CollectorResult(assets=[asset], storage_objects=storage_objects, lineage_edges=edges)


class ReadModelCollector(MetadataCollector):
    """Collect metadata from the CQRS ReadModel projection."""

    collector_id = "read_model"

    def collect(self, now_iso: str) -> CollectorResult:
        """Read projection stats without full table or log scans."""
        try:
            from foundry.console.api.projection import _read_model

            model = _read_model()
            stats = model.stats()
            geo = model.geospatial_positions_page(limit=10, offset=0)
            entities = int(stats.get("entities", 0))
            assertions = int(stats.get("assertions", 0))
            located = int(geo.total)
            avail = "available"
        except Exception:
            entities = None
            assertions = None
            located = None
            avail = "unavailable"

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
            updated_at=now_iso,
            availability_status=avail,
            freshness_status="available" if avail == "available" else "unknown",
            quality_status="not_evaluated",
            collected_at=now_iso,
            tags=("cqrs", "read-model", "entities", "assertions"),
            schema_fields=(
                {"name": "entity_id", "physical_type": "string", "logical_type": "urn"},
                {"name": "entity_type", "physical_type": "string", "logical_type": "class_iri"},
                {"name": "aliases", "physical_type": "array", "logical_type": "string[]"},
                {"name": "location_uri", "physical_type": "string", "logical_type": "uri"},
            ),
            metadata={"entities": entities, "assertions": assertions, "located": located},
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
        return CollectorResult(assets=[asset], lineage_edges=[edge])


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
                        freshness_status="available",
                        quality_status="not_evaluated",
                        collected_at=now_iso,
                        tags=("rdf", "turtle", "semantic"),
                        metadata={"file_path": ttl.resolve().as_posix()},
                    )
                )
                storage_objects.append(
                    StorageObjectDescriptor(
                        object_id=f"obj:{aid}",
                        asset_id=aid,
                        storage_backend="local_fs",
                        data_layer="semantic",
                        data_format="turtle",
                        location_key=ttl.resolve().as_posix(),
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
                        freshness_status="available",
                        quality_status="passed" if st["status"] != "error" else "failed",
                        collected_at=now_iso,
                        tags=("ontology", "owl", st["module"]),
                        ontology_classes=(st["module_iri"],),
                        metadata={"file_path": mod_file.as_posix(), "module_iri": st["module_iri"]},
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
                        )
                    )
        except Exception:
            pass

        # 3. Reference dataset directory
        ref_root = reference_path()
        if ref_root.exists():
            ref_files = list(ref_root.glob("*"))
            total_ref_bytes = sum(f.stat().st_size for f in ref_files if f.is_file())
            assets.append(
                AssetDescriptor(
                    asset_id="dataset:reference:root",
                    name="Reference Datasets",
                    description="Downloaded external reference datasets (Wikidata/OpenWaters/FAA).",
                    asset_type="reference_dataset",
                    data_layer="reference",
                    source_id=None,
                    storage_backend="local_fs",
                    data_format="mixed",
                    physical_size_bytes=total_ref_bytes,
                    availability_status="available" if ref_files else "empty",
                    freshness_status="available" if ref_files else "empty",
                    collected_at=now_iso,
                    tags=("reference",),
                    metadata={"reference_root": ref_root.as_posix(), "file_count": len(ref_files)},
                )
            )

        return CollectorResult(assets=assets, storage_objects=storage_objects, snapshots=snapshots)


def default_collectors() -> list[MetadataCollector]:
    """Return the standard list of incremental metadata collectors."""
    return [
        SourceRegistryCollector(),
        EventLogCollector(),
        ParquetLakeCollector(),
        ReadModelCollector(),
        OntologyAndDatasetCollector(),
    ]
