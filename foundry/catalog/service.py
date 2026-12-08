"""CatalogService: orchestrates metadata refresh, profiling, bounded previews, quality & lineage."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import statistics
import threading
import time
from collections import Counter
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from rdflib import RDF, Graph

from foundry.catalog.collectors import MetadataCollector, default_collectors
from foundry.catalog.models import (
    DatasetProfile,
    QualityReport,
)
from foundry.catalog.repository import CatalogRepository
from foundry.console.api.provenance_access import ProvenanceScope
from foundry.events import EventLog
from foundry.lake import default_lake_root
from foundry.paths import (
    crawl_path,
    data_root,
    demo_event_log_path,
    production_event_log_path,
    reference_path,
)
from foundry.provenance import normalize_source_id

MAX_PREVIEW_ROWS = 500
MAX_PREVIEW_BYTES = 512 * 1024  # 512 KB cap per preview response
MAX_PREVIEW_OFFSET = 10_000_000
MAX_PREVIEW_SCAN_ROWS = 100_000
MAX_PREVIEW_FILES = 1_000
MAX_PREVIEW_SCAN_BYTES = 8 * 1024 * 1024
MAX_LINEAGE_NODES = 250
MAX_LINEAGE_EDGES = 500


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class CatalogPathError(ValueError):
    """Raised when an asset path fails sandbox boundary validation."""


class CatalogService:
    """Derived metadata projection service for the Production Data Catalog."""

    def __init__(
        self,
        repository: CatalogRepository | None = None,
        collectors: list[MetadataCollector] | None = None,
    ) -> None:
        """Initialise service with an optional repository and collector list."""
        self.repo = repository or CatalogRepository(data_root() / "catalog" / "catalog.sqlite3")
        self.collectors = collectors if collectors is not None else default_collectors()
        self._refresh_lock = threading.RLock()

    def refresh(self, *, force: bool = False) -> dict[str, Any]:
        """Idempotently refresh catalog metadata from all registered collectors."""
        with self._refresh_lock:
            now_iso = _utc_now()
            all_assets = []
            all_objects = []
            all_snapshots = []
            all_edges = []

            for collector in self.collectors:
                res = collector.collect(now_iso)
                all_assets.extend(res.assets)
                all_objects.extend(res.storage_objects)
                all_snapshots.extend(res.snapshots)
                all_edges.extend(res.lineage_edges)

            self.repo.replace_projection(
                assets=all_assets,
                storage_objects=all_objects,
                snapshots=all_snapshots,
                lineage_edges=all_edges,
                refreshed_at=now_iso,
            )
            return {
                "refreshed": True,
                "last_refresh_at": now_iso,
                "assets": len(all_assets),
                "storage_objects": len(all_objects),
                "snapshots": len(all_snapshots),
                "lineage_edges": len(all_edges),
            }

    def ensure_populated(self) -> None:
        """Populate catalog lazily on first read if empty."""
        total, _ = self.repo.search_assets(limit=1)
        projection_version = self.repo.get_checkpoint("projection_contract_version")
        if total == 0 or projection_version != "5":
            with self._refresh_lock:
                total, _ = self.repo.search_assets(limit=1)
                projection_version = self.repo.get_checkpoint("projection_contract_version")
                if total == 0 or projection_version != "5":
                    self.refresh(force=True)

    def search_assets(self, **kwargs: Any) -> dict[str, Any]:
        """Search catalog metadata with server-side pagination (default 50, max 200)."""
        self.ensure_populated()
        limit = min(max(int(kwargs.pop("limit", 50)), 1), 200)
        offset = max(int(kwargs.pop("offset", 0)), 0)
        scope = kwargs.pop("scope", None) or ProvenanceScope()
        visible_source_ids = self._visible_source_ids(scope)
        if kwargs.get("source_id"):
            kwargs["source_id"] = normalize_source_id(str(kwargs["source_id"]))
        total, items = self.repo.search_assets(
            limit=limit,
            offset=offset,
            visible_source_ids=visible_source_ids,
            include_public=True,
            **kwargs,
        )
        return {
            "api_version": "v1",
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(items) < total,
            "items": items,
        }

    def get_asset_detail(
        self, asset_id: str, *, scope: ProvenanceScope | None = None
    ) -> dict[str, Any] | None:
        """Return full 8-section detail payload for one logical asset."""
        self.ensure_populated()
        try:
            asset = self._get_authorized_asset(asset_id, scope)
        except KeyError:
            return None
        if asset is None:
            return None
        return {
            "asset": asset,
            "storage_objects": self.repo.get_storage_objects(asset_id),
            "profile": self.repo.get_profile(asset_id),
            "snapshots": self.repo.get_snapshots(asset_id),
            "quality_history": self.repo.get_quality_history(asset_id, limit=5),
            "lineage": self.get_lineage(asset_id, depth=2, scope=scope),
            "ontology_coverage": self.ontology_coverage(asset_id=asset_id, scope=scope),
        }

    def preview_dataset(
        self,
        asset_id: str,
        *,
        limit: int = 100,
        offset: int = 0,
        sort_by: str | None = None,
        filter_col: str | None = None,
        filter_val: str | None = None,
        filter_operator: str = "contains",
        columns: list[str] | None = None,
        record_type: str = "locations",
        scope: ProvenanceScope | None = None,
    ) -> dict[str, Any]:
        """Return bounded, format-aware preview records under row, byte, and path limits."""
        self.ensure_populated()
        scope = scope or ProvenanceScope()
        asset = self._get_authorized_asset(asset_id, scope, include_internal=True)

        bounded_limit = min(max(limit, 1), MAX_PREVIEW_ROWS)
        bounded_offset = max(offset, 0)
        if bounded_offset > MAX_PREVIEW_OFFSET:
            raise ValueError(f"preview offset exceeds {MAX_PREVIEW_OFFSET}")
        fmt = asset["data_format"]
        meta = asset.get("metadata", {})
        records: list[dict[str, Any]] = []
        total_available: int | None = asset.get("logical_record_count")
        has_more: bool | None = None
        preview_status = "available"
        filter_scope = "dataset" if filter_col and filter_val is not None else "none"
        sort_scope = "page" if sort_by else "none"

        if asset["asset_type"] == "canonical_event_log":
            path = self._asset_location_path(asset, fallback_key="file_path")
            if path.is_file():
                log = EventLog(path)
                if filter_col and filter_val is not None:
                    records, has_more = self._preview_filtered_events(
                        log,
                        limit=bounded_limit,
                        offset=bounded_offset,
                        filter_col=filter_col,
                        filter_val=filter_val,
                        filter_operator=filter_operator,
                        scope=scope,
                    )
                    total_available = None
                    filter_scope = "bounded_index_scan"
                    if has_more is None:
                        preview_status = "scan_row_limit"
                else:
                    total_available, events = log.recent_events(
                        limit=bounded_limit,
                        offset=bounded_offset,
                    )
                    records = [
                        {
                            "event_id": ev.event_id,
                            "event_type": ev.event_type,
                            "occurred_at": ev.occurred_at,
                            "payload": self._redact_provenance(ev.payload, scope),
                        }
                        for ev in events
                    ]
                    has_more = (
                        bounded_offset + len(records) < total_available
                        if total_available is not None
                        else None
                    )

        elif asset["asset_type"] == "raw_archive":
            manifest_path = self._resolve_location_uri(str(meta.get("manifest_location", "")))
            records, total_available, has_more = self._preview_raw_archive(
                manifest_path,
                limit=bounded_limit,
                offset=bounded_offset,
                filter_col=filter_col,
                filter_val=filter_val,
                filter_operator=filter_operator,
                scope=scope,
            )
            if filter_col and filter_val is not None:
                total_available = None
                filter_scope = "bounded_manifest_tail"
                if has_more is None:
                    preview_status = "scan_row_limit"

        elif asset["asset_type"] == "read_model":
            from foundry.console.api.projection import _read_model

            model = _read_model()
            read_model_columns = {
                "locations": {
                    "entity_id",
                    "name",
                    "entity_type",
                    "location_uri",
                    "observed_at",
                    "recorded_at",
                    "latitude",
                    "longitude",
                    "source_ids",
                    "assertion_ids",
                },
                "entities": {"entity_id", "entity_type", "name", "first_seen", "last_event_time"},
                "assertions": {
                    "assertion_id",
                    "subject_id",
                    "subject_status",
                    "predicate_iri",
                    "valid_from",
                    "valid_until",
                    "recorded_at",
                    "status",
                    "evidence_quality",
                },
            }
            supported_columns = read_model_columns.get(record_type, set())
            safe_filter_col = filter_col if filter_col in supported_columns else None
            safe_sort_by = sort_by if sort_by in supported_columns else None
            if safe_filter_col and filter_val is not None and filter_operator != "contains":
                if safe_filter_col in {"latitude", "longitude"}:
                    try:
                        float(filter_val)
                    except ValueError as exc:
                        raise ValueError(
                            f"filter value for {safe_filter_col} must be numeric"
                        ) from exc
                elif safe_filter_col in {
                    "first_seen",
                    "last_event_time",
                    "observed_at",
                    "recorded_at",
                    "valid_from",
                    "valid_until",
                }:
                    try:
                        datetime.fromisoformat(filter_val.replace("Z", "+00:00"))
                    except ValueError as exc:
                        raise ValueError(
                            f"filter value for {safe_filter_col} must be an ISO timestamp"
                        ) from exc
            if filter_col and filter_val is not None:
                filter_scope = "read_model_index" if safe_filter_col else "unsupported_column"
            if sort_by:
                sort_scope = "read_model_index" if safe_sort_by else "unsupported_column"
            query_options = {
                "limit": bounded_limit,
                "offset": bounded_offset,
                "filter_col": safe_filter_col,
                "filter_val": filter_val if safe_filter_col else None,
                "filter_operator": filter_operator,
                "sort_by": safe_sort_by,
            }
            if record_type == "entities" and hasattr(model, "catalog_entities_page"):
                page = model.catalog_entities_page(**query_options)
            elif record_type == "assertions" and hasattr(model, "catalog_assertions_page"):
                page = model.catalog_assertions_page(**query_options)
            else:
                page = model.geospatial_positions_page(**query_options)
            total_available = page.total
            records = [item if isinstance(item, dict) else item.__dict__ for item in page.items]
            has_more = page.has_more

        elif asset["asset_type"] in {"parquet_dataset", "reference_dataset"}:
            records, total_available, has_more, preview_status = self._preview_parquet(
                asset_id,
                asset,
                limit=bounded_limit,
                offset=bounded_offset,
                filter_col=filter_col,
                filter_val=filter_val,
                filter_operator=filter_operator,
                sort_by=sort_by,
                columns=columns,
                scope=scope,
            )
            if filter_col and filter_val is not None:
                filter_scope = "bounded_parquet_scan"

        elif asset["asset_type"] == "rdf_snapshot":
            if bounded_offset > 100_000:
                raise ValueError("Oxigraph preview offset exceeds 100000")
            records, total_available, has_more, preview_status = self._preview_oxigraph(
                asset,
                limit=bounded_limit,
                offset=bounded_offset,
            )

        elif fmt == "turtle":
            path = self._asset_location_path(asset, fallback_key="file_path")
            if path.is_file() and path.stat().st_size <= 5 * 1024 * 1024:
                g = Graph()
                g.parse(path.as_posix(), format="turtle")
                triples = sorted((str(s), str(p), str(o)) for s, p, o in g)
                total_available = len(triples)
                for s, p, o in triples[bounded_offset : bounded_offset + bounded_limit]:
                    records.append({"subject": s, "predicate": p, "object": o})
                has_more = bounded_offset + len(records) < total_available
            else:
                preview_status = "unavailable_or_over_size_limit"
                total_available = None

        elif asset["asset_type"] == "data_source":
            records = [
                {
                    "source_id": asset["source_id"],
                    "contract": {k: v for k, v in meta.items() if k != "crawl_root"},
                }
            ]
            total_available = 1
            has_more = False

        if filter_col and filter_val is not None and asset["asset_type"] != "read_model":
            records = [
                row
                for row in records
                if self._matches_filter(
                    self._record_field(row, filter_col), filter_val, filter_operator
                )
            ]
            if asset["asset_type"] not in {
                "canonical_event_log",
                "raw_archive",
                "parquet_dataset",
                "reference_dataset",
            }:
                total_available = None
                has_more = None

        if asset["asset_type"] != "read_model" and sort_by and records and sort_by in records[0]:
            records.sort(key=lambda row: self._sort_key(row.get(sort_by)))

        selected_columns: list[str] = []
        if columns:
            allowed_columns = set().union(*(row.keys() for row in records)) if records else set()
            selected_columns = [
                column
                for column in dict.fromkeys(columns)
                if column in allowed_columns and column.isidentifier()
            ]
            records = [{column: row.get(column) for column in selected_columns} for row in records]

        # Enforce byte ceiling
        encoded = json.dumps(records).encode("utf-8")
        truncated_bytes = False
        while len(encoded) > MAX_PREVIEW_BYTES and records:
            records.pop()
            truncated_bytes = True
            encoded = json.dumps(records).encode("utf-8")
        if truncated_bytes:
            preview_status = "truncated_by_byte_limit"

        return {
            "api_version": "v1",
            "asset_id": asset_id,
            "data_format": fmt,
            "record_type": record_type if asset["asset_type"] == "read_model" else None,
            "limit": bounded_limit,
            "offset": bounded_offset,
            "returned": len(records),
            "total_available": total_available,
            "has_more": has_more,
            "preview_status": preview_status,
            "filter_scope": filter_scope,
            "filter_operator": filter_operator if filter_col and filter_val is not None else None,
            "sort_scope": sort_scope,
            "selected_columns": selected_columns,
            "truncated_by_byte_limit": truncated_bytes,
            "records": records,
        }

    @staticmethod
    def _asset_location_path(asset: dict[str, Any], *, fallback_key: str | None = None) -> Path:
        """Resolve only a location URI or a legacy collector path already in the index."""
        metadata = asset.get("metadata", {})
        location_uri = metadata.get("location_uri")
        if isinstance(location_uri, str):
            return CatalogService._resolve_location_uri(location_uri)
        legacy_path = metadata.get(fallback_key) if fallback_key else None
        if isinstance(legacy_path, str):
            return CatalogService._validate_safe_path(Path(legacy_path))
        raise CatalogPathError("asset has no registered preview location")

    def _preview_filtered_events(
        self,
        log: EventLog,
        *,
        limit: int,
        offset: int,
        filter_col: str,
        filter_val: str,
        filter_operator: str,
        scope: ProvenanceScope,
    ) -> tuple[list[dict[str, Any]], bool | None]:
        """Apply filters to indexed event pages without loading the full event log."""
        records: list[dict[str, Any]] = []
        matching = 0
        scanned = 0
        cursor = None
        page_size = 250
        while scanned < MAX_PREVIEW_SCAN_ROWS:
            _, events = log.recent_events(
                limit=page_size,
                before_sequence=cursor,
                include_total=False,
            )
            if not events:
                return records, False
            for event in events:
                scanned += 1
                row = {
                    "event_id": event.event_id,
                    "event_type": event.event_type,
                    "occurred_at": event.occurred_at,
                    "payload": self._redact_provenance(event.payload, scope),
                }
                value = self._record_field(row, filter_col)
                if not self._matches_filter(value, filter_val, filter_operator):
                    continue
                if matching >= offset:
                    records.append(row)
                    if len(records) > limit:
                        return records[:limit], True
                matching += 1
                if scanned >= MAX_PREVIEW_SCAN_ROWS:
                    return records, None
            cursor = events[-1].sequence
            if len(events) < page_size:
                return records, False
        return records, None

    def _preview_raw_archive(
        self,
        manifest_path: Path,
        *,
        limit: int,
        offset: int,
        filter_col: str | None,
        filter_val: str | None,
        filter_operator: str,
        scope: ProvenanceScope,
    ) -> tuple[list[dict[str, Any]], int | None, bool | None]:
        """Read only a bounded JSONL manifest suffix for source-scoped preview."""
        if not manifest_path.is_file():
            return [], None, False
        size = manifest_path.stat().st_size
        start = max(0, size - MAX_PREVIEW_SCAN_BYTES)
        with manifest_path.open("rb") as handle:
            handle.seek(start)
            data = handle.read(MAX_PREVIEW_SCAN_BYTES).decode("utf-8", errors="replace")
        lines = data.splitlines()
        if start:
            lines = lines[1:]
        rows: list[dict[str, Any]] = []
        for line in lines:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            row = {
                key: item[key]
                for key in (
                    "record_id",
                    "schema_version",
                    "retrieved_at",
                    "content_hash",
                    "blob",
                    "license",
                )
                if key in item
            }
            rows.append(self._redact_provenance(row, scope))
        rows.reverse()
        if filter_col and filter_val is not None:
            rows = [
                row
                for row in rows
                if self._matches_filter(
                    self._record_field(row, filter_col), filter_val, filter_operator
                )
            ]
        total = len(rows) if not start else None
        page = rows[offset : offset + limit]
        has_more = offset + len(page) < len(rows) if total is not None else None
        return page, total, has_more

    def _preview_parquet(
        self,
        asset_id: str,
        asset: dict[str, Any],
        *,
        limit: int,
        offset: int,
        filter_col: str | None,
        filter_val: str | None,
        filter_operator: str,
        sort_by: str | None,
        columns: list[str] | None,
        scope: ProvenanceScope,
    ) -> tuple[list[dict[str, Any]], int | None, bool | None, str]:
        """Read at most the bounded Parquet page from manifest-registered files."""
        try:
            import pyarrow.parquet as pq
        except ImportError:
            return [], None, None, "parquet_preview_unavailable"

        metadata = asset.get("metadata", {})
        preview_uri = metadata.get("preview_location")
        if isinstance(preview_uri, str):
            locations = [preview_uri]
        else:
            locations = [
                obj["location_key"]
                for obj in self.repo.get_storage_objects(asset_id, limit=MAX_PREVIEW_FILES + 1)
                if obj.get("registered_in_manifest")
                and obj.get("data_format") == "parquet"
                and obj.get("location_key", "").startswith("catalog://")
            ]
        if len(locations) > MAX_PREVIEW_FILES:
            locations = locations[:MAX_PREVIEW_FILES]
            file_list_truncated = True
        else:
            file_list_truncated = False

        readers = []
        exact_total = 0
        missing_registered_files = False
        try:
            for location in locations:
                path = self._resolve_location_uri(location)
                if not path.is_file():
                    missing_registered_files = True
                    continue
                reader = pq.ParquetFile(path)
                readers.append(reader)
                exact_total += reader.metadata.num_rows
        except (CatalogPathError, OSError, ValueError, RuntimeError):
            return [], None, None, "parquet_preview_unavailable"

        if filter_col is None and sort_by is None:
            records: list[dict[str, Any]] = []
            row_start = 0
            page_end = offset + limit + 1
            deadline = time.perf_counter() + 2.0
            try:
                for reader in readers:
                    for row_group_index in range(reader.metadata.num_row_groups):
                        row_group_rows = reader.metadata.row_group(row_group_index).num_rows
                        row_end = row_start + row_group_rows
                        if row_end <= offset:
                            row_start = row_end
                            continue
                        if row_start >= page_end:
                            break
                        skip_in_group = max(0, offset - row_start)
                        for batch in reader.iter_batches(
                            batch_size=256, row_groups=[row_group_index]
                        ):
                            batch_rows = batch.to_pylist()
                            skipped = min(skip_in_group, len(batch_rows))
                            skip_in_group -= skipped
                            for row in batch_rows[skipped:]:
                                if "payload_json" in row and isinstance(row["payload_json"], str):
                                    try:
                                        payload = json.loads(row.pop("payload_json"))
                                        row["payload"] = self._redact_provenance(payload, scope)
                                    except json.JSONDecodeError:
                                        row["payload"] = row.pop("payload_json")
                                if columns:
                                    selected = [column for column in columns if column in row]
                                    row = {column: row.get(column) for column in selected}
                                records.append(row)
                                if len(records) > limit:
                                    exact_count = (
                                        None
                                        if file_list_truncated or missing_registered_files
                                        else exact_total
                                    )
                                    return (
                                        records[:limit],
                                        exact_count,
                                        True,
                                        "file_list_truncated"
                                        if file_list_truncated
                                        else "missing_registered_files"
                                        if missing_registered_files
                                        else "available",
                                    )
                            if time.perf_counter() >= deadline:
                                has_more = True if len(records) >= limit else None
                                return (
                                    records[:limit],
                                    None,
                                    has_more,
                                    "scan_time_limit",
                                )
                        row_start = row_end
                    if row_start >= page_end:
                        break
            except (OSError, ValueError):
                return records[:limit], None, None, "parquet_preview_unavailable"
            exact_count = None if file_list_truncated or missing_registered_files else exact_total
            has_more = offset + len(records) < exact_count if exact_count is not None else None
            return (
                records[:limit],
                exact_count,
                has_more,
                "file_list_truncated"
                if file_list_truncated
                else "missing_registered_files"
                if missing_registered_files
                else "available",
            )

        records: list[dict[str, Any]] = []
        matches_seen = 0
        scan_limited = file_list_truncated
        deadline = time.perf_counter() + 2.0
        for reader in readers:
            if time.perf_counter() >= deadline:
                scan_limited = True
                break
            try:
                batches = reader.iter_batches(batch_size=256)
                for batch in batches:
                    for row in batch.to_pylist():
                        if (
                            filter_col
                            and filter_val is not None
                            and not self._matches_filter(
                                self._record_field(row, filter_col), filter_val, filter_operator
                            )
                        ):
                            continue
                        if matches_seen < offset:
                            matches_seen += 1
                            continue
                        if "payload_json" in row and isinstance(row["payload_json"], str):
                            try:
                                payload = json.loads(row.pop("payload_json"))
                                row["payload"] = self._redact_provenance(payload, scope)
                            except json.JSONDecodeError:
                                row["payload"] = row.pop("payload_json")
                        records.append(row)
                        matches_seen += 1
                        if len(records) > limit:
                            return (
                                records[:limit],
                                None
                                if filter_col or file_list_truncated or missing_registered_files
                                else exact_total,
                                True,
                                "file_list_truncated" if file_list_truncated else "available",
                            )
                    if time.perf_counter() >= deadline:
                        scan_limited = True
                        break
            except (OSError, ValueError):
                return records[:limit], None, None, "parquet_preview_unavailable"
            if scan_limited:
                break

        if sort_by and records and sort_by in records[0]:
            records.sort(key=lambda row: str(row.get(sort_by, "")))
        total = (
            None if filter_col or file_list_truncated or missing_registered_files else exact_total
        )
        has_more = (
            True
            if scan_limited and len(records) >= limit
            else offset + len(records) < total
            if total is not None
            else None
        )
        return (
            records[:limit],
            total,
            has_more,
            "missing_registered_files"
            if missing_registered_files
            else "scan_time_limit"
            if scan_limited and not file_list_truncated
            else "available",
        )

    def _preview_oxigraph(
        self,
        asset: dict[str, Any],
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[dict[str, Any]], int | None, bool | None, str]:
        """Run a fixed, bounded triple query against the configured read-only store."""
        root = asset.get("metadata", {}).get("snapshot_root")
        if not isinstance(root, str):
            return [], None, None, "snapshot_root_unavailable"
        try:
            from pyoxigraph import Store

            from foundry.oxigraph_snapshot import current_snapshot

            store_path = current_snapshot(Path(root)) / "store"
            store = Store.read_only(str(store_path))
            query = (
                "SELECT ?subject ?predicate ?object "
                "WHERE { ?subject ?predicate ?object } "
                f"LIMIT {limit} OFFSET {offset}"
            )
            rows = store.query(query)
            records = [
                {
                    "subject": str(row["subject"]),
                    "predicate": str(row["predicate"]),
                    "object": str(row["object"]),
                }
                for row in rows
            ]
            total = asset.get("physical_row_count")
            has_more = offset + len(records) < total if isinstance(total, int) else None
            return records, total if isinstance(total, int) else None, has_more, "available"
        except (ImportError, OSError, ValueError, RuntimeError):
            return [], None, None, "oxigraph_preview_unavailable"

    @staticmethod
    def _record_field(record: dict[str, Any], field_name: str) -> Any:
        """Read a safe dotted field path from an already materialized preview row."""
        value: Any = record
        for part in field_name.split(".")[:8]:
            if not isinstance(value, dict):
                return None
            value = value.get(part)
        return value

    @staticmethod
    def _matches_filter(value: Any, query: str, operator: str) -> bool:
        """Compare a value with a bounded typed filter operation."""
        if operator == "contains":
            candidate = json.dumps(value, ensure_ascii=False, default=str)
            return query.casefold() in candidate.casefold()
        if value is None:
            return operator == "eq" and query.casefold() in {"null", "none"}
        expected: Any = query
        if isinstance(value, bool):
            if query.casefold() not in {"true", "false"}:
                return False
            expected = query.casefold() == "true"
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                expected = float(query)
            except ValueError:
                return False
        actual = value
        try:
            if operator == "eq":
                return actual == expected
            if operator == "neq":
                return actual != expected
            if operator == "gt":
                return actual > expected
            if operator == "gte":
                return actual >= expected
            if operator == "lt":
                return actual < expected
            if operator == "lte":
                return actual <= expected
        except TypeError:
            return False
        return False

    @staticmethod
    def _sort_key(value: Any) -> tuple[int, Any]:
        """Sort homogeneous values naturally and mixed values deterministically."""
        if value is None:
            return (3, "")
        if isinstance(value, bool):
            return (0, int(value))
        if isinstance(value, (int, float)):
            return (0, float(value))
        return (1, str(value).casefold())

    def profile_dataset(
        self,
        asset_id: str,
        *,
        sample_limit: int = 500,
        force: bool = False,
        scope: ProvenanceScope | None = None,
    ) -> dict[str, Any]:
        """Compute and cache statistical profile (exact vs sampled vs estimated)."""
        self.ensure_populated()
        asset = self._get_authorized_asset(asset_id, scope, include_internal=True)
        dataset_version = self._asset_version(asset_id, asset)
        if not force:
            cached = self.repo.get_profile(asset_id)
            if (
                cached is not None
                and cached.get("dataset_version") == dataset_version
                and cached.get("sampling_method") not in {None, "not_recorded"}
            ):
                return cached

        bounded_limit = min(max(sample_limit, 1), MAX_PREVIEW_ROWS)
        preview = self.preview_dataset(
            asset_id,
            limit=bounded_limit,
            offset=0,
            scope=scope,
        )
        rows = preview["records"]
        total_rec = asset.get("logical_record_count")

        if not rows:
            profile = DatasetProfile(
                asset_id=asset_id,
                profiled_at=_utc_now(),
                stat_mode=(
                    "unavailable"
                    if asset["availability_status"] == "unavailable"
                    or preview["preview_status"] not in {"available"}
                    or preview.get("has_more") is not False
                    or total_rec != 0
                    else "exact"
                ),
                sample_size=0,
                record_count=total_rec,
                dataset_version=dataset_version,
                fields=(),
            )
            self.repo.save_profile(profile)
            return profile.to_dict()

        complete_preview = (
            preview["preview_status"] == "available"
            and preview.get("has_more") is False
            and total_rec is not None
            and len(rows) == total_rec == preview.get("total_available")
        )
        sampling_method = "full_dataset" if complete_preview else "prefix_nonrepresentative"
        offsets = [0]
        # Spread a bounded profile over ordered data where random access is available.
        # These windows are descriptive, not a probability sample.
        if isinstance(total_rec, int) and total_rec > bounded_limit and bounded_limit >= 3:
            width = bounded_limit // 3
            windows = [0, max(0, total_rec // 2 - width // 2), total_rec - width]
            sampled = []
            complete = True
            for offset in windows:
                page = self.preview_dataset(asset_id, limit=width, offset=offset, scope=scope)
                if page["preview_status"] != "available" or not page["records"]:
                    complete = False
                    break
                sampled.extend(page["records"])
            if complete:
                rows = sampled
                offsets = windows
                sampling_method = "head_middle_tail_windows_nonrepresentative"
        stat_mode = "exact" if sampling_method == "full_dataset" else "sampled"
        all_keys: list[str] = []
        seen_k: set[str] = set()
        for r in rows:
            for k in r:
                if k not in seen_k:
                    seen_k.add(k)
                    all_keys.append(k)

        field_stats = []
        timestamps: list[str] = []
        for col in all_keys:
            vals = [r.get(col) for r in rows]
            null_count = sum(1 for v in vals if v is None or v == "")
            non_null = [v for v in vals if v is not None and v != ""]
            str_vals = [
                json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else str(v)
                for v in non_null
            ]
            distinct = len(set(str_vals))
            top_values = [
                {"value": val, "count": cnt} for val, cnt in Counter(str_vals).most_common(5)
            ]

            num_vals = [
                float(v)
                for v in non_null
                if isinstance(v, (int, float))
                and not isinstance(v, bool)
                and math.isfinite(float(v))
            ]
            num_summary = None
            if num_vals:
                ordered = sorted(num_vals)
                low = ordered[0]
                high = ordered[-1]
                bins = [0] * 10
                for value in ordered:
                    bucket = 0 if high == low else min(9, int((value - low) / (high - low) * 10))
                    bins[bucket] += 1

                def quantile(probability: float, values: list[float] = ordered) -> float:
                    position = (len(values) - 1) * probability
                    lower = int(position)
                    upper = min(lower + 1, len(values) - 1)
                    fraction = position - lower
                    return values[lower] * (1 - fraction) + values[upper] * fraction

                num_summary = {
                    "min": low,
                    "max": high,
                    "mean": round(statistics.mean(num_vals), 4),
                    "stddev": round(statistics.stdev(num_vals), 4) if len(num_vals) > 1 else 0.0,
                    "quantiles": {
                        "p25": quantile(0.25),
                        "p50": quantile(0.5),
                        "p75": quantile(0.75),
                        "p90": quantile(0.9),
                    },
                    "histogram": {
                        "minimum": low,
                        "maximum": high,
                        "bins": bins,
                    },
                }

            if "at" in col.lower() or "time" in col.lower():
                timestamps.extend(str(v) for v in non_null if isinstance(v, str))

            field_stats.append(
                {
                    "name": col,
                    "null_count": null_count,
                    "null_ratio": round(null_count / len(rows), 4),
                    "distinct_count": distinct,
                    "top_values": top_values,
                    "numeric": num_summary,
                }
            )

        profile = DatasetProfile(
            asset_id=asset_id,
            profiled_at=_utc_now(),
            stat_mode=stat_mode,
            sample_size=len(rows),
            record_count=total_rec,
            dataset_version=dataset_version,
            fields=tuple(field_stats),
            sampling_method=sampling_method,
            sampling_offsets=tuple(offsets),
            duplicate_count=self._duplicate_count(rows, asset.get("schema_fields") or []),
            earliest_timestamp=min(timestamps) if timestamps else None,
            latest_timestamp=max(timestamps) if timestamps else None,
        )
        self.repo.save_profile(profile)
        return profile.to_dict()

    @staticmethod
    def _duplicate_count(
        rows: list[dict[str, Any]], schema_fields: list[dict[str, Any]]
    ) -> int | None:
        """Count sample duplicates only when the contract explicitly marks a key."""
        key_fields = [
            str(field["name"])
            for field in schema_fields
            if field.get("unique") is True and isinstance(field.get("name"), str)
        ]
        if not key_fields:
            return None
        keys = [
            tuple(json.dumps(row.get(key), sort_keys=True, default=str) for key in key_fields)
            for row in rows
        ]
        return len(keys) - len(set(keys))

    def list_sources(self, *, scope: ProvenanceScope | None = None) -> dict[str, Any]:
        """Feature 05: List source contracts and link to assets/history without secrets."""
        self.ensure_populated()
        items = self.search_assets(asset_type="data_source", limit=200, scope=scope)["items"]
        return {"total": len(items), "sources": items}

    def source_run_history(
        self, source_id: str, *, scope: ProvenanceScope | None = None
    ) -> dict[str, Any]:
        """Return Crawl Control run records for one granted source."""
        normalized_source = normalize_source_id(source_id)
        effective_scope = scope or ProvenanceScope()
        if not self._scope_allows_source(effective_scope, normalized_source):
            raise KeyError(source_id)
        from foundry.console.crawl_control import get_crawl_manager

        runs = get_crawl_manager().list_runs(limit=100)
        visible = [
            {
                key: self.repo._public_metadata(run.get(key))
                for key in (
                    "run_id",
                    "source_id",
                    "status",
                    "started_at",
                    "finished_at",
                    "created_at",
                    "summary",
                )
                if key in run
            }
            for run in runs
            if isinstance(run.get("source_id"), str)
            and (
                run["source_id"] == source_id
                or run["source_id"] == normalized_source
                or f"urn:source:{run['source_id']}" == normalized_source
            )
        ]
        return {"api_version": "v1", "source_id": normalized_source, "runs": visible}

    def storage_breakdown(self, *, scope: ProvenanceScope | None = None) -> dict[str, Any]:
        """Feature 06: Deduplicated physical storage footprint & Parquet Lake health."""
        self.ensure_populated()
        scope = scope or ProvenanceScope()
        ownership = self.repo.asset_visibility_map()
        objs = [
            obj
            for obj in self.repo.get_storage_objects()
            if self._is_asset_visible(ownership.get(obj["asset_id"]), scope)
        ]

        # Deduplicate shared physical objects by location_key
        unique_objs: dict[str, dict[str, Any]] = {}
        for o in objs:
            prior = unique_objs.get(o["location_key"])
            if prior is None:
                unique_objs[o["location_key"]] = dict(o)
                continue
            prior["registered_in_manifest"] = bool(
                prior["registered_in_manifest"] or o["registered_in_manifest"]
            )
            if prior.get("size_bytes") is None and o.get("size_bytes") is not None:
                prior["size_bytes"] = o["size_bytes"]
            if prior.get("exists_on_disk") is None and o.get("exists_on_disk") is not None:
                prior["exists_on_disk"] = o["exists_on_disk"]

        by_backend: dict[str, dict[str, Any]] = {}
        by_layer: dict[str, dict[str, Any]] = {}
        by_format: dict[str, dict[str, Any]] = {}
        missing_files: list[dict[str, Any]] = []
        unregistered_files: list[dict[str, Any]] = []
        compaction_candidates: list[dict[str, Any]] = []
        total_registered_bytes = 0
        unknown_size_objects = 0
        unknown_registered_objects = 0
        missing_count = 0
        unregistered_count = 0
        by_source: dict[str, dict[str, Any]] = {}
        by_partition: dict[str, dict[str, Any]] = {}
        by_dataset: dict[str, dict[str, Any]] = {}
        by_snapshot: dict[str, dict[str, Any]] = {}

        def add_storage(
            groups: dict[str, dict[str, Any]],
            key: str,
            size: int | None,
            row_count: int | None,
            min_timestamp: str | None,
            max_timestamp: str | None,
        ) -> None:
            bucket = groups.setdefault(
                key,
                {
                    "count": 0,
                    "known_bytes": 0,
                    "unknown_size_objects": 0,
                    "known_row_count": 0,
                    "unknown_row_objects": 0,
                    "min_timestamp": None,
                    "max_timestamp": None,
                },
            )
            bucket["count"] += 1
            if size is None:
                bucket["unknown_size_objects"] += 1
            else:
                bucket["known_bytes"] += size
            if row_count is None:
                bucket["unknown_row_objects"] += 1
            else:
                bucket["known_row_count"] += row_count
            if min_timestamp and (
                bucket["min_timestamp"] is None or min_timestamp < bucket["min_timestamp"]
            ):
                bucket["min_timestamp"] = min_timestamp
            if max_timestamp and (
                bucket["max_timestamp"] is None or max_timestamp > bucket["max_timestamp"]
            ):
                bucket["max_timestamp"] = max_timestamp

        for o in unique_objs.values():
            sz = o.get("size_bytes")
            if sz is None:
                unknown_size_objects += 1
            if o["registered_in_manifest"]:
                manifest_size = o.get("metadata", {}).get("manifest_size_bytes")
                registered_size = (
                    manifest_size if o.get("storage_backend") == "parquet_lake" else sz
                )
                if isinstance(registered_size, bool) or not isinstance(registered_size, int):
                    unknown_registered_objects += 1
                else:
                    total_registered_bytes += registered_size
            if o.get("exists_on_disk") is False:
                missing_count += 1
                if len(missing_files) < 100:
                    missing_files.append(o)
            if not o["registered_in_manifest"]:
                unregistered_count += 1
                if len(unregistered_files) < 100:
                    unregistered_files.append(o)
            if (
                o["data_format"] == "parquet"
                and sz is not None
                and 0 < sz < 1024 * 1024
                and len(compaction_candidates) < 100
            ):
                compaction_candidates.append(o)

            for bucket_map, key in (
                (by_backend, o["storage_backend"]),
                (by_layer, o["data_layer"]),
                (by_format, o["data_format"]),
            ):
                add_storage(
                    bucket_map,
                    key,
                    sz,
                    o.get("row_count"),
                    o.get("min_timestamp"),
                    o.get("max_timestamp"),
                )
            source_id = ownership.get(o["asset_id"], {}).get("source_id") or "unattributed"
            add_storage(
                by_source,
                source_id,
                sz,
                o.get("row_count"),
                o.get("min_timestamp"),
                o.get("max_timestamp"),
            )
            partition = o.get("partition") or "unpartitioned"
            add_storage(
                by_partition,
                partition,
                sz,
                o.get("row_count"),
                o.get("min_timestamp"),
                o.get("max_timestamp"),
            )
            add_storage(
                by_dataset,
                o["asset_id"],
                sz,
                o.get("row_count"),
                o.get("min_timestamp"),
                o.get("max_timestamp"),
            )
            snapshot_id = o.get("metadata", {}).get("snapshot_id")
            if snapshot_id:
                add_storage(
                    by_snapshot,
                    str(snapshot_id),
                    sz,
                    o.get("row_count"),
                    o.get("min_timestamp"),
                    o.get("max_timestamp"),
                )

        for groups in (
            by_backend,
            by_layer,
            by_format,
            by_source,
            by_partition,
            by_dataset,
            by_snapshot,
        ):
            for bucket in groups.values():
                known_bytes = bucket.pop("known_bytes")
                bucket["bytes"] = None if bucket["unknown_size_objects"] else known_bytes
                known_rows = bucket.pop("known_row_count")
                bucket["row_count"] = None if bucket["unknown_row_objects"] else known_rows

        lake_root = default_lake_root()
        disk_target = lake_root if lake_root.exists() else data_root()
        while not disk_target.exists() and disk_target != disk_target.parent:
            disk_target = disk_target.parent
        usage = shutil.disk_usage(disk_target) if disk_target.exists() else None

        visible_source_ids = self._visible_source_ids(scope)
        growth = self.repo.get_storage_history(
            visible_source_ids=visible_source_ids,
            include_internal=scope.all_sources,
            limit=90,
        )
        return {
            "api_version": "v1",
            "total_unique_objects": len(unique_objs),
            "total_registered_bytes": (
                None if unknown_registered_objects else total_registered_bytes
            ),
            "unknown_size_objects": unknown_size_objects,
            "unknown_registered_objects": unknown_registered_objects,
            "disk": {
                "total_bytes": usage.total if usage else None,
                "used_bytes": usage.used if usage else None,
                "free_bytes": usage.free if usage else None,
            },
            "by_backend": by_backend,
            "by_layer": by_layer,
            "by_format": by_format,
            "by_source": by_source,
            "by_partition": by_partition,
            "by_dataset": by_dataset,
            "by_snapshot": by_snapshot,
            "growth": {
                "status": "available" if growth else "not_available",
                "history": growth,
            },
            "anomalies": {
                "missing_files": missing_files,
                "missing_count": missing_count,
                "unregistered_files": unregistered_files,
                "unregistered_count": unregistered_count,
                "compaction_candidates": compaction_candidates,
                "compaction_candidate_count": sum(
                    1
                    for o in unique_objs.values()
                    if o["data_format"] == "parquet"
                    and o.get("size_bytes") is not None
                    and 0 < o["size_bytes"] < 1024 * 1024
                ),
                "examples_limit": 100,
            },
        }

    def ontology_coverage(
        self,
        *,
        asset_id: str | None = None,
        scope: ProvenanceScope | None = None,
    ) -> dict[str, Any]:
        """Feature 07: Report declared mappings and evidence-backed semantic usage."""
        self.ensure_populated()
        from foundry.console.api.ontology import get_model

        model_data = get_model()
        all_classes = set(model_data.get("classes", {}).keys())
        all_props = {p["iri"] for p in model_data.get("properties", [])}

        scope = scope or ProvenanceScope()
        visible_source_ids = self._visible_source_ids(scope)
        if asset_id:
            try:
                asset = self._get_authorized_asset(asset_id, scope)
            except KeyError:
                asset = None
            asset_pages = [([asset] if asset else [])]
            coverage_asset_count = len(asset_pages[0])
        else:
            coverage_asset_count, _ = self.repo.search_assets(
                limit=1,
                visible_source_ids=visible_source_ids,
                include_public=True,
            )

            def visible_asset_pages():
                for page_offset in range(0, coverage_asset_count, 200):
                    _page_total, page_items = self.repo.search_assets(
                        visible_source_ids=visible_source_ids,
                        include_public=True,
                        limit=200,
                        offset=page_offset,
                    )
                    yield page_items

            asset_pages = visible_asset_pages()

        mapped_classes: set[str] = set()
        mapped_props: set[str] = set()
        observed_classes: set[str] = set()
        observed_properties: set[str] = set()
        unknown_semantic_types: set[str] = set()
        unknown_semantic_properties: set[str] = set()
        rdf_scan = {"status": "complete", "files_scanned": 0, "bytes_scanned": 0}
        rdf_assets = 0
        field_mappings: list[dict[str, Any]] = []
        unmapped_fields: list[dict[str, Any]] = []
        field_mapping_count = 0
        stored_field_mapping_count = 0
        unmapped_field_count = 0
        for page in asset_pages:
            for asset in page:
                if not asset:
                    continue
                mapped_classes.update(
                    iri for iri in asset.get("ontology_classes", []) if iri in all_classes
                )
                mapped_props.update(
                    iri for iri in asset.get("ontology_properties", []) if iri in all_props
                )
                fields = asset.get("schema_fields") or []
                declared_fields = []
                for field in fields:
                    semantic_iri = field.get("mapped_iri") or field.get("ontology_property_iri")
                    if semantic_iri:
                        field_mapping_count += 1
                        if stored_field_mapping_count < 500:
                            declared_fields.append(
                                {
                                    "field": field.get("name"),
                                    "ontology_iri": semantic_iri,
                                    "mapping_version": asset.get("metadata", {}).get(
                                        "mapping_version"
                                    ),
                                    "ontology_term_status": (
                                        "eligible" if semantic_iri in all_props else "unknown"
                                    ),
                                }
                            )
                            stored_field_mapping_count += 1
                    else:
                        unmapped_field_count += 1
                        if len(unmapped_fields) < 500:
                            unmapped_fields.append(
                                {"asset_id": asset["asset_id"], "field": field.get("name")}
                            )
                if declared_fields:
                    field_mappings.append(
                        {
                            "asset_id": asset["asset_id"],
                            "source_id": asset.get("source_id"),
                            "mappings": declared_fields,
                        }
                    )

                if asset.get("asset_type") != "rdf_dataset":
                    continue
                rdf_assets += 1
                if rdf_scan["files_scanned"] >= 10:
                    rdf_scan["status"] = "bounded_partial"
                    continue
                internal = self.repo.get_asset(asset["asset_id"], include_internal=True) or {}
                location_uri = internal.get("metadata", {}).get("location_uri")
                if not isinstance(location_uri, str):
                    continue
                try:
                    path = self._resolve_location_uri(location_uri)
                    if not path.is_file():
                        continue
                    size = path.stat().st_size
                except (CatalogPathError, OSError, ValueError):
                    rdf_scan["status"] = "partial_with_errors"
                    continue
                if size > 5 * 1024 * 1024 or rdf_scan["bytes_scanned"] + size > 20 * 1024 * 1024:
                    rdf_scan["status"] = "bounded_partial"
                    continue
                try:
                    graph = Graph().parse(path.as_posix(), format="turtle")
                except Exception:
                    rdf_scan["status"] = "partial_with_errors"
                    continue
                rdf_scan["files_scanned"] += 1
                rdf_scan["bytes_scanned"] += size
                observed_classes.update(
                    str(obj) for obj in graph.objects(predicate=RDF.type) if str(obj) in all_classes
                )
                unknown_semantic_types.update(
                    str(obj)
                    for obj in graph.objects(predicate=RDF.type)
                    if str(obj) not in all_classes
                )
                observed_properties.update(
                    str(predicate)
                    for predicate in graph.predicates()
                    if str(predicate) in all_props
                )
                unknown_semantic_properties.update(
                    str(predicate)
                    for predicate in graph.predicates()
                    if str(predicate) not in all_props
                )

        canonical_counts: dict[str, dict[str, int]] | None = None
        canonical_counts_status = (
            "not_evaluated_for_asset"
            if scope.all_sources and asset_id
            else "not_authorized_or_unavailable"
        )
        if scope.all_sources and (asset_id is None or asset_id == "dataset:read_model:canonical"):
            try:
                from foundry.console.api.projection import _read_model

                canonical_counts = _read_model().catalog_semantic_counts()
                canonical_counts_status = "available"
                observed_classes.update(
                    iri for iri in canonical_counts["entity_types"] if iri in all_classes
                )
                observed_properties.update(
                    iri for iri in canonical_counts["assertion_predicates"] if iri in all_props
                )
                unknown_semantic_types.update(
                    iri for iri in canonical_counts["entity_types"] if iri not in all_classes
                )
                unknown_semantic_properties.update(
                    iri for iri in canonical_counts["assertion_predicates"] if iri not in all_props
                )
            except Exception:
                canonical_counts_status = "unknown"

        return {
            "api_version": "v1",
            "eligible_classes": len(all_classes),
            "eligible_properties": len(all_props),
            "declared_mapped_classes": sorted(mapped_classes),
            "declared_mapped_properties": sorted(mapped_props),
            "observed_classes": sorted(observed_classes),
            "observed_properties": sorted(observed_properties),
            "unknown_semantic_types": sorted(unknown_semantic_types)[:500],
            "unknown_semantic_properties": sorted(unknown_semantic_properties)[:500],
            "unknown_semantic_terms_truncated": (
                len(unknown_semantic_types) > 500 or len(unknown_semantic_properties) > 500
            ),
            "observed_class_counts": (
                canonical_counts["entity_types"] if canonical_counts is not None else None
            ),
            "observed_property_counts": (
                canonical_counts["assertion_predicates"] if canonical_counts is not None else None
            ),
            "canonical_counts_status": canonical_counts_status,
            "rdf_scan": rdf_scan,
            "rdf_dataset_count": rdf_assets,
            "field_mappings": field_mappings,
            "field_mapping_count": field_mapping_count,
            "field_mappings_truncated": field_mapping_count > 500,
            "unmapped_fields": unmapped_fields,
            "unmapped_field_count": unmapped_field_count,
            "unmapped_fields_truncated": unmapped_field_count > 500,
            "coverage_asset_count": coverage_asset_count,
            "required_property_coverage": {
                "status": "unknown",
                "reason": "No explicit required-property mapping policy is registered.",
            },
            "unused_class_count": max(len(all_classes - mapped_classes), 0),
            "unused_property_count": max(len(all_props - mapped_props), 0),
        }

    def compare_snapshots(
        self, left_id: str, right_id: str, *, scope: ProvenanceScope | None = None
    ) -> dict[str, Any]:
        """Feature 08: Compare two historical/current dataset snapshots safely."""
        self.ensure_populated()
        left = self.repo.get_snapshot(left_id)
        right = self.repo.get_snapshot(right_id)
        if left is None or right is None:
            raise KeyError(left_id if left is None else right_id)
        if left["asset_id"] != right["asset_id"]:
            raise ValueError("snapshots must belong to the same dataset")
        self._get_authorized_asset(left["asset_id"], scope)
        self._get_authorized_asset(right["asset_id"], scope)

        l_cnt = left.get("record_count")
        r_cnt = right.get("record_count")
        l_sz = left.get("size_bytes")
        r_sz = right.get("size_bytes")

        return {
            "left": left,
            "right": right,
            "comparison_granularity": "aggregate_metadata",
            "deltas": {
                "record_count_delta": (
                    (r_cnt - l_cnt) if (l_cnt is not None and r_cnt is not None) else None
                ),
                "size_bytes_delta": (
                    (r_sz - l_sz) if (l_sz is not None and r_sz is not None) else None
                ),
                "schema_changed": (
                    left["schema_version"] != right["schema_version"]
                    if left.get("schema_version") is not None
                    and right.get("schema_version") is not None
                    else None
                ),
                "ontology_changed": (
                    left["ontology_version"] != right["ontology_version"]
                    if left.get("ontology_version") is not None
                    and right.get("ontology_version") is not None
                    else None
                ),
                "checksum_changed": (
                    left["checksum"] != right["checksum"]
                    if left.get("checksum") is not None and right.get("checksum") is not None
                    else None
                ),
            },
        }

    def evaluate_quality(
        self, asset_id: str, *, scope: ProvenanceScope | None = None
    ) -> dict[str, Any]:
        """Feature 09: Physical, Structural, and Semantic quality checks per asset."""
        self.ensure_populated()
        asset = self._get_authorized_asset(asset_id, scope, include_internal=True)

        checks: list[dict[str, Any]] = []
        objects = self.repo.get_storage_objects(asset_id)
        metadata = asset.get("metadata", {})
        physical_start = time.perf_counter()
        missing_ids = [row["object_id"] for row in objects if row.get("exists_on_disk") is False]
        unknown_existence = any(row.get("exists_on_disk") is None for row in objects)
        physical_status = "unknown"
        physical_affected: int | None = None
        physical_denominator: int | None = len(objects)
        physical_samples: list[str] = []
        if asset.get("storage_backend") == "sqlite_readmodel":
            physical_status = "not_applicable"
            physical_denominator = 0
            physical_affected = 0
        elif not objects and asset.get("availability_status") == "empty":
            physical_status = "passed"
            physical_affected = 0
            physical_denominator = 0
        elif missing_ids:
            physical_status = "failed"
            physical_affected = len(missing_ids)
            physical_samples = missing_ids[:5]
        elif objects and not unknown_existence:
            physical_status = "passed"
            physical_affected = 0
        checks.append(
            {
                "check_id": "PHY-001",
                "category": "physical",
                "name": "Registered physical object presence",
                "rule_version": "1.0.0",
                "dataset_version": self._asset_version(asset_id, asset),
                "severity": "critical",
                "status": physical_status,
                "affected_count": physical_affected,
                "denominator": physical_denominator,
                "evaluation_scope": "all indexed physical objects",
                "execution_ms": round((time.perf_counter() - physical_start) * 1000, 2),
                "sample_violations": physical_samples,
            }
        )

        is_lake = asset.get("storage_backend") == "parquet_lake"
        unregistered_count = metadata.get("unregistered_files")
        lake_issues = (
            int(metadata.get("missing_files") or 0)
            + int(metadata.get("size_mismatches") or 0)
            + int(metadata.get("invalid_manifest_entries") or 0)
            + (int(unregistered_count) if isinstance(unregistered_count, int) else 0)
        )
        if is_lake:
            manifest_status = (
                "failed"
                if metadata.get("manifest_corrupt") or lake_issues
                else "unknown"
                if not metadata.get("manifest_exists")
                or not metadata.get("unregistered_scan_complete")
                else "passed"
            )
            manifest_affected: int | None = (
                lake_issues + int(bool(metadata.get("manifest_corrupt")))
                if manifest_status != "unknown"
                else None
            )
            manifest_denominator: int | None = metadata.get("registered_files")
        else:
            manifest_status = "not_applicable"
            manifest_affected = 0
            manifest_denominator = 0
        checks.append(
            {
                "check_id": "PHY-002",
                "category": "physical",
                "name": "Manifest registration and size consistency",
                "rule_version": "1.0.0",
                "dataset_version": self._asset_version(asset_id, asset),
                "severity": "critical",
                "status": manifest_status,
                "affected_count": manifest_affected,
                "denominator": manifest_denominator,
                "evaluation_scope": "authoritative manifest metadata",
                "execution_ms": 0,
                "sample_violations": [
                    str(value)
                    for value in (
                        metadata.get("missing_files"),
                        metadata.get("size_mismatches"),
                        metadata.get("invalid_manifest_entries"),
                        unregistered_count,
                    )
                    if value
                ][:5],
            }
        )
        checksum_rows = [row for row in objects if row.get("checksum")]
        checksum_failures: list[str] = []
        checksum_checked = 0
        checksum_bytes = 0
        for row in checksum_rows:
            expected = str(row["checksum"])
            if row.get("metadata", {}).get("checksum_scope") != "file_sha256":
                continue
            try:
                path = self._resolve_location_uri(row["location_key"])
                size = path.stat().st_size
                if not path.is_file() or checksum_bytes + size > 128 * 1024 * 1024:
                    continue
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                checksum_bytes += size
                checksum_checked += 1
                if digest.hexdigest() != expected:
                    checksum_failures.append(row["object_id"])
            except (CatalogPathError, OSError, ValueError):
                continue
        checksum_status = (
            "failed"
            if checksum_failures
            else "passed"
            if checksum_rows and checksum_checked == len(checksum_rows)
            else "not_evaluated"
        )
        checks.append(
            {
                "check_id": "PHY-003",
                "category": "physical",
                "name": "Content checksum verification",
                "rule_version": "1.0.0",
                "dataset_version": self._asset_version(asset_id, asset),
                "severity": "warning",
                "status": checksum_status,
                "affected_count": len(checksum_failures) if checksum_checked else None,
                "denominator": len(checksum_rows),
                "evaluation_scope": f"{checksum_checked} file SHA-256 checks; 128 MiB total limit",
                "execution_ms": 0,
                "sample_violations": checksum_failures[:5],
            }
        )

        reference_status = "not_applicable"
        reference_errors: list[str] = []
        current_snapshot = metadata.get("current_snapshot_id")
        if asset.get("asset_type") == "reference_dataset":
            reference_status = "not_evaluated"
            current_objects = [row for row in objects if row.get("partition") == current_snapshot]
            sizes = [row.get("size_bytes") for row in current_objects]
            if (
                asset.get("schema_version") == "2"
                and asset.get("source_id")
                and current_snapshot
                and sizes
                and all(isinstance(size, int) and size >= 0 for size in sizes)
                and sum(sizes) <= 128 * 1024 * 1024
            ):
                from foundry.reference import ReferenceError, iter_reference_snapshot_records

                try:
                    for _ in iter_reference_snapshot_records(
                        reference_path(), asset["source_id"], current_snapshot
                    ):
                        pass
                    reference_status = "passed"
                except ReferenceError as exc:
                    if "hash does not match" in str(exc):
                        reference_status = "failed"
                        reference_errors = ["snapshot content hash mismatch"]
                    else:
                        reference_status = "unknown"
                except (OSError, ValueError, TypeError):
                    reference_status = "unknown"
        checks.append(
            {
                "check_id": "PHY-004",
                "category": "physical",
                "name": "Reference snapshot logical content hash",
                "rule_version": "1.0.0",
                "dataset_version": self._asset_version(asset_id, asset),
                "severity": "critical",
                "status": reference_status,
                "affected_count": len(reference_errors)
                if reference_status in {"failed", "passed"}
                else None,
                "denominator": 1 if reference_status in {"failed", "passed"} else None,
                "evaluation_scope": "current reference v2 snapshot, up to 128 MiB",
                "execution_ms": 0,
                "sample_violations": reference_errors,
            }
        )

        # Structural validation uses a fixed 100-record sample.
        schema_fields = asset.get("schema_fields") or []
        contract_check = {
            "check_id": "STR-001",
            "category": "structural",
            "name": "Schema contract declaration",
            "rule_version": "1.0.0",
            "dataset_version": self._asset_version(asset_id, asset),
            "severity": "warning",
            "status": "passed" if schema_fields else "unknown",
            "affected_count": 0 if schema_fields else None,
            "denominator": len(schema_fields) if schema_fields else None,
            "evaluation_scope": "declared catalog schema",
            "execution_ms": 0,
            "sample_violations": [],
        }
        checks.append(contract_check)
        preview_start = time.perf_counter()
        preview: dict[str, Any] | None = None
        with suppress(KeyError, CatalogPathError, OSError, ValueError):
            preview = self.preview_dataset(asset_id, limit=100, scope=scope)
        preview_rows = preview["records"] if preview else []
        complete_sample = bool(
            preview is not None
            and preview.get("preview_status") == "available"
            and preview.get("has_more") is False
            and preview.get("total_available") == len(preview_rows)
        )
        preview_scope = "entire dataset" if complete_sample else "bounded prefix sample"
        if schema_fields and preview is not None:
            required = [
                field
                for field in schema_fields
                if field.get("nullable") is False and isinstance(field.get("name"), str)
            ]
            if required and preview_rows:
                violations = [
                    f"{row_index}:{field['name']}"
                    for row_index, row in enumerate(preview_rows)
                    for field in required
                    if field["name"] not in row or row.get(field["name"]) is None
                ]
                required_status = (
                    "failed" if violations else "passed" if complete_sample else "not_evaluated"
                )
                required_affected = len(violations)
                required_denominator = len(required) * len(preview_rows)
            elif preview and preview.get("total_available") == 0:
                required_status = "passed"
                required_affected = 0
                required_denominator = 0
            else:
                required_status = "unknown"
                required_affected = None
                required_denominator = None
            checks.append(
                {
                    "check_id": "STR-002",
                    "category": "structural",
                    "name": "Required fields are present and non-null",
                    "rule_version": "1.0.0",
                    "dataset_version": self._asset_version(asset_id, asset),
                    "severity": "critical",
                    "status": required_status,
                    "affected_count": required_affected,
                    "denominator": required_denominator,
                    "evaluation_scope": preview_scope,
                    "execution_ms": round((time.perf_counter() - preview_start) * 1000, 2),
                    "sample_violations": violations[:20] if required and preview_rows else [],
                }
            )
        else:
            checks.append(
                {
                    "check_id": "STR-002",
                    "category": "structural",
                    "name": "Required fields are present and non-null",
                    "rule_version": "1.0.0",
                    "dataset_version": self._asset_version(asset_id, asset),
                    "severity": "critical",
                    "status": "unknown",
                    "affected_count": None,
                    "denominator": None,
                    "evaluation_scope": preview_scope,
                    "execution_ms": round((time.perf_counter() - preview_start) * 1000, 2),
                    "sample_violations": [],
                }
            )

        type_start = time.perf_counter()
        type_violations: list[str] = []
        type_checks = 0
        type_unknown = False
        type_names = {
            "string": str,
            "str": str,
            "utf8": str,
            "integer": int,
            "int": int,
            "int64": int,
            "boolean": bool,
            "bool": bool,
            "float": (int, float),
            "double": (int, float),
            "number": (int, float),
            "array": list,
            "list": list,
            "map": dict,
            "object": dict,
            "json": (dict, list, str, int, float, bool),
        }
        if preview is not None and schema_fields:
            for field in schema_fields:
                name = field.get("name")
                declared_type = str(field.get("physical_type") or "").casefold()
                if not isinstance(name, str):
                    type_unknown = True
                    continue
                expected_type = type_names.get(declared_type)
                if expected_type is None:
                    type_unknown = True
                    continue
                for row_index, row in enumerate(preview_rows):
                    if row.get(name) is None:
                        continue
                    type_checks += 1
                    value = row[name]
                    valid = isinstance(value, expected_type)
                    if expected_type in (int, (int, float)) and isinstance(value, bool):
                        valid = False
                    if not valid:
                        type_violations.append(f"{row_index}:{name}")
        else:
            type_unknown = True
        type_status = (
            "failed"
            if type_violations
            else "unknown"
            if type_unknown or not type_checks
            else "passed"
            if complete_sample
            else "not_evaluated"
        )
        checks.append(
            {
                "check_id": "STR-003",
                "category": "structural",
                "name": "Declared physical datatypes",
                "rule_version": "1.0.0",
                "dataset_version": self._asset_version(asset_id, asset),
                "severity": "warning",
                "status": type_status,
                "affected_count": len(type_violations) if type_checks else None,
                "denominator": type_checks or None,
                "evaluation_scope": preview_scope,
                "execution_ms": round((time.perf_counter() - type_start) * 1000, 2),
                "sample_violations": type_violations[:20],
            }
        )

        # SHACL applies only to actual bounded Turtle datasets.
        semantic_start = time.perf_counter()
        semantic_status = "not_evaluated"
        semantic_affected: int | None = None
        semantic_denominator: int | None = None
        semantic_samples: list[str] = []
        if asset.get("data_format") == "turtle":
            try:
                from pyshacl import validate as shacl_validate
                from rdflib import RDF, SH

                from foundry.console.api.monitor import _validation_graphs

                path = self._asset_location_path(asset, fallback_key="file_path")
                if not path.is_file() or path.stat().st_size > 5 * 1024 * 1024:
                    raise CatalogPathError("Turtle validation is missing or over the byte limit")
                graph = Graph()
                graph.parse(path.as_posix(), format="turtle")
                _data_graph, shapes, _data_file, _shapes_file = _validation_graphs()
                conforms, report_graph, _report_text = shacl_validate(
                    graph, shacl_graph=shapes, inference="rdfs"
                )
                results = list(report_graph.subjects(RDF.type, SH.ValidationResult))
                semantic_status = (
                    "failed" if not conforms else "passed" if len(graph) else "not_evaluated"
                )
                semantic_affected = len(results)
                semantic_denominator = len(graph)
                semantic_samples = [
                    str(report_graph.value(result, SH.resultMessage) or "SHACL violation")[:240]
                    for result in results[:5]
                ]
            except (CatalogPathError, OSError, ValueError, RuntimeError, ImportError):
                semantic_status = "unknown"
                semantic_affected = None
                semantic_denominator = None
                semantic_samples = ["validation_unavailable_or_out_of_bounds"]
        checks.append(
            {
                "check_id": "SEM-001",
                "category": "semantic",
                "name": "SHACL shape conformance",
                "rule_version": "1.0.0",
                "dataset_version": self._asset_version(asset_id, asset),
                "severity": "critical",
                "status": semantic_status,
                "affected_count": semantic_affected,
                "denominator": semantic_denominator,
                "evaluation_scope": "entire Turtle graph up to 5 MiB"
                if asset.get("data_format") == "turtle"
                else "not evaluated for this data format",
                "execution_ms": round((time.perf_counter() - semantic_start) * 1000, 2),
                "sample_violations": semantic_samples,
            }
        )

        statuses = [check["status"] for check in checks]
        overall = (
            "failed"
            if "failed" in statuses
            else "not_evaluated"
            if asset.get("availability_status") == "empty"
            else "incomplete"
            if any(status in {"unknown", "not_evaluated"} for status in statuses)
            else "passed"
        )
        report = QualityReport(
            asset_id=asset_id,
            evaluated_at=_utc_now(),
            overall_status=overall,
            checks=tuple(checks),
        )
        self.repo.save_quality_report(report)
        return report.to_dict()

    def get_lineage(
        self,
        asset_id: str,
        *,
        direction: str = "both",
        depth: int = 3,
        scope: ProvenanceScope | None = None,
    ) -> dict[str, Any]:
        """Feature 10: Bounded BFS traversal of evidence-backed lineage edges."""
        self.ensure_populated()
        scope = scope or ProvenanceScope()
        self._get_authorized_asset(asset_id, scope)
        bounded_depth = min(max(depth, 1), 6)
        ownership = self.repo.asset_visibility_map()

        visited_nodes: set[str] = {asset_id}
        collected_edges: list[dict[str, Any]] = []
        seen_edges: set[str] = set()
        frontier = {asset_id}
        truncated = False

        for _ in range(bounded_depth):
            next_frontier: set[str] = set()
            for node_id in sorted(frontier):
                candidates = self.repo.get_lineage_edges(node_id, limit=MAX_LINEAGE_EDGES + 1)
                if len(candidates) > MAX_LINEAGE_EDGES:
                    truncated = True
                    candidates = candidates[:MAX_LINEAGE_EDGES]
                for edge in candidates:
                    up = edge["upstream_id"]
                    down = edge["downstream_id"]
                    if not self._is_asset_visible(
                        ownership.get(up), scope
                    ) or not self._is_asset_visible(ownership.get(down), scope):
                        continue
                    neighbor = None
                    if direction in ("upstream", "both") and down == node_id:
                        neighbor = up
                    elif direction in ("downstream", "both") and up == node_id:
                        neighbor = down
                    if neighbor is None:
                        continue
                    if edge["edge_id"] not in seen_edges:
                        if len(collected_edges) >= MAX_LINEAGE_EDGES:
                            truncated = True
                            break
                        seen_edges.add(edge["edge_id"])
                        collected_edges.append(edge)
                    if neighbor not in visited_nodes:
                        if len(visited_nodes) >= MAX_LINEAGE_NODES:
                            truncated = True
                            break
                        visited_nodes.add(neighbor)
                        next_frontier.add(neighbor)
                if truncated and len(collected_edges) >= MAX_LINEAGE_EDGES:
                    break
            frontier = next_frontier
            if not frontier or (truncated and len(visited_nodes) >= MAX_LINEAGE_NODES):
                break

        nodes = []
        for nid in sorted(visited_nodes):
            asset = self.repo.get_asset(nid)
            if not self._is_asset_visible(ownership.get(nid), scope):
                continue
            nodes.append(
                {
                    "id": nid,
                    "name": asset["name"] if asset else nid,
                    "data_layer": asset["data_layer"] if asset else "unknown",
                    "asset_type": asset["asset_type"] if asset else "unknown",
                }
            )

        allowed_ids = {n["id"] for n in nodes}
        filtered_edges = [
            e
            for e in collected_edges
            if e["upstream_id"] in allowed_ids and e["downstream_id"] in allowed_ids
        ]
        return {
            "api_version": "v1",
            "root_asset_id": asset_id,
            "nodes": nodes,
            "edges": filtered_edges,
            "truncated": truncated,
            "max_nodes": MAX_LINEAGE_NODES,
            "max_edges": MAX_LINEAGE_EDGES,
        }

    def _get_authorized_asset(
        self,
        asset_id: str,
        scope: ProvenanceScope | None,
        *,
        include_internal: bool = False,
    ) -> dict[str, Any]:
        """Load an asset only after applying the caller's source visibility."""
        asset = self.repo.get_asset(asset_id, include_internal=include_internal)
        effective_scope = scope or ProvenanceScope()
        if asset is None or not self._is_asset_visible(asset, effective_scope):
            raise KeyError(asset_id)
        return asset

    @staticmethod
    def _is_asset_visible(asset: dict[str, Any] | None, scope: ProvenanceScope) -> bool:
        """Source assets require a grant; only ontology and sample RDF are public."""
        if asset is None:
            return False
        if scope.all_sources:
            return True
        source_id = asset.get("source_id")
        if source_id:
            return CatalogService._scope_allows_source(scope, source_id)
        return asset.get("asset_type") in {"ontology_module", "rdf_dataset"}

    @staticmethod
    def _visible_source_ids(scope: ProvenanceScope) -> tuple[str, ...] | None:
        """Return canonical source IDs for repository visibility filters."""
        if scope.all_sources:
            return None
        return tuple(
            sorted(
                {
                    normalized
                    for candidate in scope.source_ids
                    if (normalized := CatalogService._normalize_source_scope(candidate)) is not None
                }
            )
        )

    @staticmethod
    def _normalize_source_scope(source_id: object) -> str | None:
        """Normalize configured short or absolute source identifiers safely."""
        if not isinstance(source_id, str) or not source_id.strip():
            return None
        try:
            return normalize_source_id(source_id)
        except ValueError:
            return None

    @staticmethod
    def _scope_allows_source(scope: ProvenanceScope, source_id: object) -> bool:
        """Accept both configured source names and their canonical identifiers."""
        if scope.all_sources:
            return True
        normalized = CatalogService._normalize_source_scope(source_id)
        return bool(
            normalized
            and any(
                CatalogService._normalize_source_scope(candidate) == normalized
                for candidate in scope.source_ids
            )
        )

    def _asset_version(self, asset_id: str, asset: dict[str, Any]) -> str:
        """Fingerprint schema and manifest metadata for versioned profile caching."""
        stored_version = self.repo.get_asset_version(asset_id)
        if stored_version is not None:
            return stored_version
        objects = self.repo.get_storage_objects(asset_id)
        version_parts = {
            "schema_version": asset.get("schema_version"),
            "contract_version": asset.get("contract_version"),
            "updated_at": asset.get("updated_at"),
            "logical_record_count": asset.get("logical_record_count"),
            "physical_row_count": asset.get("physical_row_count"),
            "physical_size_bytes": asset.get("physical_size_bytes"),
            "objects": [
                {
                    "object_id": row["object_id"],
                    "size_bytes": row["size_bytes"],
                    "row_count": row["row_count"],
                    "checksum": row["checksum"],
                    "max_timestamp": row["max_timestamp"],
                }
                for row in objects
            ],
        }
        encoded = json.dumps(version_parts, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @staticmethod
    def _resolve_location_uri(location_uri: str) -> Path:
        """Resolve a registered catalog URI under its configured storage root."""
        parsed = urlsplit(location_uri)
        if parsed.scheme != "catalog" or parsed.query or parsed.fragment:
            raise CatalogPathError("invalid catalog location")
        namespace = parsed.netloc
        relative_text = unquote(parsed.path.lstrip("/"))
        relative = Path(relative_text) if relative_text else Path()
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or "\\" in relative_text
            or "\x00" in relative_text
        ):
            raise CatalogPathError("invalid catalog location")

        if namespace == "event-log":
            if relative_text == "production":
                return CatalogService._validate_safe_path(production_event_log_path())
            if relative_text == "demo":
                return CatalogService._validate_safe_path(demo_event_log_path())
            raise CatalogPathError("unknown event log")

        if namespace == "repo":
            root = Path(__file__).resolve().parents[2]
        elif namespace == "lake":
            root = default_lake_root()
        elif namespace == "reference":
            root = reference_path()
        elif namespace == "osm":
            root = data_root() / "data" / "osm" / "geofabrik"
        elif namespace == "crawl":
            root = crawl_path() / "osint-vietnam-scs"
        elif namespace == "oxigraph":
            configured = os.environ.get("FOUNDRY_OXIGRAPH_SNAPSHOT_ROOT")
            if not configured:
                raise CatalogPathError("Oxigraph snapshot root is not configured")
            root = Path(configured).expanduser()
        else:
            raise CatalogPathError("unknown catalog location namespace")

        resolved_root = root.expanduser().resolve()
        resolved = (resolved_root / relative).resolve()
        if resolved != resolved_root and resolved_root not in resolved.parents:
            raise CatalogPathError("catalog location is outside its registered root")
        return resolved

    @staticmethod
    def _validate_safe_path(candidate: Path) -> Path:
        """Prevent path traversal outside known project/data roots."""
        resolved = candidate.resolve()
        allowed_roots = (
            data_root().resolve(),
            default_lake_root().resolve(),
            reference_path().resolve(),
            crawl_path().resolve(),
            Path(__file__).resolve().parents[2],
        )
        configured_oxigraph = os.environ.get("FOUNDRY_OXIGRAPH_SNAPSHOT_ROOT")
        if configured_oxigraph:
            allowed_roots += (Path(configured_oxigraph).expanduser().resolve(),)
        if not any(resolved == root or root in resolved.parents for root in allowed_roots):
            raise CatalogPathError("path outside authorized catalog roots")
        return resolved

    @staticmethod
    def _redact_provenance(
        payload: dict[str, Any], scope: ProvenanceScope | None
    ) -> dict[str, Any]:
        """Recursively remove provenance owned by sources outside the caller scope."""
        if scope is None or scope.all_sources:
            return payload

        def source_is_visible(value: Any) -> bool:
            return isinstance(value, str) and CatalogService._scope_allows_source(scope, value)

        def redact(value: Any, inherited_source: str | None = None) -> Any:
            if isinstance(value, list):
                return [redact(item, inherited_source) for item in value]
            if not isinstance(value, dict):
                return value

            source = value.get("source_id") or value.get("external_source") or inherited_source
            visible_source = source if source_is_visible(source) else None
            result: dict[str, Any] = {}
            for key, item in value.items():
                if key in {"source_id", "external_source"}:
                    result[key] = item if source_is_visible(item) else "[redacted]"
                elif key == "source_ids":
                    source_ids = item if isinstance(item, (list, tuple)) else [item]
                    result[key] = [
                        source_id for source_id in source_ids if source_is_visible(source_id)
                    ]
                elif key == "evidence":
                    if not isinstance(item, list):
                        result[key] = []
                        continue
                    visible_evidence = [
                        redact(evidence, visible_source)
                        for evidence in item
                        if isinstance(evidence, dict)
                        and source_is_visible(
                            evidence.get("source_id") or evidence.get("external_source")
                        )
                    ]
                    # Evidence must identify its own source. Inheriting the
                    # container's source would expose unattributed evidence.
                    if visible_evidence or not item:
                        result[key] = visible_evidence
                else:
                    result[key] = redact(item, visible_source)
            return result

        redacted = redact(payload)
        return redacted if isinstance(redacted, dict) else {}
