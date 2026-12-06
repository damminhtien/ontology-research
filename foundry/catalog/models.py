"""Typed domain models for the Data Catalog metadata projection."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class AssetDescriptor:
    """Logical catalog asset separating identity from physical storage."""

    asset_id: str
    name: str
    description: str
    asset_type: str
    data_layer: str
    source_id: str | None
    storage_backend: str
    data_format: str
    schema_version: str | None = None
    contract_version: str | None = None
    logical_record_count: int | None = None
    physical_row_count: int | None = None
    physical_size_bytes: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
    last_ingested_at: str | None = None
    availability_status: str = "available"
    freshness_status: str = "unknown"
    quality_status: str = "not_evaluated"
    collected_at: str = ""
    tags: tuple[str, ...] = ()
    ontology_classes: tuple[str, ...] = ()
    ontology_properties: tuple[str, ...] = ()
    schema_fields: tuple[dict[str, Any], ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class DatasetDescriptor:
    """Logical dataset wrapper referencing its storage objects and schema."""

    asset: AssetDescriptor
    storage_object_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class StorageObjectDescriptor:
    """Physical file, partition, or table backing one or more logical assets."""

    object_id: str
    asset_id: str
    storage_backend: str
    data_layer: str
    data_format: str
    location_key: str
    partition: str | None = None
    size_bytes: int | None = None
    row_count: int | None = None
    checksum: str | None = None
    min_timestamp: str | None = None
    max_timestamp: str | None = None
    exists_on_disk: bool | None = None
    registered_in_manifest: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class DatasetSnapshot:
    """Historical or current dataset snapshot metadata."""

    snapshot_id: str
    asset_id: str
    parent_snapshot_id: str | None
    created_at: str
    source_revision: str | None = None
    checksum: str | None = None
    record_count: int | None = None
    size_bytes: int | None = None
    schema_version: str | None = None
    mapping_version: str | None = None
    ontology_version: str | None = None
    ingestion_run_id: str | None = None
    event_watermark: str | None = None
    availability_status: str = "available"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class DatasetProfile:
    """Cached statistical profile distinguishing exact, estimated, and sampled stats."""

    asset_id: str
    profiled_at: str
    stat_mode: str  # "exact" | "sampled" | "estimated" | "unavailable"
    sample_size: int | None
    record_count: int | None
    dataset_version: str | None
    fields: tuple[dict[str, Any], ...] = ()
    sampling_method: str = "not_recorded"
    sampling_offsets: tuple[int, ...] = ()
    duplicate_count: int | None = None
    earliest_timestamp: str | None = None
    latest_timestamp: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class QualityReport:
    """Dataset quality evaluation separated into physical, structural, and semantic checks."""

    asset_id: str
    evaluated_at: str
    overall_status: str
    checks: tuple[dict[str, Any], ...] = ()
    policy_version: str = "2"

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class LineageEdge:
    """Evidence-backed directed lineage dependency edge."""

    edge_id: str
    upstream_id: str
    downstream_id: str
    relationship_type: str
    granularity: str = "dataset"
    completeness: str = "partial"
    ingestion_run_id: str | None = None
    mapping_version: str | None = None
    evidence_ref: str | None = None
    recorded_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dictionary."""
        return asdict(self)
