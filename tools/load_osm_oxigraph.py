"""Load a complete compressed OSM RDF projection into an on-disk Oxigraph store."""

from __future__ import annotations

import argparse
import gc
import gzip
import importlib.metadata
import json
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from import_osm_geofabrik import _atomic_json, _write_report
from pyoxigraph import RdfFormat, Store


def _store_quad_count(store: Store) -> int:
    result = store.query("SELECT (COUNT(*) AS ?quad_count) WHERE { GRAPH ?g { ?s ?p ?o } }")
    return int(next(iter(result))["quad_count"].value)


def _directory_size(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _load_store(manifest_path: Path, manifest: dict) -> dict:
    rdf = manifest.get("rdf_export", {})
    if rdf.get("status") != "complete":
        raise SystemExit("The manifest does not describe a completed RDF export.")
    rdf_path = Path(rdf["path"])
    expected_quads = int(rdf["quad_count"])
    store_root = manifest_path.parent / "oxigraph"
    store_root.mkdir(parents=True, exist_ok=True)
    store_path = store_root / f"{manifest['dataset_id']}-{rdf['sha256'][:16]}"
    if store_path.exists():
        store = Store.read_only(str(store_path))
        try:
            actual_quads = _store_quad_count(store)
        finally:
            del store
            gc.collect()
        if actual_quads != expected_quads:
            raise RuntimeError(
                f"Existing Oxigraph store has {actual_quads:,} quads; expected {expected_quads:,}"
            )
        return {
            "path": str(store_path),
            "source_rdf_sha256": rdf["sha256"],
            "quad_count": actual_quads,
            "directory_bytes": _directory_size(store_path),
            "pyoxigraph_version": importlib.metadata.version("pyoxigraph"),
            "elapsed_seconds": 0.0,
            "status": "complete",
            "reused": True,
            "created_at": datetime.now(UTC).isoformat(),
        }

    temporary_path = Path(tempfile.mkdtemp(prefix=f".{store_path.name}.building-", dir=store_root))
    started = time.perf_counter()
    try:
        store = Store(str(temporary_path))
        with gzip.open(rdf_path, "rb") as source:
            store.bulk_load(input=source, format=RdfFormat.N_QUADS)
        store.flush()
        actual_quads = _store_quad_count(store)
        if actual_quads != expected_quads:
            raise RuntimeError(
                f"Oxigraph loaded {actual_quads:,} quads; expected {expected_quads:,}"
            )
        store.optimize()
        store.flush()
        del store
        gc.collect()
        directory_bytes = _directory_size(temporary_path)
        temporary_path.replace(store_path)
    except Exception:
        shutil.rmtree(temporary_path, ignore_errors=True)
        raise

    return {
        "path": str(store_path),
        "source_rdf_sha256": rdf["sha256"],
        "quad_count": actual_quads,
        "directory_bytes": directory_bytes,
        "pyoxigraph_version": importlib.metadata.version("pyoxigraph"),
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "status": "complete",
        "reused": False,
        "created_at": datetime.now(UTC).isoformat(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    manifest_path = args.manifest.expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["oxigraph_store"] = _load_store(manifest_path, manifest)
    _atomic_json(manifest_path, manifest)
    report = _write_report(manifest, manifest_path)
    result = manifest["oxigraph_store"]
    print(
        f"Loaded {result['quad_count']:,} quads into {result['path']} "
        f"({result['directory_bytes']:,} bytes, {result['elapsed_seconds']:.1f}s).\n"
        f"Report: {report}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
