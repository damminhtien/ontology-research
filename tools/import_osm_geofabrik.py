"""Download, merge, and import a complete Geofabrik South China Sea region."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_ROOT = Path.home() / "Data" / "ontology-research"
SOURCE_ROOT = "https://download.geofabrik.de/asia"
DATASET_REGION = "South China Sea coastal and connected countries/territories"
PBF_SOURCES = (
    ("china", "China"),
    ("taiwan", "Taiwan"),
    ("sea", "South-East Asia"),
)
SCHEMA = "osm"
MIDDLE_SCHEMA = "osm_middle"
TABLESPACES = {
    "foundry_osm_data": "osm-data",
}
_RETRY_LOCK = threading.Lock()
_NETWORK_RETRIES = 0


def _record_retry() -> None:
    global _NETWORK_RETRIES
    with _RETRY_LOCK:
        _NETWORK_RETRIES += 1


@dataclass(frozen=True)
class Extract:
    """One immutable Geofabrik source extract."""

    slug: str
    label: str
    url: str
    md5: str
    expected_bytes: int
    last_modified: str | None
    snapshot_date: str


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    """Write a JSON manifest atomically outside Git."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _md5(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_url(url: str, *, method: str = "GET", timeout: int = 60) -> tuple[str, Any]:
    request = urllib.request.Request(
        url,
        method=method,
        headers={"User-Agent": "ontology-research/OSM-import (offline dataset loader)"},
    )
    for attempt in range(1, 6):
        try:
            response = urllib.request.urlopen(request, timeout=timeout)
            return response.geturl(), response
        except HTTPError as exc:
            if exc.code not in {408, 429, 500, 502, 503, 504} or attempt == 5:
                raise
            retry_after = exc.headers.get("Retry-After")
            exc.close()
            delay = (
                min(float(retry_after), 30)
                if retry_after and retry_after.isdigit()
                else min(2**attempt, 20)
            )
        except (TimeoutError, URLError):
            if attempt == 5:
                raise
            delay = min(2**attempt, 20)
        _record_retry()
        print(f"Retrying {method} {url} in {delay}s (attempt {attempt}/5)…", flush=True)
        time.sleep(delay)
    raise RuntimeError(f"Unable to retrieve {url}")


def _resolve_extract(slug: str, label: str, snapshot_date: str | None = None) -> Extract:
    latest_url = f"{SOURCE_ROOT}/{slug}/{slug}-latest.osm.pbf"
    if snapshot_date:
        source_url = f"{SOURCE_ROOT}/{slug}/{slug}-{snapshot_date}.osm.pbf"
    else:
        source_url = latest_url
    final_url, response = _read_url(source_url, method="HEAD")
    headers = response.headers
    response.close()
    match = re.search(rf"/{re.escape(slug)}-(\d{{6}})\.osm\.pbf$", final_url)
    if match is None:
        raise RuntimeError(f"Geofabrik did not resolve {slug} to a dated PBF: {final_url}")
    sidecar_url = f"{final_url}.md5"
    if snapshot_date is None:
        sidecar_url = f"{latest_url}.md5"
    elif snapshot_date:
        latest_final_url, latest_response = _read_url(latest_url, method="HEAD")
        latest_response.close()
        if latest_final_url == final_url:
            sidecar_url = f"{latest_url}.md5"
    _, sidecar = _read_url(sidecar_url, timeout=30)
    checksum_text = sidecar.read().decode("ascii", errors="replace")
    sidecar.close()
    if sidecar_url == f"{latest_url}.md5":
        confirmed_url, confirmation = _read_url(latest_url, method="HEAD")
        confirmation.close()
        if confirmed_url != final_url:
            raise RuntimeError(
                f"Geofabrik latest changed while resolving {slug}; retry the download"
            )
    checksum_match = re.search(r"\b([0-9a-fA-F]{32})\b", checksum_text)
    if checksum_match is None:
        raise RuntimeError(f"Geofabrik MD5 sidecar is malformed: {sidecar_url}")
    size = headers.get("Content-Length")
    if not size:
        _, head_response = _read_url(final_url, method="HEAD")
        size = head_response.headers.get("Content-Length")
        head_response.close()
    if not size:
        raise RuntimeError(f"Geofabrik did not publish a content length for {final_url}")
    return Extract(
        slug=slug,
        label=label,
        url=final_url,
        md5=checksum_match.group(1).lower(),
        expected_bytes=int(size),
        last_modified=headers.get("Last-Modified"),
        snapshot_date=match.group(1),
    )


