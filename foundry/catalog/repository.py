"""SQLite-backed indexed metadata repository for the Data Catalog."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from foundry.catalog.models import (
    AssetDescriptor,
    DatasetProfile,
    DatasetSnapshot,
    LineageEdge,
    QualityReport,
    StorageObjectDescriptor,
)

SORT_COLUMNS = {
    "name": "name",
    "updated_at": "COALESCE(updated_at, '')",
    "record_count": "COALESCE(logical_record_count, -1)",
    "size_bytes": "COALESCE(physical_size_bytes, -1)",
    "asset_type": "asset_type",
    "data_layer": "data_layer",
}


class CatalogRepository:
    """Indexed SQLite projection for catalog assets, storage, snapshots, profiles, and lineage."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        """Initialise the repository and create the SQLite schema."""
        self._db_path = str(db_path)
        self._lock = threading.RLock()
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS assets (
                    asset_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    asset_type TEXT NOT NULL,
                    data_layer TEXT NOT NULL,
                    source_id TEXT,
                    storage_backend TEXT NOT NULL,
                    data_format TEXT NOT NULL,
                    schema_version TEXT,
                    contract_version TEXT,
                    logical_record_count INTEGER,
                    physical_row_count INTEGER,
                    physical_size_bytes INTEGER,
                    created_at TEXT,
                    updated_at TEXT,
                    last_ingested_at TEXT,
                    availability_status TEXT NOT NULL,
                    freshness_status TEXT NOT NULL,
                    quality_status TEXT NOT NULL,
                    collected_at TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    ontology_classes_json TEXT NOT NULL,
                    ontology_properties_json TEXT NOT NULL,
                    schema_fields_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    search_text TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_assets_type ON assets(asset_type);
                CREATE INDEX IF NOT EXISTS idx_assets_layer ON assets(data_layer);
                CREATE INDEX IF NOT EXISTS idx_assets_source ON assets(source_id);
                CREATE INDEX IF NOT EXISTS idx_assets_backend ON assets(storage_backend);
                CREATE INDEX IF NOT EXISTS idx_assets_format ON assets(data_format);
                CREATE INDEX IF NOT EXISTS idx_assets_freshness ON assets(freshness_status);
                CREATE INDEX IF NOT EXISTS idx_assets_quality ON assets(quality_status);
                CREATE INDEX IF NOT EXISTS idx_assets_updated ON assets(updated_at);

                CREATE TABLE IF NOT EXISTS storage_objects (
                    object_id TEXT PRIMARY KEY,
                    asset_id TEXT NOT NULL,
                    storage_backend TEXT NOT NULL,
                    data_layer TEXT NOT NULL,
                    data_format TEXT NOT NULL,
                    location_key TEXT NOT NULL,
                    partition TEXT,
                    size_bytes INTEGER,
                    row_count INTEGER,
                    checksum TEXT,
                    min_timestamp TEXT,
                    max_timestamp TEXT,
                    exists_on_disk INTEGER,
                    registered_in_manifest INTEGER NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_storage_asset ON storage_objects(asset_id);
                CREATE INDEX IF NOT EXISTS idx_storage_loc ON storage_objects(location_key);

                CREATE TABLE IF NOT EXISTS snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    asset_id TEXT NOT NULL,
                    parent_snapshot_id TEXT,
                    created_at TEXT NOT NULL,
                    source_revision TEXT,
                    checksum TEXT,
                    record_count INTEGER,
                    size_bytes INTEGER,
                    schema_version TEXT,
                    mapping_version TEXT,
                    ontology_version TEXT,
                    ingestion_run_id TEXT,
                    event_watermark TEXT,
                    availability_status TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_snapshots_asset ON snapshots(asset_id);

                CREATE TABLE IF NOT EXISTS profiles (
                    asset_id TEXT PRIMARY KEY,
                    profile_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS quality_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    asset_id TEXT NOT NULL,
                    evaluated_at TEXT NOT NULL,
                    overall_status TEXT NOT NULL,
                    report_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_quality_asset ON quality_reports(asset_id);

                CREATE TABLE IF NOT EXISTS lineage_edges (
                    edge_id TEXT PRIMARY KEY,
                    upstream_id TEXT NOT NULL,
                    downstream_id TEXT NOT NULL,
                    relationship_type TEXT NOT NULL,
                    granularity TEXT NOT NULL,
                    completeness TEXT NOT NULL,
                    ingestion_run_id TEXT,
                    mapping_version TEXT,
                    evidence_ref TEXT,
                    recorded_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_lineage_up ON lineage_edges(upstream_id);
                CREATE INDEX IF NOT EXISTS idx_lineage_down ON lineage_edges(downstream_id);

                CREATE TABLE IF NOT EXISTS checkpoints (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def clear_projection(self) -> None:
        """Clear derived catalog tables prior to a full rebuild."""
        with self._lock, self._conn:
            self._conn.executescript(
                """
                DELETE FROM assets;
                DELETE FROM storage_objects;
                DELETE FROM snapshots;
                DELETE FROM lineage_edges;
                """
            )

    def upsert_assets(self, assets: list[AssetDescriptor]) -> None:
        """Idempotently upsert logical assets."""
        rows = []
        for a in assets:
            search_parts = [
                a.asset_id,
                a.name,
                a.description,
                a.source_id or "",
                *a.tags,
                *a.ontology_classes,
                *a.ontology_properties,
                *(str(f.get("name", "")) for f in a.schema_fields),
            ]
            rows.append(
                (
                    a.asset_id,
                    a.name,
                    a.description,
                    a.asset_type,
                    a.data_layer,
                    a.source_id,
                    a.storage_backend,
                    a.data_format,
                    a.schema_version,
                    a.contract_version,
                    a.logical_record_count,
                    a.physical_row_count,
                    a.physical_size_bytes,
                    a.created_at,
                    a.updated_at,
                    a.last_ingested_at,
                    a.availability_status,
                    a.freshness_status,
                    a.quality_status,
                    a.collected_at,
                    json.dumps(list(a.tags)),
                    json.dumps(list(a.ontology_classes)),
                    json.dumps(list(a.ontology_properties)),
                    json.dumps(list(a.schema_fields)),
                    json.dumps(a.metadata),
                    " ".join(search_parts).lower(),
                )
            )
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO assets (
                    asset_id, name, description, asset_type, data_layer, source_id,
                    storage_backend, data_format, schema_version, contract_version,
                    logical_record_count, physical_row_count, physical_size_bytes,
                    created_at, updated_at, last_ingested_at, availability_status,
                    freshness_status, quality_status, collected_at, tags_json,
                    ontology_classes_json, ontology_properties_json, schema_fields_json,
                    metadata_json, search_text
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(asset_id) DO UPDATE SET
                    name=excluded.name,
                    description=excluded.description,
                    asset_type=excluded.asset_type,
                    data_layer=excluded.data_layer,
                    source_id=excluded.source_id,
                    storage_backend=excluded.storage_backend,
                    data_format=excluded.data_format,
                    schema_version=excluded.schema_version,
                    contract_version=excluded.contract_version,
                    logical_record_count=excluded.logical_record_count,
                    physical_row_count=excluded.physical_row_count,
                    physical_size_bytes=excluded.physical_size_bytes,
                    created_at=excluded.created_at,
                    updated_at=excluded.updated_at,
                    last_ingested_at=excluded.last_ingested_at,
                    availability_status=excluded.availability_status,
                    freshness_status=excluded.freshness_status,
                    quality_status=excluded.quality_status,
                    collected_at=excluded.collected_at,
                    tags_json=excluded.tags_json,
                    ontology_classes_json=excluded.ontology_classes_json,
                    ontology_properties_json=excluded.ontology_properties_json,
                    schema_fields_json=excluded.schema_fields_json,
                    metadata_json=excluded.metadata_json,
                    search_text=excluded.search_text
                """,
                rows,
            )

    def upsert_storage_objects(self, objs: list[StorageObjectDescriptor]) -> None:
        """Idempotently upsert physical storage objects."""
        rows = [
            (
                o.object_id,
                o.asset_id,
                o.storage_backend,
                o.data_layer,
                o.data_format,
                o.location_key,
                o.partition,
                o.size_bytes,
                o.row_count,
                o.checksum,
                o.min_timestamp,
                o.max_timestamp,
                None if o.exists_on_disk is None else int(o.exists_on_disk),
                int(o.registered_in_manifest),
                json.dumps(o.metadata),
            )
            for o in objs
        ]
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO storage_objects (
                    object_id, asset_id, storage_backend, data_layer, data_format,
                    location_key, partition, size_bytes, row_count, checksum,
                    min_timestamp, max_timestamp, exists_on_disk,
                    registered_in_manifest, metadata_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(object_id) DO UPDATE SET
                    asset_id=excluded.asset_id,
                    size_bytes=excluded.size_bytes,
                    row_count=excluded.row_count,
                    exists_on_disk=excluded.exists_on_disk,
                    registered_in_manifest=excluded.registered_in_manifest,
                    metadata_json=excluded.metadata_json
                """,
                rows,
            )

    def upsert_snapshots(self, snaps: list[DatasetSnapshot]) -> None:
        """Idempotently upsert dataset snapshots."""
        rows = [
            (
                s.snapshot_id,
                s.asset_id,
                s.parent_snapshot_id,
                s.created_at,
                s.source_revision,
                s.checksum,
                s.record_count,
                s.size_bytes,
                s.schema_version,
                s.mapping_version,
                s.ontology_version,
                s.ingestion_run_id,
                s.event_watermark,
                s.availability_status,
                json.dumps(s.metadata),
            )
            for s in snaps
        ]
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO snapshots (
                    snapshot_id, asset_id, parent_snapshot_id, created_at,
                    source_revision, checksum, record_count, size_bytes,
                    schema_version, mapping_version, ontology_version,
                    ingestion_run_id, event_watermark, availability_status, metadata_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(snapshot_id) DO UPDATE SET
                    record_count=excluded.record_count,
                    size_bytes=excluded.size_bytes,
                    availability_status=excluded.availability_status,
                    metadata_json=excluded.metadata_json
                """,
                rows,
            )

    def upsert_lineage_edges(self, edges: list[LineageEdge]) -> None:
        """Idempotently upsert evidence-backed lineage edges."""
        rows = [
            (
                e.edge_id,
                e.upstream_id,
                e.downstream_id,
                e.relationship_type,
                e.granularity,
                e.completeness,
                e.ingestion_run_id,
                e.mapping_version,
                e.evidence_ref,
                e.recorded_at,
            )
            for e in edges
        ]
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO lineage_edges (
                    edge_id, upstream_id, downstream_id, relationship_type,
                    granularity, completeness, ingestion_run_id, mapping_version,
                    evidence_ref, recorded_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(edge_id) DO UPDATE SET
                    completeness=excluded.completeness,
                    evidence_ref=excluded.evidence_ref
                """,
                rows,
            )

    def save_profile(self, profile: DatasetProfile) -> None:
        """Cache computed dataset profile."""
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO profiles (asset_id, profile_json) VALUES (?, ?)
                ON CONFLICT(asset_id) DO UPDATE SET profile_json=excluded.profile_json
                """,
                (profile.asset_id, json.dumps(profile.to_dict())),
            )

    def get_profile(self, asset_id: str) -> dict[str, Any] | None:
        """Retrieve cached dataset profile."""
        with self._lock:
            row = self._conn.execute(
                "SELECT profile_json FROM profiles WHERE asset_id = ?", (asset_id,)
            ).fetchone()
        return json.loads(row["profile_json"]) if row else None

    def save_quality_report(self, report: QualityReport) -> None:
        """Persist dataset quality evaluation history."""
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO quality_reports (asset_id, evaluated_at, overall_status, report_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    report.asset_id,
                    report.evaluated_at,
                    report.overall_status,
                    json.dumps(report.to_dict()),
                ),
            )

    def get_quality_history(self, asset_id: str, limit: int = 10) -> list[dict[str, Any]]:
        """Return historical quality evaluations for an asset."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT report_json FROM quality_reports
                WHERE asset_id = ? ORDER BY id DESC LIMIT ?
                """,
                (asset_id, limit),
            ).fetchall()
        return [json.loads(r["report_json"]) for r in rows]

    def search_assets(
        self,
        *,
        q: str = "",
        asset_type: str | None = None,
        data_layer: str | None = None,
        source_id: str | None = None,
        storage_backend: str | None = None,
        data_format: str | None = None,
        schema_version: str | None = None,
        freshness_status: str | None = None,
        quality_status: str | None = None,
        min_records: int | None = None,
        max_records: int | None = None,
        min_size_bytes: int | None = None,
        max_size_bytes: int | None = None,
        updated_after: str | None = None,
        updated_before: str | None = None,
        sort_by: str = "name",
        sort_dir: str = "asc",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Search and paginate indexed assets deterministically."""
        clauses = ["1=1"]
        params: list[Any] = []
        if q.strip():
            clauses.append("search_text LIKE ?")
            params.append(f"%{q.strip().lower()}%")
        for col, val in (
            ("asset_type", asset_type),
            ("data_layer", data_layer),
            ("source_id", source_id),
            ("storage_backend", storage_backend),
            ("data_format", data_format),
            ("schema_version", schema_version),
            ("freshness_status", freshness_status),
            ("quality_status", quality_status),
        ):
            if val:
                clauses.append(f"{col} = ?")
                params.append(val)
        if min_records is not None:
            clauses.append("logical_record_count >= ?")
            params.append(min_records)
        if max_records is not None:
            clauses.append("logical_record_count <= ?")
            params.append(max_records)
        if min_size_bytes is not None:
            clauses.append("physical_size_bytes >= ?")
            params.append(min_size_bytes)
        if max_size_bytes is not None:
            clauses.append("physical_size_bytes <= ?")
            params.append(max_size_bytes)
        if updated_after:
            clauses.append("updated_at >= ?")
            params.append(updated_after)
        if updated_before:
            clauses.append("updated_at <= ?")
            params.append(updated_before)

        where_sql = " AND ".join(clauses)
        sort_expr = SORT_COLUMNS.get(sort_by, "name")
        direction = "DESC" if sort_dir.lower() == "desc" else "ASC"

        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) AS c FROM assets WHERE {where_sql}", params
            ).fetchone()["c"]
            rows = self._conn.execute(
                f"""
                SELECT * FROM assets WHERE {where_sql}
                ORDER BY {sort_expr} {direction}, asset_id ASC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()
        return int(total), [self._row_to_asset_dict(r) for r in rows]

    def get_asset(self, asset_id: str) -> dict[str, Any] | None:
        """Fetch one asset by stable ID."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM assets WHERE asset_id = ?", (asset_id,)
            ).fetchone()
        return self._row_to_asset_dict(row) if row else None

    def get_storage_objects(self, asset_id: str | None = None) -> list[dict[str, Any]]:
        """Fetch physical storage objects optionally filtered by asset_id."""
        with self._lock:
            if asset_id:
                rows = self._conn.execute(
                    "SELECT * FROM storage_objects WHERE asset_id = ? ORDER BY object_id",
                    (asset_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM storage_objects ORDER BY object_id"
                ).fetchall()
        return [
            {
                "object_id": r["object_id"],
                "asset_id": r["asset_id"],
                "storage_backend": r["storage_backend"],
                "data_layer": r["data_layer"],
                "data_format": r["data_format"],
                "location_key": r["location_key"],
                "partition": r["partition"],
                "size_bytes": r["size_bytes"],
                "row_count": r["row_count"],
                "checksum": r["checksum"],
                "min_timestamp": r["min_timestamp"],
                "max_timestamp": r["max_timestamp"],
                "exists_on_disk": (
                    None if r["exists_on_disk"] is None else bool(r["exists_on_disk"])
                ),
                "registered_in_manifest": bool(r["registered_in_manifest"]),
                "metadata": json.loads(r["metadata_json"]),
            }
            for r in rows
        ]

    def get_snapshots(self, asset_id: str) -> list[dict[str, Any]]:
        """List snapshots for an asset."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM snapshots WHERE asset_id = ? ORDER BY created_at DESC",
                (asset_id,),
            ).fetchall()
        return [self._row_to_snapshot_dict(r) for r in rows]

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        """Fetch one snapshot by ID."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)
            ).fetchone()
        return self._row_to_snapshot_dict(row) if row else None

    def get_lineage_edges(self, asset_id: str | None = None) -> list[dict[str, Any]]:
        """Fetch lineage edges touching asset_id (or all edges if None)."""
        with self._lock:
            if asset_id:
                rows = self._conn.execute(
                    """
                    SELECT * FROM lineage_edges
                    WHERE upstream_id = ? OR downstream_id = ?
                    ORDER BY edge_id
                    """,
                    (asset_id, asset_id),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM lineage_edges ORDER BY edge_id").fetchall()
        return [dict(r) for r in rows]

    def set_checkpoint(self, key: str, value: str) -> None:
        """Store refresh checkpoint timestamp or cursor."""
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO checkpoints (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (key, value),
            )

    def get_checkpoint(self, key: str) -> str | None:
        """Read refresh checkpoint."""
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM checkpoints WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row else None

    @staticmethod
    def _row_to_asset_dict(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "asset_id": r["asset_id"],
            "name": r["name"],
            "description": r["description"],
            "asset_type": r["asset_type"],
            "data_layer": r["data_layer"],
            "source_id": r["source_id"],
            "storage_backend": r["storage_backend"],
            "data_format": r["data_format"],
            "schema_version": r["schema_version"],
            "contract_version": r["contract_version"],
            "logical_record_count": r["logical_record_count"],
            "physical_row_count": r["physical_row_count"],
            "physical_size_bytes": r["physical_size_bytes"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
            "last_ingested_at": r["last_ingested_at"],
            "availability_status": r["availability_status"],
            "freshness_status": r["freshness_status"],
            "quality_status": r["quality_status"],
            "collected_at": r["collected_at"],
            "tags": json.loads(r["tags_json"]),
            "ontology_classes": json.loads(r["ontology_classes_json"]),
            "ontology_properties": json.loads(r["ontology_properties_json"]),
            "schema_fields": json.loads(r["schema_fields_json"]),
            "metadata": json.loads(r["metadata_json"]),
        }

    @staticmethod
    def _row_to_snapshot_dict(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "snapshot_id": r["snapshot_id"],
            "asset_id": r["asset_id"],
            "parent_snapshot_id": r["parent_snapshot_id"],
            "created_at": r["created_at"],
            "source_revision": r["source_revision"],
            "checksum": r["checksum"],
            "record_count": r["record_count"],
            "size_bytes": r["size_bytes"],
            "schema_version": r["schema_version"],
            "mapping_version": r["mapping_version"],
            "ontology_version": r["ontology_version"],
            "ingestion_run_id": r["ingestion_run_id"],
            "event_watermark": r["event_watermark"],
            "availability_status": r["availability_status"],
            "metadata": json.loads(r["metadata_json"]),
        }
