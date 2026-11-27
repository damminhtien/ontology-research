"""Typed reference lane for external reference data (architecture §4.6).

Wikidata/Wikipedia are *reference data* — multi-version, frequently changing —
never operational facts. The lane stores versioned, typed Parquet snapshots
under ``<root>/wikidata/{class_qid}/`` (default root
``~/Data/ontology-research/data/reference``,
overridable via ``FOUNDRY_REFERENCE_ROOT``):

    wikidata/{class_qid}/snap-{ts}-{id}/part-00000.parquet
    wikidata/{class_qid}/manifest.json

Invariants:

- **Manifest-authoritative**: readers only ever touch files registered in the
  manifest, so a half-written or orphaned snapshot is invisible to queries
  (same discipline as the event lake, ADR-0002).
- **Atomic publication**: a snapshot becomes visible only when its manifest
  entry lands; the manifest itself is written to a temp file and renamed.
- **Never a source of truth**: the lane can be rebuilt independently from the
  upstream endpoint; ingestion reads it as one source among others, and facts
  still pass identity + SHACL gates into the event log.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import tempfile
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from foundry.paths import reference_path
from foundry.provenance import normalize_source_id, stable_source_record_key
from foundry.reference_contracts import (
    ReferenceAssertion,
    ReferenceConcept,
    ReferenceEntity,
    ReferenceIdentifier,
    ReferenceLabel,
    ReferenceQualifier,
    ReferenceRelation,
    arrow_schemas,
)
from foundry.versioning import contract_version

REFERENCE_SCHEMA_VERSION = contract_version("reference_lane")
LEGACY_REFERENCE_SCHEMA_VERSION = REFERENCE_SCHEMA_VERSION - 1
MANIFEST_NAME = "manifest.json"
PART_NAME = "part-00000.parquet"
WIKIDATA_SOURCE_ID = normalize_source_id("wikidata")
WIKIDATA_LICENSE_ID = "CC0-1.0"
WIKIDATA_LICENSE_URL = "https://creativecommons.org/publicdomain/zero/1.0/"


class ReferenceError(RuntimeError):
    """Raised when the reference lane is missing, corrupt or inconsistent."""


@dataclass(frozen=True)
class ReferenceRecord:
    """One typed lane row: a normalized external reference entity.

    Attributes:
        qid: External identifier (e.g. Wikidata ``Q43229``).
        name_vi: Vietnamese label (may be empty).
        name_en: English label (may be empty).
        type_qids: External class ids the row declared.
        class_qid: The queried root class this row was fetched under.
        fetched_at: ISO-8601 UTC instant of the snapshot fetch.
        source_record_key: Stable key derived from the source ID and QID.
        source_id, source_version, license_id, license_url: Source metadata.
    """

    qid: str
    name_vi: str
    name_en: str
    type_qids: tuple[str, ...]
    class_qid: str
    fetched_at: str
    source_record_key: str = ""
    source_id: str = "wikidata"
    source_version: str = "wikidata-live-query"
    license_id: str = WIKIDATA_LICENSE_ID
    license_url: str = WIKIDATA_LICENSE_URL

    def __post_init__(self) -> None:
        """Normalize stable source metadata for legacy Wikidata records."""
        source_id = normalize_source_id(self.source_id)
        object.__setattr__(self, "source_id", source_id)
        for field in ("qid", "class_qid", "fetched_at", "source_version", "license_id"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a non-empty string")
            object.__setattr__(self, field, value.strip())
        key = self.source_record_key or stable_source_record_key(source_id, self.qid)
        if not isinstance(key, str) or not key.strip():
            raise ValueError("source_record_key must be a non-empty string")
        object.__setattr__(self, "source_record_key", key.strip())
        if not isinstance(self.license_url, str) or not urlparse(self.license_url).scheme:
            raise ValueError("license_url must be an absolute IRI")
        object.__setattr__(self, "type_qids", tuple(self.type_qids))


@dataclass(frozen=True)
class SnapshotInfo:
    """Manifest entry of one published snapshot."""

    id: str
    created_at: str
    path: str  # relative to the lane root
    rows: int
    content_sha256: str = ""
    source_id: str = WIKIDATA_SOURCE_ID
    source_version: str = "wikidata-live-query"
    license_id: str = WIKIDATA_LICENSE_ID
    license_url: str = WIKIDATA_LICENSE_URL
    created: bool = True


@dataclass(frozen=True)
class ReferenceSnapshotInfo:
    """Manifest entry for a normalized multi-table reference snapshot."""

    id: str
    created_at: str
    source_id: str
    source_version: str
    license_id: str
    license_url: str | None
    paths: dict[str, str]
    rows: dict[str, int]
    content_sha256: str
    created: bool = True


@dataclass(frozen=True)
class ReferenceSnapshot:
    """Normalized concepts, entities, assertions and their manifest metadata."""

    info: ReferenceSnapshotInfo
    concepts: tuple[ReferenceConcept, ...]
    entities: tuple[ReferenceEntity, ...]
    assertions: tuple[ReferenceAssertion, ...]


def default_reference_root() -> Path:
    """Resolve the lane root: override or ``~/Data/ontology-research/reference``."""
    return reference_path()


def _class_dir(root: Path, class_qid: str) -> Path:
    if not re.fullmatch(r"Q[1-9]\d*", class_qid):
        raise ReferenceError(f"invalid Wikidata class QID {class_qid!r}")
    return root / "wikidata" / class_qid


def snapshot_schema():
    """Arrow schema for current Wikidata entity snapshots."""
    import pyarrow as pa

    return pa.schema(
        [
            ("qid", pa.string()),
            ("name_vi", pa.string()),
            ("name_en", pa.string()),
            ("type_qids", pa.list_(pa.string())),
            ("class_qid", pa.string()),
            ("fetched_at", pa.string()),
            ("source_record_key", pa.string()),
            ("source_id", pa.string()),
            ("source_version", pa.string()),
            ("license_id", pa.string()),
            ("license_url", pa.string()),
        ]
    )


def _snapshot_id(created_at: datetime) -> str:
    """Collision-free snapshot id even for two writes in the same second."""
    return f"snap-{created_at.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"


def _content_hash(value: object) -> str:
    """Hash a deterministic JSON representation of normalized records."""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _registered_path(root: Path, relative_path: str) -> Path:
    """Resolve a manifest path while rejecting absolute paths and traversal."""
    candidate = Path(relative_path)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ReferenceError(f"unsafe reference snapshot path {relative_path!r}")
    root_path = root.resolve()
    path = (root_path / candidate).resolve()
    if not path.is_relative_to(root_path):
        raise ReferenceError(f"unsafe reference snapshot path {relative_path!r}")
    return path


def write_snapshot(
    records: Iterable[ReferenceRecord], *, root: Path, class_qid: str
) -> SnapshotInfo:
    """Write one typed snapshot and publish it via the manifest.

    The Parquet file lands first; the manifest entry (written to a temp file
    and renamed) is the atomic publication point. An identical snapshot reuses
    its existing entry; conflicting content under one source key is rejected.

    Raises:
        ReferenceError: If no usable rows were given (an empty snapshot would
            be indistinguishable from a broken fetch).
    """
    rows = list(records)
    if not rows:
        raise ReferenceError("refusing to write an empty snapshot (fetch returned nothing)")
    if any(not isinstance(row, ReferenceRecord) for row in rows):
        raise ReferenceError("Wikidata snapshots accept ReferenceRecord rows only")
    if any(row.class_qid != class_qid for row in rows):
        raise ReferenceError("snapshot class_qid must match every reference row")

    # Identical duplicate source records are collapsed. A stable key with
    # different content is a source conflict and must be reviewed upstream.
    by_key: dict[str, ReferenceRecord] = {}
    for row in rows:
        previous = by_key.get(row.source_record_key)
        if previous is not None and previous != row:
            raise ReferenceError(
                f"conflicting rows for source_record_key {row.source_record_key!r}"
            )
        by_key[row.source_record_key] = row
    rows = sorted(by_key.values(), key=lambda row: row.qid)

    source_metadata = {
        (row.source_id, row.source_version, row.license_id, row.license_url) for row in rows
    }
    if len(source_metadata) != 1:
        raise ReferenceError(
            "all rows in a Wikidata snapshot must share source version and license"
        )
    source_id, source_version, license_id, license_url = next(iter(source_metadata))

    canonical_rows = [
        {
            "qid": row.qid,
            "name_vi": row.name_vi,
            "name_en": row.name_en,
            "type_qids": list(row.type_qids),
            "class_qid": row.class_qid,
            "fetched_at": row.fetched_at,
            "source_record_key": row.source_record_key,
            "source_id": row.source_id,
            "source_version": row.source_version,
            "license_id": row.license_id,
            "license_url": row.license_url,
        }
        for row in rows
    ]
    content_sha256 = _content_hash(canonical_rows)

    created_at = datetime.now(UTC)
    manifest_path = _class_dir(root, class_qid) / MANIFEST_NAME
    existing = read_manifest(root, class_qid) if manifest_path.exists() else None
    prior_entries = [dict(entry) for entry in existing["snapshots"]] if existing else []
    for entry in prior_entries:
        if (
            entry.get("format_version") == REFERENCE_SCHEMA_VERSION
            and entry.get("content_sha256") == content_sha256
            and entry.get("source_id") == source_id
            and entry.get("source_version") == source_version
            and entry.get("license_id") == license_id
        ):
            return SnapshotInfo(
                id=str(entry["id"]),
                created_at=str(entry["created_at"]),
                path=str(entry["path"]),
                rows=int(entry["rows"]),
                content_sha256=content_sha256,
                source_id=source_id,
                source_version=source_version,
                license_id=license_id,
                license_url=license_url,
                created=False,
            )

    snap_id = _snapshot_id(created_at)
    snap_dir = _class_dir(root, class_qid) / snap_id
    snap_dir.mkdir(parents=True, exist_ok=True)
    rel_path = f"wikidata/{class_qid}/{snap_id}/{PART_NAME}"

    import pyarrow as pa
    import pyarrow.parquet as pq

    table = pa.Table.from_pydict(
        {
            "qid": [r.qid for r in rows],
            "name_vi": [r.name_vi for r in rows],
            "name_en": [r.name_en for r in rows],
            "type_qids": [list(r.type_qids) for r in rows],
            "class_qid": [r.class_qid for r in rows],
            "fetched_at": [r.fetched_at for r in rows],
            "source_record_key": [r.source_record_key for r in rows],
            "source_id": [r.source_id for r in rows],
            "source_version": [r.source_version for r in rows],
            "license_id": [r.license_id for r in rows],
            "license_url": [r.license_url for r in rows],
        },
        schema=snapshot_schema(),
    )
    pq.write_table(table, root / rel_path, compression="zstd")

    info = SnapshotInfo(
        id=snap_id,
        created_at=created_at.isoformat(),
        path=rel_path,
        rows=len(rows),
        content_sha256=content_sha256,
        source_id=source_id,
        source_version=source_version,
        license_id=license_id,
        license_url=license_url,
    )
    prior_entries.append(
        {
            "id": info.id,
            "created_at": info.created_at,
            "path": info.path,
            "rows": info.rows,
            "format_version": REFERENCE_SCHEMA_VERSION,
            "content_sha256": info.content_sha256,
            "source_id": info.source_id,
            "source_version": info.source_version,
            "license_id": info.license_id,
            "license_url": info.license_url,
        }
    )
    _write_manifest(root, class_qid, prior_entries)
    return info


def read_manifest(root: Path, class_qid: str) -> dict[str, object]:
    """Load and validate the manifest for one class.

    Raises:
        ReferenceError: On a missing or malformed manifest.
    """
    path = _class_dir(root, class_qid) / MANIFEST_NAME
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ReferenceError(f"no reference manifest at {path}") from exc
    except json.JSONDecodeError as exc:
        raise ReferenceError(f"corrupt reference manifest at {path}: {exc}") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("snapshots"), list):
        raise ReferenceError(f"malformed reference manifest at {path}")
    schema_version = manifest.get("schema_version", LEGACY_REFERENCE_SCHEMA_VERSION)
    if schema_version not in (LEGACY_REFERENCE_SCHEMA_VERSION, REFERENCE_SCHEMA_VERSION):
        raise ReferenceError(f"unsupported reference manifest schema version {schema_version!r}")
    for entry in manifest["snapshots"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise ReferenceError(f"malformed snapshot entry in {path}")
        if not isinstance(entry.get("path"), str):
            raise ReferenceError(f"snapshot path missing in {path}")
        _registered_path(root, entry["path"])
    latest = manifest.get("latest")
    if latest is not None and (
        not isinstance(latest, str)
        or latest not in {entry["id"] for entry in manifest["snapshots"]}
    ):
        raise ReferenceError(f"manifest latest snapshot is not registered in {path}")
    return manifest


def _write_manifest(root: Path, class_qid: str, snapshots: list[dict[str, object]]) -> None:
    """Atomically publish the manifest (tmp file + rename)."""
    class_dir = _class_dir(root, class_qid)
    class_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": REFERENCE_SCHEMA_VERSION,
        "updated_at": datetime.now(UTC).isoformat(),
        "snapshots": snapshots,
        "latest": snapshots[-1]["id"] if snapshots else None,
    }
    tmp = class_dir / (MANIFEST_NAME + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(class_dir / MANIFEST_NAME)


def latest_snapshot_id(root: Path, class_qid: str) -> str | None:
    """Id of the newest published snapshot, or ``None`` when the lane is empty."""
    manifest = read_manifest(root, class_qid)
    latest = manifest.get("latest")
    return latest if isinstance(latest, str) else None


def read_snapshot(
    root: Path, class_qid: str, snapshot_id: str | None = None
) -> list[ReferenceRecord]:
    """Read one snapshot's rows (latest when ``snapshot_id`` is ``None``).

    Manifest-authoritative: only the registered parquet file is read; orphaned
    files in the snapshot directory are invisible.

    Raises:
        ReferenceError: On an unknown snapshot id or an unreadable file.
    """
    manifest = read_manifest(root, class_qid)
    wanted = snapshot_id or manifest.get("latest")
    entry = next(
        (s for s in manifest["snapshots"] if isinstance(s, dict) and s.get("id") == wanted), None
    )
    if entry is None:
        raise ReferenceError(f"snapshot {wanted!r} is not registered for class {class_qid}")

    import pyarrow.parquet as pq

    path = _registered_path(root, str(entry["path"]))
    try:
        table = pq.read_table(path)
    except FileNotFoundError as exc:
        raise ReferenceError(f"snapshot file missing: {path}") from exc

    records: list[ReferenceRecord] = []
    columns = table.to_pydict()
    if "rows" in entry and int(entry["rows"]) != table.num_rows:
        raise ReferenceError(f"snapshot row count does not match manifest: {path}")
    for i in range(table.num_rows):
        records.append(
            ReferenceRecord(
                qid=columns["qid"][i],
                name_vi=columns["name_vi"][i],
                name_en=columns["name_en"][i],
                type_qids=tuple(columns["type_qids"][i] or ()),
                class_qid=columns["class_qid"][i],
                fetched_at=columns["fetched_at"][i],
                source_record_key=(
                    columns["source_record_key"][i] if "source_record_key" in columns else ""
                ),
                source_id=(
                    columns["source_id"][i]
                    if "source_id" in columns
                    else str(entry.get("source_id", WIKIDATA_SOURCE_ID))
                ),
                source_version=(
                    columns["source_version"][i]
                    if "source_version" in columns
                    else str(entry.get("source_version", "legacy-unversioned"))
                ),
                license_id=(
                    columns["license_id"][i]
                    if "license_id" in columns
                    else str(entry.get("license_id", WIKIDATA_LICENSE_ID))
                ),
                license_url=(
                    columns["license_url"][i]
                    if "license_url" in columns
                    else str(entry.get("license_url", WIKIDATA_LICENSE_URL))
                ),
            )
        )
    return records


def _source_dir(root: Path, source_id: str) -> Path:
    """Return a path-safe directory for one normalized source IRI."""
    digest = hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:24]
    return root / "sources" / digest


@contextmanager
def _stage_reference_records(
    records: Iterable[ReferenceConcept | ReferenceEntity | ReferenceAssertion], *, root: Path
) -> Iterator[tuple[sqlite3.Connection, tuple[str, str, str, str | None]]]:
    """Deduplicate normalized rows on disk, keeping Python memory bounded."""
    root.mkdir(parents=True, exist_ok=True)
    record_types = {
        ReferenceConcept: "concepts",
        ReferenceEntity: "entities",
        ReferenceAssertion: "assertions",
    }
    source_metadata: tuple[str, str, str, str | None] | None = None
    total_rows = 0
    with tempfile.TemporaryDirectory(prefix=".reference-stage-", dir=root) as temporary:
        connection = sqlite3.connect(Path(temporary) / "records.sqlite3")
        connection.execute("PRAGMA journal_mode=OFF")
        connection.execute("PRAGMA synchronous=OFF")
        connection.execute(
            """CREATE TABLE records (
                   record_type TEXT NOT NULL,
                   source_record_key TEXT NOT NULL,
                   payload TEXT NOT NULL,
                   PRIMARY KEY (record_type, source_record_key)
               )"""
        )
        try:
            for record in records:
                group = record_types.get(type(record))
                if group is None:
                    raise ReferenceError(
                        f"unsupported normalized reference record: {type(record).__name__}"
                    )
                metadata = (
                    record.source_id,
                    record.source_version,
                    record.license_id,
                    record.license_url,
                )
                if source_metadata is None:
                    source_metadata = metadata
                elif metadata != source_metadata:
                    raise ReferenceError(
                        "all records in a reference snapshot must share source, version, "
                        "and license metadata"
                    )
                payload = json.dumps(
                    asdict(record), ensure_ascii=False, sort_keys=True, separators=(",", ":")
                )
                inserted = connection.execute(
                    "INSERT INTO records VALUES (?, ?, ?) "
                    "ON CONFLICT(record_type, source_record_key) DO NOTHING",
                    (group, record.source_record_key, payload),
                ).rowcount
                if inserted:
                    total_rows += 1
                    continue
                previous = connection.execute(
                    "SELECT payload FROM records WHERE record_type = ? AND source_record_key = ?",
                    (group, record.source_record_key),
                ).fetchone()
                if previous is None or previous[0] != payload:
                    raise ReferenceError(
                        f"conflicting {group} rows for source_record_key "
                        f"{record.source_record_key!r}"
                    )
            if total_rows == 0 or source_metadata is None:
                raise ReferenceError("refusing to write an empty reference snapshot")
            connection.commit()
            yield connection, source_metadata
        finally:
            connection.close()


def _staged_snapshot_fingerprint(connection: sqlite3.Connection) -> str:
    """Hash staged records in the same canonical order as snapshot_fingerprint."""
    digest = hashlib.sha256()
    digest.update(b"{")
    for group_index, group in enumerate(("assertions", "concepts", "entities")):
        if group_index:
            digest.update(b",")
        digest.update(json.dumps(group).encode("utf-8"))
        digest.update(b":[")
        first = True
        cursor = connection.execute(
            "SELECT payload FROM records WHERE record_type = ? ORDER BY source_record_key",
            (group,),
        )
        for (payload,) in cursor:
            if not first:
                digest.update(b",")
            digest.update(payload.encode("utf-8"))
            first = False
        digest.update(b"]")
    digest.update(b"}")
    return digest.hexdigest()


def _staged_row_counts(connection: sqlite3.Connection) -> dict[str, int]:
    """Return typed table counts without loading staged records into memory."""
    return {
        group: connection.execute(
            "SELECT COUNT(*) FROM records WHERE record_type = ?", (group,)
        ).fetchone()[0]
        for group in ("concepts", "entities", "assertions")
    }


def _write_staged_parquet(
    connection: sqlite3.Connection,
    *,
    group: str,
    schema,
    output_path: Path,
    batch_size: int = 1_000,
) -> int:
    """Write one typed Parquet table a bounded number of records at a time."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    count = 0
    writer = pq.ParquetWriter(output_path, schema, compression="zstd")
    try:
        cursor = connection.execute(
            "SELECT payload FROM records WHERE record_type = ? ORDER BY source_record_key",
            (group,),
        )
        while rows := cursor.fetchmany(batch_size):
            table = pa.Table.from_pylist([json.loads(row[0]) for row in rows], schema=schema)
            writer.write_table(table)
            count += table.num_rows
    finally:
        writer.close()
    return count