def _download_resumable(url: str, destination: Path) -> None:
    """Download a source file, resuming an interrupted transfer when possible."""
    partial = destination.with_suffix(destination.suffix + ".part")
    destination.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, 6):
        offset = partial.stat().st_size if partial.exists() else 0
        headers = {"User-Agent": "ontology-research/OSM-import"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                append = offset > 0 and response.status == 206
                if offset and not append:
                    offset = 0
                mode = "ab" if append else "wb"
                with partial.open(mode) as output:
                    while block := response.read(4 * 1024 * 1024):
                        output.write(block)
            partial.replace(destination)
            return
        except Exception:
            if attempt == 5:
                raise
            _record_retry()
            time.sleep(min(2**attempt, 20))


def _download_one(extract: Extract, directory: Path) -> dict[str, Any]:
    destination = directory / f"{extract.slug}-{extract.snapshot_date}.osm.pbf"
    if not destination.exists():
        _download_resumable(extract.url, destination)
    size = destination.stat().st_size
    actual_md5 = _md5(destination)
    if size != extract.expected_bytes:
        raise RuntimeError(
            f"{extract.slug}: expected {extract.expected_bytes} bytes, downloaded {size}"
        )
    if actual_md5 != extract.md5:
        raise RuntimeError(f"{extract.slug}: MD5 mismatch for {destination}")
    return {
        **asdict(extract),
        "path": str(destination),
        "actual_bytes": size,
        "md5_verified": True,
        "sha256": _sha256(destination),
    }


def _run_json(command: list[str]) -> dict[str, Any]:
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Expected JSON from {' '.join(command)}") from exc


def _file_info(path: Path) -> dict[str, Any]:
    return _run_json(["osmium", "fileinfo", "--extended", "--json", str(path)])


def _snapshot_key(info: dict[str, Any]) -> tuple[str | None, int | None]:
    metadata = _replication_metadata(info)
    return metadata["timestamp"], metadata["sequence_number"]


def _replication_metadata(info: dict[str, Any]) -> dict[str, Any]:
    header = info.get("header", {})
    options = header.get("option", {})
    timestamp = options.get("osmosis_replication_timestamp") or options.get("timestamp")
    sequence = options.get("osmosis_replication_sequence_number")
    return {
        "base_url": options.get("osmosis_replication_base_url"),
        "timestamp": timestamp,
        "sequence_number": int(sequence) if sequence not in (None, "") else None,
    }


def _source_counts(info: dict[str, Any]) -> dict[str, int]:
    data = info.get("data", {})
    candidates = (data.get("counts"), data.get("count"), data)
    result: dict[str, int] = {}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        for plural, singular in (("nodes", "node"), ("ways", "way"), ("relations", "relation")):
            value = candidate.get(plural, candidate.get(singular))
            if isinstance(value, (int, float, str)) and str(value).isdigit():
                result[plural] = int(value)
        if len(result) == 3:
            return result
    return result


def _source_count_totals(extracts: list[dict[str, Any]]) -> dict[str, int]:
    """Sum primitive counts across the source extracts before overlap removal."""
    return {
        kind: sum(int(entry.get("counts", {}).get(kind, 0)) for entry in extracts)
        for kind in ("nodes", "ways", "relations")
    }


def _manifest_path(root: Path, snapshot_date: str) -> Path:
    return root / snapshot_date / "manifest.json"


def _reuse_manifest(root: Path, snapshot_date: str) -> tuple[dict[str, Any], Path] | None:
    """Reuse previously verified local PBF files for a pinned snapshot."""
    path = _manifest_path(root, snapshot_date)
    if not path.is_file():
        return None
    manifest = json.loads(path.read_text(encoding="utf-8"))
    expected_slugs = {slug for slug, _ in PBF_SOURCES}
    if (
        manifest.get("snapshot_date") != snapshot_date
        or {entry.get("slug") for entry in manifest.get("extracts", [])} != expected_slugs
    ):
        raise RuntimeError(f"Existing manifest does not match the requested extract set: {path}")
    for entry in manifest["extracts"]:
        source_path = Path(entry["path"])
        if not source_path.is_file():
            return None
        if (
            source_path.stat().st_size != entry["actual_bytes"]
            or _md5(source_path) != entry["md5"]
            or _sha256(source_path) != entry["sha256"]
        ):
            raise RuntimeError(f"Previously verified PBF changed on disk: {source_path}")
    print(f"Reusing the verified local PBF snapshot {snapshot_date}.", flush=True)
    return manifest, path


def _download_dataset(
    root: Path, workers: int, snapshot_date: str | None
) -> tuple[dict[str, Any], Path]:
    if snapshot_date and (cached := _reuse_manifest(root, snapshot_date)):
        return cached
    started = time.perf_counter()
    retries_before = _NETWORK_RETRIES
    print("Resolving Geofabrik dated extracts…", flush=True)
    extracts = [_resolve_extract(*source, snapshot_date=snapshot_date) for source in PBF_SOURCES]
    snapshot_dates = {extract.snapshot_date for extract in extracts}
    if len(snapshot_dates) != 1:
        raise RuntimeError(
            "Geofabrik latest extracts do not share one daily snapshot: "
            + ", ".join(f"{item.slug}={item.snapshot_date}" for item in extracts)
        )
    snapshot_date = extracts[0].snapshot_date
    directory = root / snapshot_date / "source"
    print(
        f"Downloading {len(extracts)} extracts "
        f"({sum(e.expected_bytes for e in extracts):,} bytes)…",
        flush=True,
    )
    downloaded: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, 2)) as executor:
        futures = {executor.submit(_download_one, item, directory): item for item in extracts}
        for future in concurrent.futures.as_completed(futures):
            entry = future.result()
            downloaded.append(entry)
            print(
                f"Verified {entry['slug']}: {entry['actual_bytes']:,} bytes, "
                f"sha256={entry['sha256'][:16]}…",
                flush=True,
            )
    downloaded.sort(key=lambda item: item["slug"])
    osmium_version_result = subprocess.run(
        ["osmium", "--version"], capture_output=True, text=True, check=True
    )
    manifest: dict[str, Any] = {
        "manifest_version": 1,
        "dataset_id": f"geofabrik-scs-{snapshot_date}",
        "region": DATASET_REGION,
        "snapshot_date": snapshot_date,
        "created_at": datetime.now(UTC).isoformat(),
        "source_provider": "Geofabrik OpenStreetMap extracts",
        "osmium_version": (osmium_version_result.stdout or osmium_version_result.stderr).strip(),
        "download_seconds": round(time.perf_counter() - started, 3),
        "network_retry_count": _NETWORK_RETRIES - retries_before,
        "license": "OpenStreetMap ODbL 1.0; attribution: © OpenStreetMap contributors",
        "exclusions": [
            "OSM contributor usernames, user IDs, and changeset IDs are not present "
            "in the public extracts."
        ],
        "extracts": downloaded,
    }
    path = _manifest_path(root, snapshot_date)
    _atomic_json(path, manifest)
    return manifest, path


