"""Measure indexed catalog search and bounded Parquet preview workloads."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import resource
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

REPO_ROOT = Path(__file__).resolve().parents[1]
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())

from foundry.catalog.models import AssetDescriptor, StorageObjectDescriptor  # noqa: E402
from foundry.catalog.repository import CatalogRepository  # noqa: E402
from foundry.catalog.service import CatalogService  # noqa: E402
from foundry.console.api.provenance_access import ProvenanceScope  # noqa: E402


def _percentile(values: list[float], probability: float) -> float:
    """Return a nearest-rank percentile in milliseconds."""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil(probability * len(ordered)) - 1)
    return round(ordered[index] * 1_000, 3)


def _rss_peak_mb() -> float:
    """Normalize the platform-specific ru_maxrss result to megabytes."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 * 1024 if platform.system() == "Darwin" else 1024), 2)


def _memory_total_bytes() -> int | None:
    """Read physical memory size without adding a runtime dependency."""
    if platform.system() == "Darwin":
        result = subprocess.run(
            ["sysctl", "-n", "hw.memsize"],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 and result.stdout.strip().isdigit():
            return int(result.stdout.strip())
    if hasattr(os, "sysconf"):
        try:
            return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
        except (OSError, ValueError):
            return None
    return None


def _make_assets(count: int) -> list[AssetDescriptor]:
    """Build deterministic metadata-only assets for the indexing workload."""
    now = "2026-12-02T00:00:00Z"
    return [
        AssetDescriptor(
            asset_id=f"benchmark:asset:{index:06d}",
            name=f"Catalog Asset {index:06d}",
            description=f"Benchmark group {index % 20} vehicle observations",
            asset_type="parquet_dataset",
            data_layer="lake",
            source_id=f"urn:source:benchmark-{index % 50:02d}",
            storage_backend="parquet_lake",
            data_format="parquet",
            schema_version="benchmark-v1",
            logical_record_count=100_000,
            physical_row_count=100_000,
            physical_size_bytes=16_384,
            updated_at=now,
            collected_at=now,
            tags=("benchmark", f"group-{index % 20:02d}"),
            schema_fields=(
                {"name": "vehicle_id", "physical_type": "string", "nullable": False},
                {"name": "observed_at", "physical_type": "timestamp", "nullable": False},
            ),
        )
        for index in range(count)
    ]


def _search_latency(
    repository: CatalogRepository, *, calls: int, concurrency: int
) -> dict[str, Any]:
    """Measure paginated indexed searches under a fixed concurrent workload."""

    def request(index: int) -> float:
        started = time.perf_counter()
        repository.search_assets(
            q="vehicle observations",
            asset_type="parquet_dataset",
            source_id=f"urn:source:benchmark-{index % 50:02d}",
            sort_by="name",
            limit=50,
            offset=(index % 5) * 50,
        )
        return time.perf_counter() - started

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        timings = list(executor.map(request, range(calls)))
    return {
        "calls": calls,
        "concurrency": concurrency,
        "p50_ms": _percentile(timings, 0.50),
        "p95_ms": _percentile(timings, 0.95),
        "max_ms": round(max(timings, default=0.0) * 1_000, 3),
    }


def _write_parquet(path: Path, row_count: int, row_group_size: int) -> int:
    """Write a bounded-memory synthetic Parquet dataset in row groups."""
    schema = pa.schema(
        [
            pa.field("record_id", pa.int64(), nullable=False),
            pa.field("measurement", pa.float64(), nullable=False),
            pa.field("source_code", pa.string(), nullable=False),
        ]
    )
    writer = pq.ParquetWriter(path, schema, compression="zstd")
    try:
        for start in range(0, row_count, row_group_size):
            end = min(start + row_group_size, row_count)
            ids = range(start, end)
            table = pa.Table.from_arrays(
                [
                    pa.array(ids, type=pa.int64()),
                    pa.array((value * 0.5 for value in ids), type=pa.float64()),
                    pa.array(["ais"] * (end - start), type=pa.string()),
                ],
                schema=schema,
            )
            writer.write_table(table, row_group_size=row_group_size)
    finally:
        writer.close()
    return path.stat().st_size


def _elapsed(callable_: Any) -> tuple[Any, float]:
    """Return a callable result and elapsed seconds."""
    started = time.perf_counter()
    result = callable_()
    return result, time.perf_counter() - started


def _preview_workload(
    service: CatalogService, asset_id: str, row_count: int, calls: int, concurrency: int
) -> dict[str, Any]:
    """Measure first, middle, and tail pages plus sampled profiling."""
    offsets = {
        "first_page": 0,
        "middle_page": max(0, row_count // 2),
        "tail_page": max(0, row_count - 100),
    }
    page_results: dict[str, Any] = {}
    scope = ProvenanceScope(all_sources=True)
    for label, offset in offsets.items():
        timings = []
        last_preview: dict[str, Any] | None = None
        for _ in range(calls):
            last_preview, elapsed = _elapsed(
                lambda offset=offset: service.preview_dataset(
                    asset_id,
                    limit=100,
                    offset=offset,
                    scope=scope,
                )
            )
            timings.append(elapsed)
        assert last_preview is not None
        page_results[label] = {
            "offset": offset,
            "returned": last_preview["returned"],
            "total_available": last_preview["total_available"],
            "preview_status": last_preview["preview_status"],
            "has_more": last_preview["has_more"],
            "calls": calls,
            "warm_cache_p50_ms": _percentile(timings, 0.50),
            "warm_cache_p95_ms": _percentile(timings, 0.95),
        }

    concurrent_offsets = [*offsets.values(), row_count // 4]

    def preview_at(offset: int) -> tuple[dict[str, Any], float]:
        return _elapsed(
            lambda: service.preview_dataset(
                asset_id,
                limit=100,
                offset=offset,
                scope=scope,
            )
        )

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        concurrent_results = list(executor.map(preview_at, concurrent_offsets))
    profile, profile_seconds = _elapsed(
        lambda: service.profile_dataset(asset_id, sample_limit=100, scope=scope)
    )
    cached_profile, cached_profile_seconds = _elapsed(
        lambda: service.profile_dataset(asset_id, sample_limit=100, scope=scope)
    )
    detail_timings = [
        _elapsed(lambda: service.get_asset_detail(asset_id, scope=scope))[1] for _ in range(calls)
    ]
    return {
        "row_count": row_count,
        "page_size": 100,
        "page_results": page_results,
        "concurrent_pages": {
            "calls": len(concurrent_results),
            "concurrency": concurrency,
            "p95_ms": _percentile([elapsed for _, elapsed in concurrent_results], 0.95),
            "all_pages_available": all(
                response["preview_status"] == "available"
                and response["returned"] == min(100, max(0, row_count - offset))
                for (response, _), offset in zip(
                    concurrent_results, concurrent_offsets, strict=True
                )
            ),
        },
        "profile": {
            "stat_mode": profile["stat_mode"],
            "sample_size": profile["sample_size"],
            "dataset_version": profile["dataset_version"],
            "cold_ms": round(profile_seconds * 1_000, 3),
            "cached_ms": round(cached_profile_seconds * 1_000, 3),
            "cache_hit": cached_profile["dataset_version"] == profile["dataset_version"],
        },
        "dataset_detail": {
            "calls": calls,
            "warm_cache_p50_ms": _percentile(detail_timings, 0.50),
            "warm_cache_p95_ms": _percentile(detail_timings, 0.95),
        },
    }


def run_benchmark(
    *,
    asset_count: int,
    row_count: int,
    calls: int,
    concurrency: int,
    row_group_size: int,
) -> dict[str, Any]:
    """Run the requested catalog scale checks in an isolated temporary root."""
    with tempfile.TemporaryDirectory(prefix="data-catalog-benchmark-") as temporary:
        temp_root = Path(temporary)
        lake_root = temp_root / "lake"
        lake_root.mkdir()
        os.environ["FOUNDRY_LAKE_ROOT"] = lake_root.as_posix()

        repository = CatalogRepository(temp_root / "catalog.sqlite3")
        assets, index_seconds = _elapsed(
            lambda: repository.replace_projection(
                assets=_make_assets(asset_count),
                storage_objects=[],
                snapshots=[],
                lineage_edges=[],
                refreshed_at="2026-12-02T00:00:00Z",
            )
        )
        del assets
        search = _search_latency(repository, calls=calls, concurrency=concurrency)

        parquet_path = lake_root / "catalog-benchmark.parquet"
        parquet_bytes, write_seconds = _elapsed(
            lambda: _write_parquet(parquet_path, row_count, row_group_size)
        )
        parquet_asset = AssetDescriptor(
            asset_id="benchmark:dataset:ten-million-rows",
            name="10M-row preview benchmark",
            description="Synthetic benchmark dataset; not production data.",
            asset_type="parquet_dataset",
            data_layer="lake",
            source_id="urn:source:benchmark",
            storage_backend="parquet_lake",
            data_format="parquet",
            schema_version="benchmark-v1",
            logical_record_count=row_count,
            physical_row_count=row_count,
            physical_size_bytes=parquet_bytes,
            collected_at="2026-12-02T00:00:00Z",
            metadata={"manifest_size_bytes": parquet_bytes},
        )
        parquet_object = StorageObjectDescriptor(
            object_id="benchmark:object:ten-million-rows",
            asset_id=parquet_asset.asset_id,
            storage_backend="parquet_lake",
            data_layer="lake",
            data_format="parquet",
            location_key="catalog://lake/catalog-benchmark.parquet",
            size_bytes=parquet_bytes,
            row_count=row_count,
            exists_on_disk=True,
            registered_in_manifest=True,
        )
        repository.replace_projection(
            assets=[parquet_asset],
            storage_objects=[parquet_object],
            snapshots=[],
            lineage_edges=[],
            refreshed_at="2026-12-02T00:00:00Z",
        )
        service = CatalogService(repository, collectors=[])
        preview = _preview_workload(
            service,
            parquet_asset.asset_id,
            row_count,
            calls=calls,
            concurrency=concurrency,
        )
        sqlite_version = sqlite3.sqlite_version
        report = {
            "benchmark": "data-catalog-scale-v1",
            "measured_at": datetime.now(UTC).isoformat(),
            "environment": {
                "platform": platform.platform(),
                "machine": platform.machine(),
                "logical_cpu_count": os.cpu_count(),
                "memory_total_bytes": _memory_total_bytes(),
                "python": sys.version.split()[0],
                "sqlite": sqlite_version,
                "pyarrow": pa.__version__,
                "filesystem": "local temporary directory on the current system volume",
                "cache_state": "metadata and Parquet pages were warmed by the first request",
                "process_peak_rss_mb": _rss_peak_mb(),
            },
            "workload": {
                "catalog_assets": asset_count,
                "parquet_rows": row_count,
                "parquet_row_group_size": row_group_size,
                "search_page_size": 50,
                "preview_page_size": 100,
                "concurrency": concurrency,
                "calls_per_warm_page": calls,
            },
            "results": {
                "catalog_index_build_seconds": round(index_seconds, 3),
                "concurrent_indexed_search": search,
                "parquet_file_bytes": parquet_bytes,
                "parquet_write_seconds": round(write_seconds, 3),
                "parquet_preview": preview,
                "target_status": {
                    "search_p95_under_200ms": search["p95_ms"] <= 200,
                    "dataset_detail_p95_under_200ms": (
                        preview["dataset_detail"]["warm_cache_p95_ms"] <= 200
                    ),
                    "all_preview_pages_available": preview["concurrent_pages"][
                        "all_pages_available"
                    ],
                    "warm_first_page_p95_under_1000ms": (
                        preview["page_results"]["first_page"]["warm_cache_p95_ms"] <= 1_000
                    ),
                },
            },
        }
        repository.close()
        return report


def main() -> None:
    """Parse benchmark options and print or write the JSON report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=int, default=100_000)
    parser.add_argument("--rows", type=int, default=10_000_000)
    parser.add_argument("--calls", type=int, default=5)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--row-group-size", type=int, default=250_000)
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    if min(arguments.assets, arguments.rows, arguments.calls, arguments.concurrency) < 1:
        parser.error("assets, rows, calls, and concurrency must be positive")
    report = run_benchmark(
        asset_count=arguments.assets,
        row_count=arguments.rows,
        calls=arguments.calls,
        concurrency=arguments.concurrency,
        row_group_size=arguments.row_group_size,
    )
    encoded = json.dumps(report, indent=2, sort_keys=True)
    if arguments.output:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)


if __name__ == "__main__":
    main()