def _snapshot_info(entry: dict[str, object], *, created: bool = True) -> ReferenceSnapshotInfo:
    """Convert a normalized manifest entry into its public typed form."""
    return ReferenceSnapshotInfo(
        id=str(entry["id"]),
        created_at=str(entry["created_at"]),
        source_id=str(entry["source_id"]),
        source_version=str(entry["source_version"]),
        license_id=str(entry["license_id"]),
        license_url=(str(entry["license_url"]) if entry.get("license_url") is not None else None),
        paths={str(key): str(value) for key, value in dict(entry["paths"]).items()},
        rows={str(key): int(value) for key, value in dict(entry["rows"]).items()},
        content_sha256=str(entry["content_sha256"]),
        created=created,
    )


def _normalized_manifest(root: Path, source_id: str) -> tuple[Path, dict[str, object] | None]:
    """Read and validate a source-scoped schema-v2 manifest when present."""
    source_dir = _source_dir(root, source_id)
    manifest_path = source_dir / MANIFEST_NAME
    if not manifest_path.exists():
        return manifest_path, None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ReferenceError(f"corrupt reference manifest at {manifest_path}: {exc}") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != REFERENCE_SCHEMA_VERSION
        or manifest.get("source_id") != source_id
        or not isinstance(manifest.get("snapshots"), list)
    ):
        raise ReferenceError(f"malformed normalized reference manifest at {manifest_path}")
    for entry in manifest["snapshots"]:
        if (
            not isinstance(entry, dict)
            or entry.get("format_version") != REFERENCE_SCHEMA_VERSION
            or not isinstance(entry.get("id"), str)
            or not isinstance(entry.get("paths"), dict)
            or not isinstance(entry.get("rows"), dict)
        ):
            raise ReferenceError(f"malformed normalized snapshot entry in {manifest_path}")
        for relative_path in entry["paths"].values():
            if not isinstance(relative_path, str):
                raise ReferenceError(f"invalid snapshot path in {manifest_path}")
            _registered_path(root, relative_path)
    latest = manifest.get("latest")
    if latest is not None and (
        not isinstance(latest, str)
        or latest not in {entry["id"] for entry in manifest["snapshots"]}
    ):
        raise ReferenceError(f"manifest latest snapshot is not registered in {manifest_path}")
    return manifest_path, manifest