def _check_source_snapshots(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    entries = []
    for extract in manifest["extracts"]:
        info = _file_info(Path(extract["path"]))
        extract["file_info"] = info
        extract["counts"] = _source_counts(info)
        extract["replication"] = _replication_metadata(info)
        entries.append(extract)
    _validate_replication_headers(entries)
    return entries


def _validate_replication_headers(extracts: list[dict[str, Any]]) -> None:
    timestamps = set()
    sequences_by_feed: dict[str, int] = {}
    for extract in extracts:
        replication = extract["replication"]
        timestamp = replication["timestamp"]
        if timestamp is None:
            raise RuntimeError(
                f"{extract['slug']} PBF has no replication timestamp; refusing to merge."
            )
        timestamps.add(timestamp)
        sequence = replication["sequence_number"]
        base_url = replication["base_url"]
        if sequence is not None and base_url:
            previous = sequences_by_feed.setdefault(base_url, sequence)
            if previous != sequence:
                raise RuntimeError(
                    f"PBFs from replication feed {base_url} have different sequence numbers."
                )
    if len(timestamps) != 1:
        raise RuntimeError(
            f"PBF replication timestamps differ; refusing to merge: {sorted(timestamps)}"
        )


def _merge_sources(manifest: dict[str, Any], manifest_path: Path) -> Path:
    root = manifest_path.parent
    pbf_paths = [entry["path"] for entry in manifest["extracts"]]
    output = root / "merged" / f"south-china-sea-{manifest['snapshot_date']}.osm.pbf"
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".part")
    if temporary.exists():
        temporary.unlink()
    command = [
        "osmium",
        "merge",
        "--overwrite",
        "--output-format=pbf",
        "--output",
        str(temporary),
        *pbf_paths,
    ]
    print("Merging source extracts and removing identical overlapping objects…", flush=True)
    subprocess.run(command, check=True)
    temporary.replace(output)
    manifest["merged_pbf"] = {
        "path": str(output),
        "bytes": output.stat().st_size,
        "sha256": _sha256(output),
        "file_info": _file_info(output),
    }
    manifest["merged_counts"] = _source_counts(manifest["merged_pbf"]["file_info"])
    source_counts = _source_count_totals(manifest["extracts"])
    manifest["primitive_merge"] = {
        "source_counts": source_counts,
        "merged_counts": manifest["merged_counts"],
        "duplicates_removed": {
            kind: source_counts[kind] - manifest["merged_counts"].get(kind, 0)
            for kind in source_counts
        },
        "unique_key": ["osm_type", "osm_id"],
        "status": "complete",
    }
    _atomic_json(manifest_path, manifest)
    return output


def _database_environment(database_url: str) -> tuple[dict[str, str], str]:
    parts = conninfo_to_dict(database_url)
    env = os.environ.copy()
    mapping = {
        "host": "PGHOST",
        "port": "PGPORT",
        "dbname": "PGDATABASE",
        "user": "PGUSER",
        "password": "PGPASSWORD",
        "passfile": "PGPASSFILE",
        "sslmode": "PGSSLMODE",
        "service": "PGSERVICE",
    }
    for key, variable in mapping.items():
        if parts.get(key):
            env[variable] = parts[key]
    dbname = parts.get("dbname") or env.get("PGDATABASE") or "ontology_research"
    return env, dbname


def _database_stats(
    connection: psycopg.Connection[Any], schema: str = SCHEMA, middle_schema: str = MIDDLE_SCHEMA
) -> dict[str, Any]:
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("""SELECT osm_type, count(*)::bigint, count(geom)::bigint,
                      count(*) FILTER (WHERE geom IS NOT NULL AND NOT ST_IsValid(geom))::bigint,
                      count(*) FILTER (WHERE tags <> '{{}}'::jsonb)::bigint
                 FROM {}.features GROUP BY osm_type ORDER BY osm_type""").format(
                sql.Identifier(schema)
            )
        )
        rows = cursor.fetchall()
        cursor.execute("SELECT pg_database_size(current_database())::bigint")
        database_bytes = cursor.fetchone()[0]
        cursor.execute(
            """SELECT COALESCE(sum(pg_total_relation_size(c.oid)), 0)::bigint
                 FROM pg_class c
                 JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname IN (%s, %s) AND c.relkind IN ('r', 'm')""",
            (schema, middle_schema),
        )
        imported_schema_bytes = cursor.fetchone()[0]
        cursor.execute(
            sql.SQL("SELECT ST_Extent(geom)::text FROM {}.features WHERE geom IS NOT NULL").format(
                sql.Identifier(schema)
            )
        )
        extent = cursor.fetchone()[0]
        cursor.execute("SELECT PostGIS_Full_Version()")
        postgis_version = cursor.fetchone()[0]
    counts = {"N": 0, "W": 0, "R": 0}
    geometry_counts = {"N": 0, "W": 0, "R": 0}
    invalid_geometry_counts = {"N": 0, "W": 0, "R": 0}
    tagged_object_counts = {"N": 0, "W": 0, "R": 0}
    for osm_type, count, geometries, invalid, tagged in rows:
        counts[osm_type] = count
        geometry_counts[osm_type] = geometries
        invalid_geometry_counts[osm_type] = invalid
        tagged_object_counts[osm_type] = tagged
    return {
        "object_counts": {"nodes": counts["N"], "ways": counts["W"], "relations": counts["R"]},
        "geometry_counts": geometry_counts,
        "invalid_geometry_counts": invalid_geometry_counts,
        "tagged_object_counts": {
            "nodes": tagged_object_counts["N"],
            "ways": tagged_object_counts["W"],
            "relations": tagged_object_counts["R"],
        },
        "extent": extent,
        "database_bytes": database_bytes,
        "imported_schema_bytes": imported_schema_bytes,
        "postgis_version": postgis_version,
    }


def _ensure_tablespaces(connection: psycopg.Connection[Any], data_root: Path) -> dict[str, str]:
    """Create or verify tablespaces that keep the OSM import under the data root."""
    tablespace_paths = {
        name: (data_root / "postgres" / "tablespaces" / directory).resolve()
        for name, directory in TABLESPACES.items()
    }
    with connection.cursor() as cursor:
        for name, path in tablespace_paths.items():
            path.mkdir(parents=True, exist_ok=True)
            cursor.execute(
                "SELECT pg_tablespace_location(oid) FROM pg_tablespace WHERE spcname = %s",
                (name,),
            )
            row = cursor.fetchone()
            if row is None:
                cursor.execute(
                    sql.SQL("CREATE TABLESPACE {} LOCATION {}").format(
                        sql.Identifier(name), sql.Literal(str(path))
                    )
                )
            elif Path(row[0]).resolve() != path:
                raise RuntimeError(f"Tablespace {name} already points to {row[0]}, expected {path}")
    return {name: str(path) for name, path in tablespace_paths.items()}


