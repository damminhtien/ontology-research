"""CatalogService: orchestrates metadata refresh, profiling, bounded previews, quality & lineage."""

from __future__ import annotations

import json
import shutil
import statistics
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rdflib import Graph

from foundry.catalog.collectors import MetadataCollector, default_collectors
from foundry.catalog.models import (
    DatasetProfile,
    QualityReport,
)
from foundry.catalog.repository import CatalogRepository
from foundry.console.api.provenance_access import ProvenanceScope
from foundry.events import EventLog
from foundry.lake import default_lake_root
from foundry.paths import data_root

MAX_PREVIEW_ROWS = 500
MAX_PREVIEW_BYTES = 512 * 1024  # 512 KB cap per preview response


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

    def refresh(self, *, force: bool = False) -> dict[str, Any]:
        """Idempotently refresh catalog metadata from all registered collectors."""
        last_refresh = self.repo.get_checkpoint("last_refresh_at")
        if not force and last_refresh:
            total, _ = self.repo.search_assets(limit=1)
            if total > 0:
                return {"refreshed": False, "last_refresh_at": last_refresh, "assets": total}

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

        self.repo.clear_projection()
        if all_assets:
            self.repo.upsert_assets(all_assets)
        if all_objects:
            self.repo.upsert_storage_objects(all_objects)
        if all_snapshots:
            self.repo.upsert_snapshots(all_snapshots)
        if all_edges:
            self.repo.upsert_lineage_edges(all_edges)

        self.repo.set_checkpoint("last_refresh_at", now_iso)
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
        if total == 0:
            self.refresh(force=True)

    def search_assets(self, **kwargs: Any) -> dict[str, Any]:
        """Search catalog metadata with server-side pagination (default 50, max 200)."""
        self.ensure_populated()
        limit = min(max(int(kwargs.pop("limit", 50)), 1), 200)
        offset = max(int(kwargs.pop("offset", 0)), 0)
        total, items = self.repo.search_assets(limit=limit, offset=offset, **kwargs)
        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(items) < total,
            "items": items,
        }

    def get_asset_detail(self, asset_id: str) -> dict[str, Any] | None:
        """Return full 8-section detail payload for one logical asset."""
        self.ensure_populated()
        asset = self.repo.get_asset(asset_id)
        if asset is None:
            return None
        return {
            "asset": asset,
            "storage_objects": self.repo.get_storage_objects(asset_id),
            "profile": self.repo.get_profile(asset_id),
            "snapshots": self.repo.get_snapshots(asset_id),
            "quality_history": self.repo.get_quality_history(asset_id, limit=5),
            "lineage": self.get_lineage(asset_id, depth=2),
            "ontology_coverage": self.ontology_coverage(asset_id=asset_id),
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
        scope: ProvenanceScope | None = None,
    ) -> dict[str, Any]:
        """Return bounded, format-aware preview records under row, byte, and path limits."""
        self.ensure_populated()
        asset = self.repo.get_asset(asset_id)
        if asset is None:
            raise KeyError(asset_id)

        bounded_limit = min(max(limit, 1), MAX_PREVIEW_ROWS)
        bounded_offset = max(offset, 0)
        fmt = asset["data_format"]
        meta = asset.get("metadata", {})
        records: list[dict[str, Any]] = []
        total_available: int | None = asset.get("logical_record_count")

        if asset["asset_type"] == "canonical_event_log" and meta.get("file_path"):
            path = self._validate_safe_path(Path(meta["file_path"]))
            if path.exists():
                log = EventLog(path)
                total_available, events = log.recent_events(
                    limit=min(bounded_offset + bounded_limit, MAX_PREVIEW_ROWS)
                )
                for ev in events[bounded_offset : bounded_offset + bounded_limit]:
                    row = {
                        "event_id": ev.event_id,
                        "event_type": ev.event_type,
                        "occurred_at": ev.occurred_at,
                        "payload": self._redact_provenance(ev.payload, scope),
                    }
                    records.append(row)

        elif asset["asset_type"] == "read_model":
            from foundry.console.api.projection import _read_model

            model = _read_model()
            page = model.geospatial_positions_page(limit=bounded_limit, offset=bounded_offset)
            total_available = page.total
            for pos in page.items:
                item = dict(pos)
                if scope is not None:
                    item["source_ids"] = [s for s in pos.get("source_ids", ()) if scope.allows(s)]
                    if not scope.all_sources and not item["source_ids"]:
                        item["provenance_redacted"] = True
                records.append(item)

        elif fmt == "turtle" and meta.get("file_path"):
            path = self._validate_safe_path(Path(meta["file_path"]))
            if path.exists():
                g = Graph()
                g.parse(path.as_posix(), format="turtle")
                triples = sorted((str(s), str(p), str(o)) for s, p, o in g)
                total_available = len(triples)
                for s, p, o in triples[bounded_offset : bounded_offset + bounded_limit]:
                    records.append({"subject": s, "predicate": p, "object": o})

        elif asset["asset_type"] == "data_source":
            records = [
                {
                    "source_id": asset["source_id"],
                    "contract": {k: v for k, v in meta.items() if k != "crawl_root"},
                }
            ]
            total_available = 1

        if filter_col and filter_val is not None:
            needle = filter_val.lower()
            records = [r for r in records if needle in str(r.get(filter_col, "")).lower()]

        if sort_by and records and sort_by in records[0]:
            records.sort(key=lambda r: str(r.get(sort_by, "")))

        # Enforce byte ceiling
        encoded = json.dumps(records).encode("utf-8")
        truncated_bytes = False
        while len(encoded) > MAX_PREVIEW_BYTES and len(records) > 1:
            records.pop()
            truncated_bytes = True
            encoded = json.dumps(records).encode("utf-8")

        return {
            "asset_id": asset_id,
            "data_format": fmt,
            "limit": bounded_limit,
            "offset": bounded_offset,
            "returned": len(records),
            "total_available": total_available,
            "truncated_by_byte_limit": truncated_bytes,
            "records": records,
        }

    def profile_dataset(
        self, asset_id: str, *, sample_limit: int = 500, force: bool = False
    ) -> dict[str, Any]:
        """Compute and cache statistical profile (exact vs sampled vs estimated)."""
        self.ensure_populated()
        if not force:
            cached = self.repo.get_profile(asset_id)
            if cached is not None:
                return cached

        asset = self.repo.get_asset(asset_id)
        if asset is None:
            raise KeyError(asset_id)

        preview = self.preview_dataset(
            asset_id, limit=min(sample_limit, MAX_PREVIEW_ROWS), offset=0
        )
        rows = preview["records"]
        total_rec = asset.get("logical_record_count")

        if not rows:
            profile = DatasetProfile(
                asset_id=asset_id,
                profiled_at=_utc_now(),
                stat_mode="unavailable"
                if asset["availability_status"] == "unavailable"
                else "exact",
                sample_size=0,
                record_count=total_rec,
                dataset_version=asset.get("schema_version"),
                fields=(),
            )
            self.repo.save_profile(profile)
            return profile.to_dict()

        stat_mode = "exact" if total_rec is not None and len(rows) >= total_rec else "sampled"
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
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            ]
            num_summary = None
            if num_vals:
                num_summary = {
                    "min": min(num_vals),
                    "max": max(num_vals),
                    "mean": round(statistics.mean(num_vals), 4),
                    "stddev": round(statistics.stdev(num_vals), 4) if len(num_vals) > 1 else 0.0,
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
            dataset_version=asset.get("schema_version"),
            fields=tuple(field_stats),
            earliest_timestamp=min(timestamps) if timestamps else None,
            latest_timestamp=max(timestamps) if timestamps else None,
        )
        self.repo.save_profile(profile)
        return profile.to_dict()

    def list_sources(self) -> dict[str, Any]:
        """Feature 05: List source contracts and link to assets/history without secrets."""
        self.ensure_populated()
        _, items = self.repo.search_assets(asset_type="data_source", limit=200)
        return {"total": len(items), "sources": items}

    def storage_breakdown(self) -> dict[str, Any]:
        """Feature 06: Deduplicated physical storage footprint & Parquet Lake health."""
        self.ensure_populated()
        objs = self.repo.get_storage_objects()

        # Deduplicate shared physical objects by location_key
        unique_objs: dict[str, dict[str, Any]] = {}
        for o in objs:
            unique_objs.setdefault(o["location_key"], o)

        by_backend: dict[str, dict[str, int]] = {}
        by_layer: dict[str, dict[str, int]] = {}
        by_format: dict[str, dict[str, int]] = {}
        missing_files: list[dict[str, Any]] = []
        unregistered_files: list[dict[str, Any]] = []
        compaction_candidates: list[dict[str, Any]] = []
        total_registered_bytes = 0

        for o in unique_objs.values():
            sz = o.get("size_bytes") or 0
            if o["registered_in_manifest"]:
                total_registered_bytes += sz
            if o.get("exists_on_disk") is False:
                missing_files.append(o)
            if not o["registered_in_manifest"]:
                unregistered_files.append(o)
            if o["data_format"] == "parquet" and 0 < sz < 1024 * 1024:
                compaction_candidates.append(o)

            for bucket_map, key in (
                (by_backend, o["storage_backend"]),
                (by_layer, o["data_layer"]),
                (by_format, o["data_format"]),
            ):
                b = bucket_map.setdefault(key, {"count": 0, "bytes": 0})
                b["count"] += 1
                b["bytes"] += sz

        lake_root = default_lake_root()
        disk_target = lake_root if lake_root.exists() else data_root()
        disk_target.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(disk_target)

        return {
            "total_unique_objects": len(unique_objs),
            "total_registered_bytes": total_registered_bytes,
            "disk": {
                "path": disk_target.as_posix(),
                "total_bytes": usage.total,
                "used_bytes": usage.used,
                "free_bytes": usage.free,
            },
            "by_backend": by_backend,
            "by_layer": by_layer,
            "by_format": by_format,
            "anomalies": {
                "missing_files": missing_files,
                "unregistered_files": unregistered_files,
                "compaction_candidates": compaction_candidates,
            },
        }

    def ontology_coverage(self, *, asset_id: str | None = None) -> dict[str, Any]:
        """Feature 07: Map datasets to canonical ontology IRIs and measure coverage."""
        self.ensure_populated()
        from foundry.console.api.ontology import ontology_model

        model_data = ontology_model()
        all_classes = set(model_data.get("classes", {}).keys())
        all_props = {p["iri"] for p in model_data.get("properties", [])}

        if asset_id:
            asset = self.repo.get_asset(asset_id)
            assets = [asset] if asset else []
        else:
            _, assets = self.repo.search_assets(limit=200)

        mapped_classes = {c for a in assets if a for c in a.get("ontology_classes", [])}
        mapped_props = {p for a in assets if a for p in a.get("ontology_properties", [])}

        return {
            "eligible_classes": len(all_classes),
            "eligible_properties": len(all_props),
            "declared_mapped_classes": sorted(mapped_classes),
            "declared_mapped_properties": sorted(mapped_props),
            "unused_class_count": max(len(all_classes - mapped_classes), 0),
            "unused_property_count": max(len(all_props - mapped_props), 0),
        }

    def compare_snapshots(self, left_id: str, right_id: str) -> dict[str, Any]:
        """Feature 08: Compare two historical/current dataset snapshots safely."""
        self.ensure_populated()
        left = self.repo.get_snapshot(left_id)
        right = self.repo.get_snapshot(right_id)
        if left is None or right is None:
            raise KeyError(left_id if left is None else right_id)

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
                "schema_changed": left.get("schema_version") != right.get("schema_version"),
                "ontology_changed": left.get("ontology_version") != right.get("ontology_version"),
                "checksum_changed": left.get("checksum") != right.get("checksum"),
            },
        }

    def evaluate_quality(self, asset_id: str) -> dict[str, Any]:
        """Feature 09: Physical, Structural, and Semantic quality checks per asset."""
        self.ensure_populated()
        asset = self.repo.get_asset(asset_id)
        if asset is None:
            raise KeyError(asset_id)

        checks: list[dict[str, Any]] = []
        objs = self.repo.get_storage_objects(asset_id)

        # 1. Physical Integrity
        t0 = time.perf_counter()
        missing = [o["location_key"] for o in objs if o.get("exists_on_disk") is False]
        checks.append(
            {
                "check_id": "PHY-001",
                "category": "physical",
                "name": "Physical Storage Presence",
                "rule_version": "1.0.0",
                "dataset_version": asset.get("schema_version"),
                "severity": "critical",
                "status": "not_applicable" if not objs else ("failed" if missing else "passed"),
                "affected_count": len(missing),
                "denominator": len(objs),
                "execution_ms": round((time.perf_counter() - t0) * 1000, 2),
                "sample_violations": missing[:5],
            }
        )

        # 2. Structural Quality
        t1 = time.perf_counter()
        schema_fields = asset.get("schema_fields") or []
        checks.append(
            {
                "check_id": "STR-001",
                "category": "structural",
                "name": "Schema Contract Declared",
                "rule_version": "1.0.0",
                "dataset_version": asset.get("schema_version"),
                "severity": "warning",
                "status": "passed" if (schema_fields or asset.get("schema_version")) else "unknown",
                "affected_count": 0,
                "denominator": 1,
                "execution_ms": round((time.perf_counter() - t1) * 1000, 2),
                "sample_violations": [],
            }
        )

        # 3. Semantic Quality
        t2 = time.perf_counter()
        sem_status = "not_evaluated"
        affected = 0
        denom = 1
        violations: list[str] = []
        if asset["data_format"] == "turtle" and asset.get("metadata", {}).get("file_path"):
            try:
                from pyshacl import validate as shacl_validate

                from foundry.console.api.monitor import _validation_graphs

                g = Graph()
                g.parse(asset["metadata"]["file_path"], format="turtle")
                _dg, shapes, _df, _sf = _validation_graphs()
                conforms, _rg, report_text = shacl_validate(g, shacl_graph=shapes, inference="rdfs")
                sem_status = "passed" if conforms else "failed"
                if not conforms:
                    affected = 1
                    violations = [report_text[:300]]
            except Exception as exc:
                sem_status = "unknown"
                violations = [str(exc)]

        checks.append(
            {
                "check_id": "SEM-001",
                "category": "semantic",
                "name": "SHACL Shape Conformance",
                "rule_version": "1.0.0",
                "dataset_version": asset.get("schema_version"),
                "severity": "critical",
                "status": sem_status,
                "affected_count": affected,
                "denominator": denom,
                "execution_ms": round((time.perf_counter() - t2) * 1000, 2),
                "sample_violations": violations,
            }
        )

        overall = (
            "failed"
            if any(c["status"] == "failed" for c in checks)
            else ("passed" if any(c["status"] == "passed" for c in checks) else "not_evaluated")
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
        bounded_depth = min(max(depth, 1), 6)
        all_edges = self.repo.get_lineage_edges()

        visited_nodes: set[str] = {asset_id}
        collected_edges: list[dict[str, Any]] = []
        seen_edges: set[str] = set()
        frontier = {asset_id}

        for _ in range(bounded_depth):
            next_frontier: set[str] = set()
            for edge in all_edges:
                up = edge["upstream_id"]
                down = edge["downstream_id"]
                if direction in ("upstream", "both") and down in frontier:
                    if edge["edge_id"] not in seen_edges:
                        seen_edges.add(edge["edge_id"])
                        collected_edges.append(edge)
                    if up not in visited_nodes:
                        visited_nodes.add(up)
                        next_frontier.add(up)
                if direction in ("downstream", "both") and up in frontier:
                    if edge["edge_id"] not in seen_edges:
                        seen_edges.add(edge["edge_id"])
                        collected_edges.append(edge)
                    if down not in visited_nodes:
                        visited_nodes.add(down)
                        next_frontier.add(down)
            frontier = next_frontier
            if not frontier:
                break

        nodes = []
        for nid in sorted(visited_nodes):
            asset = self.repo.get_asset(nid)
            if (
                asset
                and asset.get("source_id")
                and scope is not None
                and not scope.allows(asset["source_id"])
            ):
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
        return {"root_asset_id": asset_id, "nodes": nodes, "edges": filtered_edges}

    @staticmethod
    def _validate_safe_path(candidate: Path) -> Path:
        """Prevent path traversal outside known project/data roots."""
        resolved = candidate.resolve()
        allowed_roots = (
            data_root().resolve(),
            default_lake_root().resolve(),
            Path(__file__).resolve().parents[2],
        )
        if not any(resolved == root or root in resolved.parents for root in allowed_roots):
            raise CatalogPathError(f"path outside authorized catalog roots: {candidate}")
        return resolved

    @staticmethod
    def _redact_provenance(
        payload: dict[str, Any], scope: ProvenanceScope | None
    ) -> dict[str, Any]:
        """Respect source-scoped provenance permissions on event payloads."""
        if scope is None or scope.all_sources:
            return payload
        out = dict(payload)
        src = out.get("source_id") or out.get("external_source")
        if src and not scope.allows(src):
            out["source_id"] = "[redacted]"
            out.pop("evidence", None)
        return out