def write_reference_snapshot(
    records: Iterable[ReferenceConcept | ReferenceEntity | ReferenceAssertion], *, root: Path
) -> ReferenceSnapshotInfo:
    """Write a normalized v2 snapshot with source-level provenance metadata.

    Three typed Parquet tables are published under a source-scoped manifest.
    Repeating identical records from the same source version returns the
    existing snapshot instead of creating a duplicate logical snapshot.
    """
    with _stage_reference_records(records, root=root) as (connection, metadata):
        source_id, source_version, license_id, license_url = metadata
        fingerprint = _staged_snapshot_fingerprint(connection)
        manifest_path, existing = _normalized_manifest(root, source_id)
        previous_entries = [dict(entry) for entry in existing["snapshots"]] if existing else []
        for entry in previous_entries:
            if (
                entry.get("content_sha256") == fingerprint
                and entry.get("source_version") == source_version
                and entry.get("license_id") == license_id
                and entry.get("license_url") == license_url
            ):
                return _snapshot_info(entry, created=False)

        created_at = datetime.now(UTC)
        snap_id = _snapshot_id(created_at)
        source_dir = _source_dir(root, source_id)
        snap_dir = source_dir / snap_id
        snap_dir.mkdir(parents=True, exist_ok=True)
        schemas = arrow_schemas(REFERENCE_SCHEMA_VERSION)
        paths: dict[str, str] = {}
        row_counts = _staged_row_counts(connection)
        for table_name, schema in schemas.items():
            relative_path = (snap_dir / f"{table_name}.parquet").relative_to(root).as_posix()
            row_count = _write_staged_parquet(
                connection,
                group=table_name,
                schema=schema,
                output_path=root / relative_path,
            )
            if row_count != row_counts[table_name]:
                raise ReferenceError(f"staged row count changed while writing {table_name}")
            paths[table_name] = relative_path

        info = ReferenceSnapshotInfo(
            id=snap_id,
            created_at=created_at.isoformat(),
            source_id=source_id,
            source_version=source_version,
            license_id=license_id,
            license_url=license_url,
            paths=paths,
            rows=row_counts,
            content_sha256=fingerprint,
        )
        entry = {
            "id": info.id,
            "created_at": info.created_at,
            "format_version": REFERENCE_SCHEMA_VERSION,
            "source_id": info.source_id,
            "source_version": info.source_version,
            "license_id": info.license_id,
            "license_url": info.license_url,
            "paths": info.paths,
            "rows": info.rows,
            "content_sha256": info.content_sha256,
        }
        snapshots = [*previous_entries, entry]
        payload = {
            "schema_version": REFERENCE_SCHEMA_VERSION,
            "source_id": source_id,
            "updated_at": datetime.now(UTC).isoformat(),
            "snapshots": snapshots,
            "latest": info.id,
        }
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = manifest_path.with_name(f"{MANIFEST_NAME}.tmp")
        temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        temp_path.replace(manifest_path)
        return info