def _prepare_serving_compatibility(cursor: Any, stage: str) -> None:
    """Recreate supported serving views and copy existing schema/table privileges.

    External database views are bound by OID and cannot follow a schema rename.
    Refuse publication when such dependencies or unknown OSM views exist.
    """
    cursor.execute(
        """SELECT v.relname FROM pg_class v JOIN pg_namespace n ON n.oid = v.relnamespace
             WHERE n.nspname = 'osm' AND v.relkind IN ('v', 'm')"""
    )
    views = {row[0] for row in cursor.fetchall()}
    unsupported = views - {"ontology_features", "geoserver_features", "geoserver_overview"}
    if unsupported:
        raise RuntimeError(f"Unsupported OSM serving views: {sorted(unsupported)}")
    cursor.execute(
        """SELECT DISTINCT nv.nspname, v.relname
             FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid
             JOIN pg_class v ON v.oid = r.ev_class
             JOIN pg_namespace nv ON nv.oid = v.relnamespace
             JOIN pg_class old ON old.oid = d.refobjid
             JOIN pg_namespace no ON no.oid = old.relnamespace
            WHERE no.nspname = 'osm' AND nv.nspname <> 'osm'
              AND v.relkind IN ('v', 'm')"""
    )
    dependencies = cursor.fetchall()
    if dependencies:
        raise RuntimeError(f"External views depend on active OSM tables: {dependencies}")
    cursor.execute(
        """SELECT n.nspname, c.relname, k.conname
             FROM pg_constraint k JOIN pg_class target ON target.oid = k.confrelid
             JOIN pg_namespace target_ns ON target_ns.oid = target.relnamespace
             JOIN pg_class c ON c.oid = k.conrelid
             JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE k.contype = 'f' AND target_ns.nspname = 'osm' AND n.nspname <> 'osm'"""
    )
    foreign_keys = cursor.fetchall()
    if foreign_keys:
        raise RuntimeError(f"External foreign keys depend on active OSM tables: {foreign_keys}")
    if "geoserver_features" in views:
        cursor.execute(
            sql.SQL("""CREATE VIEW {}.geoserver_features AS
                SELECT osm_type, osm_id, feature_iri, class_iri, version, osm_timestamp,
                       tags::text AS tags_json, node_refs::text AS node_refs_json,
                       members::text AS members_json, geom, source_iri, dataset_id
                  FROM {}.ontology_features""").format(sql.Identifier(stage), sql.Identifier(stage))
        )
    if "geoserver_overview" in views:
        from manage_geoserver import OVERVIEW_FEATURES_VIEW_SQL

        definition = OVERVIEW_FEATURES_VIEW_SQL.replace(
            "osm.ontology_features", "ontology_features"
        )
        cursor.execute(sql.SQL("SET LOCAL search_path TO {}, public").format(sql.Identifier(stage)))
        cursor.execute(
            sql.SQL("CREATE VIEW {}.geoserver_overview AS ").format(sql.Identifier(stage))
            + sql.SQL(definition)
        )
    cursor.execute(
        """SELECT COALESCE(r.rolname, 'PUBLIC'), a.privilege_type, a.is_grantable
             FROM pg_namespace n CROSS JOIN LATERAL
                  aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) a
             LEFT JOIN pg_roles r ON r.oid = a.grantee WHERE n.nspname = 'osm'"""
    )
    for grantee, privilege, grantable in cursor.fetchall():
        role = sql.SQL("PUBLIC") if grantee == "PUBLIC" else sql.Identifier(grantee)
        cursor.execute(
            sql.SQL("GRANT {} ON SCHEMA {} TO {}{}").format(
                sql.SQL(privilege),
                sql.Identifier(stage),
                role,
                sql.SQL(" WITH GRANT OPTION") if grantable else sql.SQL(""),
            )
        )
    cursor.execute(
        """SELECT c.relname, COALESCE(r.rolname, 'PUBLIC'), a.privilege_type, a.is_grantable
             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             CROSS JOIN LATERAL aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner))) a
             LEFT JOIN pg_roles r ON r.oid = a.grantee
            WHERE n.nspname = 'osm' AND c.relkind IN ('r', 'p', 'v', 'm')"""
    )
    for name, grantee, privilege, grantable in cursor.fetchall():
        role = sql.SQL("PUBLIC") if grantee == "PUBLIC" else sql.Identifier(grantee)
        cursor.execute(
            sql.SQL("GRANT {} ON TABLE {}.{} TO {}{}").format(
                sql.SQL(privilege),
                sql.Identifier(stage),
                sql.Identifier(name),
                role,
                sql.SQL(" WITH GRANT OPTION") if grantable else sql.SQL(""),
            )
        )


def _publish_staging(
    database_url: str, stage: str, stage_middle: str, replace_existing: bool
) -> list[str]:
    """Atomically publish both schemas and retain the previous snapshot."""
    suffix = stage.removeprefix("osm_stage_")
    previous = []
    with psycopg.connect(database_url) as connection, connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '10s'")
        cursor.execute("SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = %s)", (SCHEMA,))
        if cursor.fetchone()[0]:
            if not replace_existing:
                raise RuntimeError(f"Schema {SCHEMA} already exists")
            _prepare_serving_compatibility(cursor, stage)
        for active, staged, old in (
            (SCHEMA, stage, f"osm_previous_{suffix}"),
            (MIDDLE_SCHEMA, stage_middle, f"osm_middle_previous_{suffix}"),
        ):
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = %s)", (active,)
            )
            if cursor.fetchone()[0]:
                if not replace_existing:
                    raise RuntimeError(f"Schema {active} already exists")
                cursor.execute(
                    sql.SQL("ALTER SCHEMA {} RENAME TO {}").format(
                        sql.Identifier(active), sql.Identifier(old)
                    )
                )
                previous.append(old)
            cursor.execute(
                sql.SQL("ALTER SCHEMA {} RENAME TO {}").format(
                    sql.Identifier(staged), sql.Identifier(active)
                )
            )
    return previous


