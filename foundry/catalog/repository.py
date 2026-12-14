"""SQLite-backed indexed metadata repository for the Data Catalog."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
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
_ASSET_FTS_TRIGGER_SQL = (
    """CREATE TRIGGER IF NOT EXISTS assets_fts_insert AFTER INSERT ON assets BEGIN
           INSERT INTO assets_fts(asset_id, search_text)
           VALUES (new.asset_id, new.search_text);
       END""",
    """CREATE TRIGGER IF NOT EXISTS assets_fts_update
       AFTER UPDATE OF search_text ON assets BEGIN
           DELETE FROM assets_fts WHERE asset_id = old.asset_id;
           INSERT INTO assets_fts(asset_id, search_text)
           VALUES (new.asset_id, new.search_text);
       END""",
    """CREATE TRIGGER IF NOT EXISTS assets_fts_delete AFTER DELETE ON assets BEGIN
           DELETE FROM assets_fts WHERE asset_id = old.asset_id;
       END""",
)
_ASSET_FTS_TRIGGER_NAMES = (
    "assets_fts_insert",
    "assets_fts_update",
    "assets_fts_delete",
)


def _like_contains(value: str) -> str:
    """Build a literal substring pattern for SQLite LIKE queries."""
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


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

    def close(self) -> None:
        """Close the local SQLite connection after catalog use is complete."""
        with self._lock:
            self._conn.close()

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
                CREATE INDEX IF NOT EXISTS idx_assets_source_type ON assets(source_id, asset_type);
                CREATE INDEX IF NOT EXISTS idx_assets_backend ON assets(storage_backend);
                CREATE INDEX IF NOT EXISTS idx_assets_format ON assets(data_format);
                CREATE INDEX IF NOT EXISTS idx_assets_freshness ON assets(freshness_status);
                CREATE INDEX IF NOT EXISTS idx_assets_quality ON assets(quality_status);
                CREATE INDEX IF NOT EXISTS idx_assets_updated ON assets(updated_at);

                CREATE TABLE IF NOT EXISTS catalog_schema (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    version INTEGER NOT NULL
                );
                INSERT OR IGNORE INTO catalog_schema(singleton, version) VALUES (1, 4);
                UPDATE catalog_schema SET version = 4 WHERE singleton = 1;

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

                CREATE TABLE IF NOT EXISTS storage_history (
                    sample_date TEXT NOT NULL,
                    visibility_key TEXT NOT NULL,
                    dimension TEXT NOT NULL,
                    dimension_value TEXT NOT NULL,
                    object_count INTEGER NOT NULL,
                    known_bytes INTEGER NOT NULL,
                    unknown_size_objects INTEGER NOT NULL,
                    PRIMARY KEY (sample_date, visibility_key, dimension, dimension_value)
                );
                CREATE INDEX IF NOT EXISTS idx_storage_history_date
                    ON storage_history(sample_date);

                CREATE TABLE IF NOT EXISTS asset_versions (
                    asset_id TEXT PRIMARY KEY,
                    version TEXT NOT NULL
                );
                """
            )
            try:
                self._conn.execute(
                    """CREATE VIRTUAL TABLE IF NOT EXISTS assets_fts
                       USING fts5(asset_id UNINDEXED, search_text, tokenize='trigram')"""
                )
                for statement in _ASSET_FTS_TRIGGER_SQL:
                    self._conn.execute(statement)
                indexed = self._conn.execute("SELECT count(*) FROM assets_fts").fetchone()[0]
                assets = self._conn.execute("SELECT count(*) FROM assets").fetchone()[0]
                if assets and not indexed:
                    self._conn.execute(
                        "INSERT INTO assets_fts(asset_id, search_text) "
                        "SELECT asset_id, search_text FROM assets"
                    )
                self._fts_enabled = True
            except sqlite3.OperationalError:
                self._fts_enabled = False

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        """Join an outer projection transaction or own one write transaction."""
        with self._lock:
            owns_transaction = not self._conn.in_transaction
            if owns_transaction:
                self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                if owns_transaction:
                    self._conn.commit()
            except Exception:
                if owns_transaction:
                    self._conn.rollback()
                raise

    def replace_projection(
        self,
        *,
        assets: list[AssetDescriptor],
        storage_objects: list[StorageObjectDescriptor],
        snapshots: list[DatasetSnapshot],
        lineage_edges: list[LineageEdge],
        refreshed_at: str,
    ) -> None:
        """Replace collector-owned projection rows and checkpoint atomically."""
        with self._write_transaction():
            if self._fts_enabled:
                for trigger_name in _ASSET_FTS_TRIGGER_NAMES:
                    self._conn.execute(f"DROP TRIGGER IF EXISTS {trigger_name}")
                self._conn.execute("DELETE FROM assets_fts")
            self._conn.execute("DELETE FROM assets")
            self._conn.execute("DELETE FROM storage_objects")
            # Keep observed append-log checkpoints; other snapshots are collector-owned.
            self._conn.execute(
                "DELETE FROM snapshots WHERE asset_id NOT LIKE 'dataset:event_log:%'"
            )
            self._conn.execute("DELETE FROM lineage_edges")
            self._conn.execute("DELETE FROM asset_versions")
            self.upsert_assets(assets)
            self.upsert_storage_objects(storage_objects)
            self.upsert_snapshots(snapshots)
            self.upsert_lineage_edges(lineage_edges)
            if self._fts_enabled:
                self._conn.execute(
                    "INSERT INTO assets_fts(asset_id, search_text) "
                    "SELECT asset_id, search_text FROM assets"
                )
                for statement in _ASSET_FTS_TRIGGER_SQL:
                    self._conn.execute(statement)
            self._record_asset_versions(assets, storage_objects)
            self._record_storage_history(assets, storage_objects, refreshed_at)
            self.set_checkpoint("projection_contract_version", "5")
            self.set_checkpoint("last_refresh_at", refreshed_at)

    def _record_storage_history(
        self,
        assets: list[AssetDescriptor],
        storage_objects: list[StorageObjectDescriptor],
        refreshed_at: str,
    ) -> None:
        """Persist a compact, visibility-scoped daily storage sample."""
        sample_date = refreshed_at[:10]
        asset_by_id = {asset.asset_id: asset for asset in assets}
        unique_objects: dict[str, tuple[StorageObjectDescriptor, AssetDescriptor]] = {}
        for obj in sorted(storage_objects, key=lambda item: (item.location_key, item.asset_id)):
            asset = asset_by_id.get(obj.asset_id)
            if asset is None:
                continue
            unique_objects.setdefault(obj.location_key, (obj, asset))

        aggregates: dict[tuple[str, str, str], list[int]] = {}
        for obj, asset in unique_objects.values():
            if asset.source_id:
                visibility_key = asset.source_id
            elif asset.asset_type in {"ontology_module", "rdf_dataset"}:
                visibility_key = "public"
            else:
                visibility_key = "internal"
            dimensions = (
                ("backend", obj.storage_backend),
                ("layer", obj.data_layer),
                ("format", obj.data_format),
                ("partition", obj.partition or "unpartitioned"),
                ("dataset", asset.asset_id),
            )
            for dimension, value in dimensions:
                counts = aggregates.setdefault((visibility_key, dimension, value), [0, 0, 0])
                counts[0] += 1
                if obj.size_bytes is None:
                    counts[2] += 1
                else:
                    counts[1] += obj.size_bytes

        self._conn.execute("DELETE FROM storage_history WHERE sample_date = ?", (sample_date,))
        self._conn.executemany(
            """INSERT INTO storage_history (
                   sample_date, visibility_key, dimension, dimension_value,
                   object_count, known_bytes, unknown_size_objects
               ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (sample_date, *key, values[0], values[1], values[2])
                for key, values in sorted(aggregates.items())
            ],
        )
        self._conn.execute(
            "DELETE FROM storage_history WHERE sample_date < date(?, '-90 days')",
            (sample_date,),
        )

    def _record_asset_versions(
        self,
        assets: list[AssetDescriptor],
        storage_objects: list[StorageObjectDescriptor],
    ) -> None:
        """Store stable content-derived version fingerprints for profile caching."""
        objects_by_asset: dict[str, list[StorageObjectDescriptor]] = {}
        for obj in storage_objects:
            objects_by_asset.setdefault(obj.asset_id, []).append(obj)
        rows = []
        for asset in sorted(assets, key=lambda item: item.asset_id):
            content = {
                "schema_version": asset.schema_version,
                "contract_version": asset.contract_version,
                "updated_at": asset.updated_at,
                "logical_record_count": asset.logical_record_count,
                "physical_row_count": asset.physical_row_count,
                "physical_size_bytes": asset.physical_size_bytes,
                "schema_fields": asset.schema_fields,
                "ontology_classes": asset.ontology_classes,
                "ontology_properties": asset.ontology_properties,
                "objects": [
                    {
                        "object_id": obj.object_id,
                        "location_key": obj.location_key,
                        "size_bytes": obj.size_bytes,
                        "row_count": obj.row_count,
                        "checksum": obj.checksum,
                        "max_timestamp": obj.max_timestamp,
                        "exists_on_disk": obj.exists_on_disk,
                        "metadata": obj.metadata,
                    }
                    for obj in sorted(
                        objects_by_asset.get(asset.asset_id, []),
                        key=lambda item: item.object_id,
                    )
                ],
            }
            encoded = json.dumps(content, sort_keys=True, separators=(",", ":"), default=str)
            rows.append((asset.asset_id, hashlib.sha256(encoded.encode("utf-8")).hexdigest()))
        self._conn.executemany("INSERT INTO asset_versions(asset_id, version) VALUES (?, ?)", rows)

    def clear_projection(self) -> None:
        """Clear derived catalog tables prior to a full rebuild."""
        with self._write_transaction():
            self._conn.execute("DELETE FROM assets")
            self._conn.execute("DELETE FROM storage_objects")
            self._conn.execute("DELETE FROM snapshots")
            self._conn.execute("DELETE FROM lineage_edges")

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
                *(f"{key} {value}" for field in a.schema_fields for key, value in field.items()),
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
        with self._write_transaction():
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
        with self._write_transaction():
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
        with self._write_transaction():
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
        with self._write_transaction():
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
        with self._write_transaction():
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
        with self._write_transaction():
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
            self._conn.execute(
                "UPDATE assets SET quality_status = ? WHERE asset_id = ?",
                (report.overall_status, report.asset_id),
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
        reports = [self._public_metadata(json.loads(r["report_json"])) for r in rows]
        for report in reports:
            report.setdefault("policy_version", "legacy_unverified")
        return reports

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
        visible_source_ids: tuple[str, ...] | None = None,
        include_public: bool = True,
        sort_by: str = "name",
        sort_dir: str = "asc",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Search and paginate indexed assets deterministically."""
        clauses = ["1=1"]
        params: list[Any] = []
        if q.strip():
            has_selective_filter = visible_source_ids is not None or any(
                value
                for value in (
                    asset_type,
                    data_layer,
                    source_id,
                    storage_backend,
                    data_format,
                    schema_version,
                    freshness_status,
                    quality_status,
                )
            )
            if self._fts_enabled and len(q.strip()) >= 3 and not has_selective_filter:
                clauses.append(
                    "asset_id IN (SELECT asset_id FROM assets_fts WHERE search_text MATCH ?)"
                )
                params.append('"' + q.strip().replace('"', '""') + '"')
            else:
                clauses.append("search_text LIKE ? ESCAPE '\\'")
                params.append(_like_contains(q.strip().lower()))
        if visible_source_ids is not None:
            visibility = []
            if include_public:
                visibility.append("asset_type IN ('ontology_module', 'rdf_dataset')")
            if visible_source_ids:
                visibility.append(
                    "source_id IN (" + ",".join("?" for _ in visible_source_ids) + ")"
                )
                params.extend(visible_source_ids)
            clauses.append("(" + " OR ".join(visibility or ["0=1"]) + ")")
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

    def get_asset(self, asset_id: str, *, include_internal: bool = False) -> dict[str, Any] | None:
        """Fetch one asset, hiding server-side paths from public responses."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM assets WHERE asset_id = ?", (asset_id,)
            ).fetchone()
        return self._row_to_asset_dict(row, include_internal=include_internal) if row else None

    def asset_visibility_map(self) -> dict[str, dict[str, str | None]]:
        """Read the compact ownership index used to scope storage aggregates."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT asset_id, asset_type, source_id FROM assets"
            ).fetchall()
        return {
            row["asset_id"]: {"asset_type": row["asset_type"], "source_id": row["source_id"]}
            for row in rows
        }

    def get_storage_objects(
        self, asset_id: str | None = None, *, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """Fetch physical storage objects optionally filtered by asset_id."""
        with self._lock:
            if asset_id and limit is not None:
                rows = self._conn.execute(
                    "SELECT * FROM storage_objects WHERE asset_id = ? ORDER BY object_id LIMIT ?",
                    (asset_id, limit),
                ).fetchall()
            elif asset_id:
                rows = self._conn.execute(
                    "SELECT * FROM storage_objects WHERE asset_id = ? ORDER BY object_id",
                    (asset_id,),
                ).fetchall()
            elif limit is not None:
                rows = self._conn.execute(
                    "SELECT * FROM storage_objects ORDER BY object_id LIMIT ?", (limit,)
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
                "location_key": (
                    r["location_key"]
                    if r["location_key"].startswith("catalog://")
                    else f"catalog-object://{r['object_id']}"
                ),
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
                "metadata": self._public_metadata(json.loads(r["metadata_json"])),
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

    def get_lineage_edges(
        self, asset_id: str | None = None, *, limit: int = 10_000
    ) -> list[dict[str, Any]]:
        """Fetch lineage edges touching asset_id (or all edges if None)."""
        bounded_limit = min(max(limit, 1), 10_001)
        with self._lock:
            if asset_id:
                rows = self._conn.execute(
                    """
                    SELECT * FROM lineage_edges
                    WHERE upstream_id = ? OR downstream_id = ?
                    ORDER BY edge_id LIMIT ?
                    """,
                    (asset_id, asset_id, bounded_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM lineage_edges ORDER BY edge_id LIMIT ?", (bounded_limit,)
                ).fetchall()
        return [
            {**dict(r), "evidence_ref": self._public_evidence_ref(r["evidence_ref"])} for r in rows
        ]

    def set_checkpoint(self, key: str, value: str) -> None:
        """Store refresh checkpoint timestamp or cursor."""
        with self._write_transaction():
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

    def get_storage_history(
        self,
        *,
        visible_source_ids: tuple[str, ...] | None,
        include_internal: bool,
        limit: int = 90,
    ) -> list[dict[str, Any]]:
        """Return daily deduplicated storage totals visible to the caller."""
        clauses = ["dimension = 'backend'"]
        params: list[Any] = []
        visibility = ["public", *(visible_source_ids or ())]
        if visible_source_ids is not None:
            if include_internal:
                visibility.append("internal")
            clauses.append("visibility_key IN (" + ",".join("?" for _ in visibility) + ")")
            params.extend(visibility)
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT sample_date, SUM(object_count) AS object_count,
                           SUM(known_bytes) AS known_bytes,
                           SUM(unknown_size_objects) AS unknown_size_objects
                    FROM storage_history WHERE {" AND ".join(clauses)}
                    GROUP BY sample_date ORDER BY sample_date DESC LIMIT ?""",
                [*params, min(max(limit, 1), 90)],
            ).fetchall()
        history = [
            {
                "sample_date": row["sample_date"],
                "object_count": int(row["object_count"]),
                "bytes": (None if row["unknown_size_objects"] else int(row["known_bytes"])),
                "unknown_size_objects": int(row["unknown_size_objects"]),
            }
            for row in rows
        ]
        return list(reversed(history))

    def get_asset_version(self, asset_id: str) -> str | None:
        """Read the stable version fingerprint refreshed with the projection."""
        with self._lock:
            row = self._conn.execute(
                "SELECT version FROM asset_versions WHERE asset_id = ?", (asset_id,)
            ).fetchone()
        return row["version"] if row else None

    @staticmethod
    def _row_to_asset_dict(r: sqlite3.Row, *, include_internal: bool = False) -> dict[str, Any]:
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
            "schema_fields": CatalogRepository._public_metadata(
                json.loads(r["schema_fields_json"])
            ),
            "metadata": (
                json.loads(r["metadata_json"])
                if include_internal
                else CatalogRepository._public_metadata(json.loads(r["metadata_json"]))
            ),
        }

    @staticmethod
    def _public_metadata(value: Any) -> Any:
        """Recursively remove credentials and local filesystem locations."""
        private_suffixes = ("_path", "_root", "_directory", "_file")
        private_names = {
            "api_key",
            "apikey",
            "authorization",
            "credentials",
            "headers",
            "password",
            "secret",
            "token",
        }
        if isinstance(value, dict):
            return {
                key: CatalogRepository._public_metadata(item)
                for key, item in value.items()
                if key.lower() not in {"path", "file_path", "root", "crawl_root"}
                and key.lower() not in private_names
                and not key.lower().endswith(("_token", "_secret", "_password", "_api_key"))
                and not key.lower().endswith(private_suffixes)
            }
        if isinstance(value, (list, tuple)):
            return [CatalogRepository._public_metadata(item) for item in value]
        if isinstance(value, str) and Path(value).is_absolute():
            return "catalog://internal/location-redacted"
        return value

    @staticmethod
    def _public_evidence_ref(value: str | None) -> str | None:
        """Hide legacy absolute evidence paths while keeping registered references."""
        if value and Path(value).is_absolute():
            return "catalog://evidence/registered"
        return value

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
            "metadata": CatalogRepository._public_metadata(json.loads(r["metadata_json"])),
        }