def read_reference_manifest(root: Path, source_id: str) -> dict[str, object]:
    """Read the normalized source-scoped manifest."""
    normalized_source = normalize_source_id(source_id)
    _, manifest = _normalized_manifest(root, normalized_source)
    if manifest is None:
        raise ReferenceError(f"no reference manifest for source {normalized_source}")
    return manifest


def iter_reference_snapshot_records(
    root: Path,
    source_id: str,
    snapshot_id: str | None = None,
    *,
    batch_size: int = 1_000,
) -> Iterator[ReferenceConcept | ReferenceEntity | ReferenceAssertion]:
    """Stream and integrity-check a normalized snapshot in bounded batches.

    The content hash is verified when the iterator is fully consumed. Callers
    that need verified data must not stop iteration early.
    """
    if isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")

    normalized_source = normalize_source_id(source_id)
    manifest = read_reference_manifest(root, normalized_source)
    wanted = snapshot_id or manifest.get("latest")
    entry = next(
        (
            snapshot
            for snapshot in manifest["snapshots"]
            if isinstance(snapshot, dict) and snapshot.get("id") == wanted
        ),
        None,
    )
    if entry is None:
        raise ReferenceError(
            f"snapshot {wanted!r} is not registered for source {normalized_source}"
        )

    import pyarrow.parquet as pq

    schemas = arrow_schemas(REFERENCE_SCHEMA_VERSION)
    paths = {name: _registered_path(root, str(entry["paths"].get(name, ""))) for name in schemas}
    parquet_files = {}
    for name in ("assertions", "concepts", "entities"):
        path = paths[name]
        try:
            parquet_file = pq.ParquetFile(path)
        except FileNotFoundError as exc:
            raise ReferenceError(f"snapshot file missing: {path}") from exc
        if not parquet_file.schema_arrow.remove_metadata().equals(schemas[name].remove_metadata()):
            raise ReferenceError(f"snapshot schema mismatch: {path}")
        expected_rows = int(entry["rows"].get(name, -1))
        if parquet_file.metadata.num_rows != expected_rows:
            raise ReferenceError(f"snapshot row count does not match manifest: {path}")
        parquet_files[name] = parquet_file

    digest = hashlib.sha256()
    digest.update(b"{")
    for group_index, name in enumerate(("assertions", "concepts", "entities")):
        if group_index:
            digest.update(b",")
        digest.update(json.dumps(name).encode("utf-8"))
        digest.update(b":[")
        first = True
        previous_key: str | None = None
        for batch in parquet_files[name].iter_batches(batch_size=batch_size):
            for row in batch.to_pylist():
                record = _reference_record_from_row(name, row)
                if previous_key is not None and record.source_record_key <= previous_key:
                    raise ReferenceError(
                        f"snapshot rows are not sorted by source record key: {paths[name]}"
                    )
                previous_key = record.source_record_key
                payload = json.dumps(
                    asdict(record), ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
                if not first:
                    digest.update(b",")
                digest.update(payload)
                first = False
                yield record
        digest.update(b"]")
    digest.update(b"}")
    if digest.hexdigest() != entry.get("content_sha256"):
        raise ReferenceError(f"snapshot content hash does not match manifest: {wanted}")


def _reference_record_from_row(
    group: str, row: dict[str, object]
) -> ReferenceConcept | ReferenceEntity | ReferenceAssertion:
    """Convert one Parquet row to its validated typed contract."""
    if group == "concepts":
        return ReferenceConcept(
            **{
                **row,
                "labels": tuple(ReferenceLabel(**label) for label in (row["labels"] or [])),
                "broader_ids": tuple(row["broader_ids"] or ()),
            }
        )
    if group == "entities":
        return ReferenceEntity(
            **{
                **row,
                "external_ids": tuple(
                    ReferenceIdentifier(**identifier) for identifier in (row["external_ids"] or [])
                ),
                "names": tuple(ReferenceLabel(**label) for label in (row["names"] or [])),
                "relations": tuple(
                    ReferenceRelation(**relation) for relation in (row["relations"] or [])
                ),
            }
        )
    if group == "assertions":
        return ReferenceAssertion(
            **{
                **row,
                "qualifiers": tuple(
                    ReferenceQualifier(**qualifier) for qualifier in (row["qualifiers"] or [])
                ),
            }
        )
    raise ReferenceError(f"unsupported reference snapshot group: {group}")


def read_reference_snapshot(
    root: Path, source_id: str, snapshot_id: str | None = None
) -> ReferenceSnapshot:
    """Read and integrity-check one normalized v2 reference snapshot in memory."""
    normalized_source = normalize_source_id(source_id)
    manifest = read_reference_manifest(root, normalized_source)
    wanted = snapshot_id or manifest.get("latest")
    entry = next(
        (
            snapshot
            for snapshot in manifest["snapshots"]
            if isinstance(snapshot, dict) and snapshot.get("id") == wanted
        ),
        None,
    )
    if entry is None:
        raise ReferenceError(
            f"snapshot {wanted!r} is not registered for source {normalized_source}"
        )

    groups: dict[str, list[ReferenceConcept | ReferenceEntity | ReferenceAssertion]] = {
        "concepts": [],
        "entities": [],
        "assertions": [],
    }
    for record in iter_reference_snapshot_records(root, normalized_source, str(wanted)):
        if isinstance(record, ReferenceConcept):
            groups["concepts"].append(record)
        elif isinstance(record, ReferenceEntity):
            groups["entities"].append(record)
        else:
            groups["assertions"].append(record)
    info = _snapshot_info(entry)
    return ReferenceSnapshot(
        info=info,
        concepts=tuple(groups["concepts"]),
        entities=tuple(groups["entities"]),
        assertions=tuple(groups["assertions"]),
    )