def _import_database(
    manifest: dict[str, Any],
    manifest_path: Path,
    database_url: str,
    data_root: Path,
    cache_mb: int,
    replace_existing: bool,
) -> dict[str, Any]:
    """Validate and stage a snapshot before publishing it under an import lock."""
    merged = Path(manifest["merged_pbf"]["path"])
    if _sha256(merged) != manifest["merged_pbf"]["sha256"]:
        raise RuntimeError("Merged PBF checksum mismatch")
    token = uuid.uuid4().hex[:12]
    stage, stage_middle = f"osm_stage_{token}", f"osm_middle_stage_{token}"
    with psycopg.connect(database_url, autocommit=True) as lock:
        if not lock.execute("SELECT pg_try_advisory_lock(628041902118)").fetchone()[0]:
            raise RuntimeError("Another OSM snapshot import is already running")
        try:
            return _import_database_locked(
                manifest,
                manifest_path,
                database_url,
                data_root,
                cache_mb,
                replace_existing,
                stage,
                stage_middle,
            )
        finally:
            lock.execute("SELECT pg_advisory_unlock(628041902118)")


def _import_database_locked(
    manifest: dict[str, Any],
    manifest_path: Path,
    database_url: str,
    data_root: Path,
    cache_mb: int,
    replace_existing: bool,
    stage: str,
    stage_middle: str,
) -> dict[str, Any]:
    env, dbname = _database_environment(database_url)
    env["PGOPTIONS"] = (
        f"{env.get('PGOPTIONS', '')} -c default_tablespace=foundry_osm_data "
        "-c temp_tablespaces=foundry_osm_data"
    ).strip()
    merged = Path(manifest["merged_pbf"]["path"])
    with psycopg.connect(database_url, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = %s)",
                (SCHEMA,),
            )
            schema_exists = cursor.fetchone()[0]
            if schema_exists and not replace_existing:
                raise RuntimeError(
                    "The osm schema already exists. Use --replace-existing to rebuild "
                    "this OSM schema."
                )
        tablespace_paths = _ensure_tablespaces(connection, data_root)
        with connection.cursor() as cursor:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS postgis")
            cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
            cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(stage)))
            cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(stage_middle)))
            cursor.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(stage)))
            cursor.execute(
                """CREATE TABLE dataset (
                       dataset_id text PRIMARY KEY,
                       region text NOT NULL,
                       snapshot_date date NOT NULL,
                       source_manifest jsonb NOT NULL,
                       merged_pbf_sha256 text NOT NULL,
                       status text NOT NULL,
                       imported_at timestamptz,
                       import_seconds double precision,
                       object_counts jsonb,
                       geometry_counts jsonb,
                       invalid_geometry_counts jsonb,
                       extent text,
                       database_bytes bigint,
                       postgis_version text,
                       osm2pgsql_version text
                   )"""
            )
            cursor.execute(
                """CREATE TABLE source_extract (
                       dataset_id text NOT NULL REFERENCES dataset(dataset_id),
                       slug text NOT NULL,
                       label text NOT NULL,
                       source_url text NOT NULL,
                       source_snapshot text NOT NULL,
                       source_md5 text NOT NULL,
                       source_sha256 text NOT NULL,
                       byte_size bigint NOT NULL,
                       PRIMARY KEY (dataset_id, slug)
                   )"""
            )
            cursor.execute(
                """INSERT INTO dataset
                   (dataset_id, region, snapshot_date, source_manifest, merged_pbf_sha256, status)
                   VALUES (%s, %s, %s, %s, %s, 'loading')""",
                (
                    manifest["dataset_id"],
                    manifest["region"],
                    f"20{manifest['snapshot_date'][:2]}-{manifest['snapshot_date'][2:4]}-{manifest['snapshot_date'][4:6]}",
                    json.dumps(manifest),
                    manifest["merged_pbf"]["sha256"],
                ),
            )
            for entry in manifest["extracts"]:
                cursor.execute(
                    """INSERT INTO source_extract
                       (dataset_id, slug, label, source_url, source_snapshot, source_md5,
                        source_sha256, byte_size)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        manifest["dataset_id"],
                        entry["slug"],
                        entry["label"],
                        entry["url"],
                        entry["snapshot_date"],
                        entry["md5"],
                        entry["sha256"],
                        entry["actual_bytes"],
                    ),
                )

    version_result = subprocess.run(
        ["osm2pgsql", "--version"], capture_output=True, text=True, check=True
    )
    osm2pgsql_version = (version_result.stdout or version_result.stderr).strip()
    flat_nodes = manifest_path.parent / f"{stage}-flat-nodes.bin"
    command = [
        "osm2pgsql",
        "--create",
        "--slim",
        "--flat-nodes",
        str(flat_nodes),
        "--cache",
        str(cache_mb),
        "--number-processes",
        "8",
        "--output",
        "flex",
        "--style",
        str(REPO_ROOT / "tools" / "osm2pgsql_full.lua"),
        "--schema",
        stage,
        "--middle-schema",
        stage_middle,
        "--database",
        dbname,
        str(merged),
    ]
    started = time.perf_counter()
    osm2pgsql_log = manifest_path.parent / "osm2pgsql.log"
    manifest["osm2pgsql_log"] = str(osm2pgsql_log)
    _atomic_json(manifest_path, manifest)
    print(
        f"Importing {merged.stat().st_size:,} bytes into staging schema {stage} "
        f"with osm2pgsql cache {cache_mb} MiB; output log: {osm2pgsql_log}…",
        flush=True,
    )
    try:
        with osm2pgsql_log.open("w", encoding="utf-8") as log_file:
            subprocess.run(
                command,
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                check=True,
            )
    except Exception:
        with psycopg.connect(database_url, autocommit=True) as connection:
            connection.execute(
                sql.SQL("UPDATE {}.dataset SET status = 'failed' WHERE dataset_id = %s").format(
                    sql.Identifier(stage)
                ),
                (manifest["dataset_id"],),
            )
        raise
    import_seconds = round(time.perf_counter() - started, 3)
    with (
        psycopg.connect(database_url, autocommit=True) as connection,
        connection.cursor() as cursor,
    ):
        cursor.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(stage)))
        cursor.execute(
            "CREATE INDEX osm_features_geometry_gist ON features "
            "USING gist (geom) TABLESPACE foundry_osm_data"
        )
        cursor.execute(
            "CREATE UNIQUE INDEX osm_features_type_id ON features "
            "(osm_type, osm_id) TABLESPACE foundry_osm_data"
        )
        cursor.execute(
            "CREATE INDEX osm_features_tags_gin ON features "
            "USING gin (tags jsonb_path_ops) TABLESPACE foundry_osm_data"
        )
        cursor.execute(
            "CREATE INDEX osm_features_name_trgm ON features "
            "USING gin ((tags ->> 'name') gin_trgm_ops) TABLESPACE foundry_osm_data"
        )
        cursor.execute(
            "CREATE INDEX osm_features_name_key ON features "
            "((lower(regexp_replace(coalesce(tags->>'name', ''), "
            "'[^[:alnum:]]+', ' ', 'g')))) "
            "WHERE tags ? 'name'"
        )
        cursor.execute("ANALYZE features")
        cursor.execute(
            """CREATE VIEW ontology_features AS
                   SELECT f.osm_type, f.osm_id,
                          CASE f.osm_type
                            WHEN 'N' THEN 'https://www.openstreetmap.org/node/' || f.osm_id
                            WHEN 'W' THEN 'https://www.openstreetmap.org/way/' || abs(f.osm_id)
                            WHEN 'R' THEN 'https://www.openstreetmap.org/relation/' || abs(f.osm_id)
                          END AS feature_iri,
                          CASE f.osm_type
                            WHEN 'N' THEN 'https://damminhtien.github.io/ontology-research/ontology/domain/openstreetmap#Node'
                            WHEN 'W' THEN 'https://damminhtien.github.io/ontology-research/ontology/domain/openstreetmap#Way'
                            WHEN 'R' THEN 'https://damminhtien.github.io/ontology-research/ontology/domain/openstreetmap#Relation'
                          END AS class_iri,
                          f.version, f.osm_timestamp, f.tags, f.node_refs, f.members, f.geom,
                          'urn:osm:source:' || d.dataset_id AS source_iri,
                          d.dataset_id
                     FROM features f
                     CROSS JOIN dataset d
                    WHERE d.status = 'complete'"""
        )
        stats = _database_stats(connection, stage, stage_middle)
        expected = manifest.get("merged_counts", {})
        actual = {
            "nodes": stats["object_counts"]["nodes"],
            "ways": stats["object_counts"]["ways"],
            "relations": stats["object_counts"]["relations"],
        }
        if any(expected.get(kind) != count for kind, count in actual.items()):
            cursor.execute(
                "UPDATE dataset SET status = 'failed' WHERE dataset_id = %s",
                (manifest["dataset_id"],),
            )
            raise RuntimeError(f"Full-import count mismatch: PBF={expected}, PostgreSQL={actual}")
        if sum(stats["invalid_geometry_counts"].values()):
            raise RuntimeError("Staging snapshot contains invalid geometries")
        if _sha256(merged) != manifest["merged_pbf"]["sha256"]:
            raise RuntimeError("Merged PBF checksum changed during import")
        cursor.execute(
            """UPDATE dataset SET status = 'complete', imported_at = now(),
                       import_seconds = %s, object_counts = %s, geometry_counts = %s,
                       invalid_geometry_counts = %s, extent = %s, database_bytes = %s,
                       postgis_version = %s, osm2pgsql_version = %s
                   WHERE dataset_id = %s""",
            (
                import_seconds,
                json.dumps(stats["object_counts"]),
                json.dumps(stats["geometry_counts"]),
                json.dumps(stats["invalid_geometry_counts"]),
                stats["extent"],
                stats["database_bytes"],
                stats["postgis_version"],
                osm2pgsql_version,
                manifest["dataset_id"],
            ),
        )
    previous = _publish_staging(database_url, stage, stage_middle, replace_existing)
    manifest["database_import"] = {
        **stats,
        "schema": SCHEMA,
        "middle_schema": MIDDLE_SCHEMA,
        "previous_schemas": previous,
        "database_name": dbname,
        "tablespace_paths": tablespace_paths,
        "import_seconds": import_seconds,
        "osm2pgsql_version": osm2pgsql_version,
        "flat_nodes_path": str(flat_nodes),
        "status": "complete",
    }
    return manifest["database_import"]


def _write_report(manifest: dict[str, Any], manifest_path: Path) -> Path:
    report_path = manifest_path.parent / "report.md"
    lines = [
        f"# Geofabrik OpenStreetMap import: {manifest['dataset_id']}",
        "",
        f"- Scope: {manifest['region']}.",
        f"- Snapshot date: 20{manifest['snapshot_date'][:2]}-"
        f"{manifest['snapshot_date'][2:4]}-{manifest['snapshot_date'][4:6]}.",
        f"- Dataset status: {manifest.get('database_import', {}).get('status', 'downloaded')}.",
        "- Attribution: © OpenStreetMap contributors; data available under ODbL 1.0.",
        "- Public Geofabrik extracts omit contributor usernames, user IDs, and changeset IDs.",
        f"- Download/verification: {manifest.get('download_seconds', 0):.1f}s; "
        f"network retries: {manifest.get('network_retry_count', 0)}.",
        "",
        "## Source extracts",
        "",
        "| Extract | Bytes | Last modified | Replication feed | Feed sequence"
        " | MD5 verified | SHA-256 | Source |",
        "|---|---:|---:|---|---:|---|---|---|",
    ]
    for entry in manifest["extracts"]:
        lines.append(
            f"| {entry['label']} | {entry['actual_bytes']:,} | {entry['last_modified']} | "
            f"{entry.get('replication', {}).get('base_url', 'n/a')} | "
            f"{entry.get('replication', {}).get('sequence_number', 'n/a')} | yes | "
            f"`{entry['sha256']}` | "
            f"[Geofabrik]({entry['url']}) |"
        )
    merged = manifest.get("merged_pbf")
    if merged:
        lines.extend(
            [
                "",
                "## Merged PBF",
                "",
                f"- Bytes: {merged['bytes']:,}.",
                f"- SHA-256: `{merged['sha256']}`.",
                f"- Path: `{merged['path']}`.",
                f"- osmium-tool: `{manifest['osmium_version']}`.",
                f"- Replication timestamp: "
                f"`{manifest['extracts'][0]['replication']['timestamp']}`.",
                "- All extracts must have the same replication timestamp. Sequence numbers "
                "are feed-local and checked only within the same feed; `osmium merge` "
                "emits duplicate objects once.",
            ]
        )
    primitive_merge = manifest.get("primitive_merge")
    if primitive_merge:
        source_counts = primitive_merge["source_counts"]
        merged_counts = primitive_merge["merged_counts"]
        removed = primitive_merge["duplicates_removed"]
        lines.extend(
            [
                "",
                "## Primitive overlap audit",
                "",
                "- Unique source key: `(" + ", ".join(primitive_merge["unique_key"]) + ")`.",
                f"- Source totals: {sum(source_counts.values()):,} objects "
                f"({source_counts['nodes']:,} nodes, {source_counts['ways']:,} ways, "
                f"{source_counts['relations']:,} relations).",
                f"- Merged totals: {sum(merged_counts.values()):,} objects "
                f"({merged_counts['nodes']:,} nodes, {merged_counts['ways']:,} ways, "
                f"{merged_counts['relations']:,} relations).",
                f"- Identical overlap objects removed: {sum(removed.values()):,} "
                f"({removed['nodes']:,} nodes, {removed['ways']:,} ways, "
                f"{removed['relations']:,} relations).",
            ]
        )
    imported = manifest.get("database_import")
    if imported:
        counts = imported["object_counts"]
        geometries = imported["geometry_counts"]
        invalid = imported["invalid_geometry_counts"]
        tagged = imported["tagged_object_counts"]
        osm2pgsql_log = manifest.get("osm2pgsql_log") or "not recorded"
        lines.extend(
            [
                "",
                "## PostgreSQL and ontology projection",
                "",
                f"- PostgreSQL: `{imported['database_name']}.{imported['schema']}`.",
                f"- PostgreSQL tablespace: `{imported['tablespace_paths']['foundry_osm_data']}`.",
                f"- osm2pgsql output log: `{osm2pgsql_log}`.",
                f"- Full primitives: {sum(counts.values()):,} total; "
                f"{counts['nodes']:,} nodes, {counts['ways']:,} ways, "
                f"{counts['relations']:,} relations.",
                f"- Tagged primitives: {sum(tagged.values()):,}; "
                f"{tagged['nodes']:,} nodes, {tagged['ways']:,} ways, "
                f"{tagged['relations']:,} relations.",
                f"- Geometries: {sum(geometries.values()):,}; "
                f"invalid geometries: {sum(invalid.values()):,}.",
                f"- OSM and middle schema size: {imported['imported_schema_bytes']:,} bytes.",
                f"- Full PostgreSQL database size: {imported['database_bytes']:,} bytes.",
                f"- Initial import attempt: {imported['import_seconds']:,.1f} seconds.",
                f"- PostGIS: `{imported['postgis_version']}`.",
                f"- osm2pgsql: `{imported['osm2pgsql_version']}`.",
                f"- Geometry extent: `{imported['extent']}`.",
                "- `osm.ontology_features` provides stable OSM IRIs, ontology classes, "
                "source links, tag/reference payloads, and available geometry.",
                "- OSM map features remain source records. Identity links require "
                "explicit evidence.",
            ]
        )
        if imported.get("recovered_after_client_disconnect"):
            lines.append(f"- Recovery: {manifest['recovery_note']}")
            recovery_seconds = float(imported.get("recovery_seconds", 0))
            index_seconds = float(imported.get("index_build_seconds", 0))
            lines.extend(
                [
                    f"- Recovery and validation processing: {recovery_seconds:,.1f} seconds; "
                    f"index creation: {index_seconds:,.1f} seconds.",
                    f"- Combined import and recovery processing: "
                    f"{imported['import_seconds'] + recovery_seconds:,.1f} seconds, "
                    "excluding time between the disconnected attempt and recovery.",
                ]
            )
            created_at = manifest.get("created_at")
            verified_at = imported.get("verified_at")
            if created_at and verified_at:
                elapsed = (
                    datetime.fromisoformat(verified_at) - datetime.fromisoformat(created_at)
                ).total_seconds()
                lines.append(
                    f"- Elapsed from dataset preparation start to database verification: "
                    f"{elapsed:,.1f} seconds."
                )
    rdf_export = manifest.get("rdf_export")
    if rdf_export:
        lines.extend(
            [
                "",
                "## RDF dataset",
                "",
                f"- N-Quads: `{rdf_export['path']}`.",
                f"- Quads: {rdf_export['quad_count']:,}.",
                f"- Local ontology TBox quads: {rdf_export['ontology_quad_count']:,} "
                f"({', '.join(rdf_export['ontology_modules'])}).",
                f"- Canonical OSM locations: {rdf_export.get('geo_entity_count', 0):,}; "
                f"feature links: {rdf_export.get('geo_link_count', 0):,}.",
                f"- Compressed bytes: {rdf_export['bytes']:,}.",
                f"- SHA-256: `{rdf_export['sha256']}`.",
            ]
        )
    osm_dedup = manifest.get("osm_dedup")
    if osm_dedup:
        lines.extend(
            [
                "",
                "## Canonical OSM geo-entity projection",
                "",
                f"- Algorithm: `{osm_dedup['algorithm_version']}`.",
                f"- Named features considered: {osm_dedup['feature_count']:,}.",
                f"- Candidate pairs: {osm_dedup['candidate_pair_count']:,}; "
                f"automatic pairs: {osm_dedup['auto_pair_count']:,}; "
                f"review pairs: {osm_dedup['review_pair_count']:,}.",
                f"- Canonical locations: {osm_dedup['canonical_entity_count']:,}; "
                f"feature links: {osm_dedup['linked_feature_count']:,}.",
                f"- Report: `{osm_dedup['report_path']}`.",
            ]
        )
    oxigraph = manifest.get("oxigraph_store")
    if oxigraph:
        lines.extend(
            [
                "",
                "## Persistent RDF store",
                "",
                f"- Oxigraph store: `{oxigraph['path']}`.",
                f"- Quads verified after load: {oxigraph['quad_count']:,}.",
                f"- Store size: {oxigraph['directory_bytes']:,} bytes.",
                f"- pyoxigraph: `{oxigraph['pyoxigraph_version']}`.",
                f"- Load/optimize duration: {oxigraph['elapsed_seconds']:.1f} seconds.",
            ]
        )
    oxigraph_assessment = manifest.get("oxigraph_assessment")
    if oxigraph_assessment:
        lines.extend(
            [
                "",
                "## Oxigraph capacity assessment",
                "",
                f"- pyoxigraph: `{oxigraph_assessment['pyoxigraph_version']}`.",
                f"- Stratified sample: {oxigraph_assessment['sample_features']:,} features, "
                f"{oxigraph_assessment['sample_quads']:,} quads, and "
                f"{oxigraph_assessment['sample_store_bytes']:,} optimized store bytes.",
                f"- Estimated compressed RDF output: "
                f"{oxigraph_assessment['estimated_full_rdf_bytes']:,} bytes "
                f"({oxigraph_assessment['estimated_full_rdf_bytes'] / 1024**3:.1f} GiB).",
                f"- Estimated full store size: "
                f"{oxigraph_assessment['estimated_full_store_bytes']:,} bytes "
                f"({oxigraph_assessment['estimated_full_store_bytes'] / 1024**3:.1f} GiB) "
                f"for {oxigraph_assessment['estimated_full_quads']:,} quads.",
                f"- Free space when assessed: "
                f"{oxigraph_assessment['available_bytes_at_assessment']:,} bytes "
                f"({oxigraph_assessment['available_bytes_at_assessment'] / 1024**3:.1f} GiB).",
                f"- Estimated shortfall: "
                f"{oxigraph_assessment['estimated_store_shortfall_bytes']:,} bytes before "
                "reserving operating headroom.",
                f"- Decision: {oxigraph_assessment['decision']}.",
                f"- Estimate method and limits: {oxigraph_assessment['method']}.",
            ]
        )
    oxigraph_command = f"make osm-oxigraph-load OSM_MANIFEST='{manifest_path}'"
    if (
        oxigraph_assessment
        and not manifest.get("oxigraph_store")
        and "deferred" in oxigraph_assessment["decision"].lower()
    ):
        oxigraph_command = "# Oxigraph load deferred by capacity assessment above."
    lines.extend(
        [
            "",
            "## Reproduction",
            "",
            "```bash",
            ".venv/bin/python tools/import_osm_geofabrik.py "
            f"--snapshot-date {manifest['snapshot_date']} --replace-existing",
            f"make osm-dedup OSM_MANIFEST='{manifest_path}' OSM_DEDUP_ARGS='--apply'",
            f".venv/bin/python tools/export_osm_rdf.py --manifest '{manifest_path}'",
            oxigraph_command,
            "```",
            "",
            "Source PBFs, merged PBF, PostgreSQL bulk data, RDF output, and the "
            "manifest are stored outside Git under the configured data root.",
            "",
        ]
    )
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-root",
        type=Path,
        default=Path(os.environ.get("FOUNDRY_DATA_ROOT", str(DEFAULT_DATA_ROOT))),
        help="Foundry data root outside the repository.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Defaults to FOUNDRY_DATABASE_URL or the local database.",
    )
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--cache-mb", type=int, default=12_000)
    parser.add_argument("--snapshot-date", help="Require a Geofabrik YYMMDD snapshot.")
    parser.add_argument("--download-only", action="store_true")
    parser.add_argument("--merge-only", action="store_true")
    parser.add_argument(
        "--replace-existing",
        action="store_true",
        help="Stage and validate before atomically replacing active schemas.",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.workers < 1 or args.cache_mb < 512:
        raise SystemExit("--workers must be positive and --cache-mb must be at least 512")
    root = args.data_root.expanduser().resolve() / "data" / "osm" / "geofabrik"
    manifest, manifest_path = _download_dataset(root, args.workers, args.snapshot_date)
    if args.snapshot_date and manifest["snapshot_date"] != args.snapshot_date:
        raise SystemExit(
            f"Resolved Geofabrik snapshot {manifest['snapshot_date']} does not match "
            f"requested {args.snapshot_date}"
        )
    _check_source_snapshots(manifest)
    _atomic_json(manifest_path, manifest)
    if args.download_only:
        _atomic_json(manifest_path, manifest)
        report = _write_report(manifest, manifest_path)
        print(f"Downloaded and verified source files. Report: {report}")
        return 0
    merged_path = _merge_sources(manifest, manifest_path)
    if args.merge_only:
        report = _write_report(manifest, manifest_path)
        print(f"Merged PBF: {merged_path}\nReport: {report}")
        return 0
    database_url = args.database_url or os.environ.get(
        "FOUNDRY_DATABASE_URL", "postgresql:///ontology_research"
    )
    _import_database(
        manifest,
        manifest_path,
        database_url,
        args.data_root.expanduser().resolve(),
        args.cache_mb,
        args.replace_existing,
    )
    _atomic_json(manifest_path, manifest)
    report = _write_report(manifest, manifest_path)
    print(f"Full OSM import completed. Report: {report}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, subprocess.CalledProcessError, psycopg.Error) as exc:
        print(f"OSM import failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
