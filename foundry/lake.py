"""Columnar lake archive for the canonical event log.

The append-only JSONL log (``foundry.events``) is the operational write path.
This module projects the same events into a compressed columnar lake for
long-term archival and analytical queries:

- **Parquet + zstd** — column layout plus strong compression keeps ~10x
  reduction against raw JSONL on disk (the lake lives on a small local volume).
- **Hive-style partitioning by event date** — analytical scans prune whole
  days without reading them.
- **Manifest** — every data file is registered with row/byte counts, so
  integrity can be verified and queries target exact file sets.

Design invariants:

- The lake is a *derived* store: rebuilding it from the event log must be
  lossless, so the log stays the single source of truth (ADR-0002).
- Writers never rewrite existing files; each flush creates a new immutable
  file, mirroring the append-only discipline of the event log.

Querying uses DuckDB (optional dependency, imported lazily): zero-copy scans
over Parquet via ``read_parquet`` with ``hive_partitioning=true``.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from foundry.events import EVENT_TYPES, SemanticEvent
from foundry.paths import lake_path
from foundry.versioning import LAKE_VERSION

MANIFEST_NAME = "manifest.json"
MANIFEST_JOURNAL_NAME = "manifest.jsonl"
EVENT_INDEX_NAME = "event_ids.sqlite3"
MAX_LAKE_QUERY_ROWS = 10_000


def default_lake_root() -> Path:
    """Resolve the lake root: override or ``~/Data/ontology-research/lake``."""
    return lake_path()


def parse_occurred_at(value: str) -> datetime:
    """Parse the xsd:dateTime lexical form used by the event contract."""
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


class LakeError(RuntimeError):
    """Raised when the lake cannot be written or fails verification."""


@dataclass(frozen=True)
class LakeFile:
    """One immutable Parquet file registered in the manifest."""

    path: str  # relative to lake root, POSIX style
    rows: int
    bytes: int
    min_occurred_at: str
    max_occurred_at: str
    written_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize for the manifest JSON."""
        return {
            "path": self.path,
            "rows": self.rows,
            "bytes": self.bytes,
            "min_occurred_at": self.min_occurred_at,
            "max_occurred_at": self.max_occurred_at,
            "written_at": self.written_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LakeFile:
        """Rebuild a manifest entry from its JSON form."""
        return cls(
            path=str(data["path"]),
            rows=int(data["rows"]),
            bytes=int(data["bytes"]),
            min_occurred_at=str(data.get("min_occurred_at", "")),
            max_occurred_at=str(data.get("max_occurred_at", "")),
            written_at=str(data.get("written_at", "")),
        )


def _row_schema():
    """Arrow schema of a lake row (lazy import: pyarrow is optional)."""
    import pyarrow as pa

    return pa.schema(
        [
            ("event_id", pa.string()),
            ("event_type", pa.string()),
            ("schema_version", pa.int8()),
            ("occurred_at", pa.string()),
            ("payload_json", pa.string()),
        ]
    )


class LakeWriter:
    """Buffer events and flush them as compressed Parquet partitions.

    Usage::

        writer = LakeWriter()          # defaults to ~/Data/ontology-research/data/lake
        writer.write_events(events)   # buffers in memory
        writer.flush()                # writes one file per affected partition
    """

    def __init__(
        self,
        root: Path | None = None,
        *,
        max_rows_per_file: int = 500_000,
        compression_level: int = 7,
    ) -> None:
        """Create a writer; defaults to ``$FOUNDRY_LAKE_ROOT`` or the external Data root."""
        if max_rows_per_file < 1:
            raise ValueError("max_rows_per_file must be >= 1")
        if not 1 <= compression_level <= 22:
            raise ValueError("compression_level must be within zstd's 1..22 range")
        self._root = root if root is not None else default_lake_root()
        self._max_rows = max_rows_per_file
        self._level = compression_level
        self._buffer: list[SemanticEvent] = []

    @property
    def root(self) -> Path:
        """Lake root directory (all paths in the manifest are relative to it)."""
        return self._root

    def manifest_path(self) -> Path:
        """Absolute path of the manifest file."""
        return self._root / MANIFEST_NAME

    @property
    def manifest_journal_path(self) -> Path:
        """Append-only delta journal for the file manifest."""
        return self._root / MANIFEST_JOURNAL_NAME

    @property
    def event_index_path(self) -> Path:
        """Rebuildable SQLite index used for idempotent event lookup."""
        return self._root / EVENT_INDEX_NAME

    @property
    def lock_path(self) -> Path:
        """Lock file serializing manifest journal and index updates."""
        return self._root / f"{MANIFEST_NAME}.lock"

    @contextmanager
    def _manifest_lock(self) -> Iterator[None]:
        """Hold the lake-wide writer lock for a complete manifest update."""
        self._root.mkdir(parents=True, exist_ok=True)
        handle = self.lock_path.open("a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except OSError:
            handle.close()
            raise
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()

    def write_events(self, events: list[SemanticEvent]) -> int:
        """Buffer events for the next flush; validates the contract on entry."""
        for event in events:
            if event.event_type not in EVENT_TYPES:
                raise LakeError(f"unknown event type {event.event_type!r}")
        self._buffer.extend(events)
        return len(events)

    def existing_event_ids(self) -> set[str]:
        """Every event id already registered in the lake (dedup key)."""
        with self._manifest_lock():
            connection = self._ensure_event_index_locked()
            try:
                return {row[0] for row in connection.execute("SELECT event_id FROM event_ids")}
            finally:
                connection.close()

    def flush(self) -> list[LakeFile]:
        """Write buffered events to partitioned Parquet files; update manifest.

        Splitting happens per partition (event_date) and per
        ``max_rows_per_file`` so files stay compact and independently
        compressible. An empty buffer is a no-op. Dedup: events whose
        ``event_id`` is already registered — or duplicated within the batch —
        are skipped, so persisting the same batch twice is idempotent.
        """
        with self._manifest_lock():
            return self._flush_locked()

    def _flush_locked(self) -> list[LakeFile]:
        """Write buffered files while holding the lake-wide manifest lock."""
        if not self._buffer:
            return []

        connection = self._ensure_event_index_locked()
        try:
            seen = self._existing_event_ids_locked(
                connection, [event.event_id for event in self._buffer]
            )
        finally:
            connection.close()
        deduped: list[SemanticEvent] = []
        for event in self._buffer:
            if event.event_id in seen:
                continue
            seen.add(event.event_id)
            deduped.append(event)
        self._buffer = deduped
        if not self._buffer:
            return []
        new_event_ids = [event.event_id for event in deduped]

        import pyarrow as pa
        import pyarrow.parquet as pq

        by_date: dict[str, list[SemanticEvent]] = {}
        for event in self._buffer:
            by_date.setdefault(event.occurred_at[:10], []).append(event)
        self._buffer.clear()

        schema = _row_schema()
        written: list[LakeFile] = []
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        for day in sorted(by_date):
            events = by_date[day]
            for start in range(0, len(events), self._max_rows):
                chunk = events[start : start + self._max_rows]
                table = pa.Table.from_pydict(
                    {
                        "event_id": [e.event_id for e in chunk],
                        "event_type": [e.event_type for e in chunk],
                        "schema_version": [e.schema_version for e in chunk],
                        "occurred_at": [e.occurred_at for e in chunk],
                        "payload_json": [
                            json.dumps(e.payload, ensure_ascii=False, sort_keys=True) for e in chunk
                        ],
                    },
                    schema=schema,
                )
                rel_path = f"event_date={day}/events-{uuid.uuid4().hex[:12]}.parquet"
                abs_path = self._root / rel_path
                abs_path.parent.mkdir(parents=True, exist_ok=True)
                pq.write_table(table, abs_path, compression="zstd", compression_level=self._level)
                timestamps = [e.occurred_at for e in chunk]
                entry = LakeFile(
                    path=rel_path,
                    rows=table.num_rows,
                    bytes=abs_path.stat().st_size,
                    min_occurred_at=min(timestamps),
                    max_occurred_at=max(timestamps),
                    written_at=now,
                )
                written.append(entry)

        self._record_manifest_changes_locked(additions=written, event_ids=new_event_ids)
        return written

    def _ensure_event_index_locked(self) -> sqlite3.Connection:
        """Synchronize the rebuildable SQLite index with the manifest journal."""
        import pyarrow.parquet as pq

        self._root.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.event_index_path, timeout=30.0)
        try:
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS event_ids (event_id TEXT PRIMARY KEY) WITHOUT ROWID"
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS lake_files (
                       path TEXT PRIMARY KEY,
                       rows INTEGER NOT NULL,
                       bytes INTEGER NOT NULL,
                       min_occurred_at TEXT NOT NULL,
                       max_occurred_at TEXT NOT NULL,
                       written_at TEXT NOT NULL
                   ) WITHOUT ROWID"""
            )

            if not self.manifest_path().exists():
                self._write_manifest(
                    {
                        "lake_version": LAKE_VERSION,
                        "manifest_format": 2,
                        "journal_file": MANIFEST_JOURNAL_NAME,
                        "files": [],
                    }
                )
            self.manifest_journal_path.touch(exist_ok=True)

            stat = self.manifest_path().stat()
            snapshot_signature = f"{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ino}"
            prior_signature = connection.execute(
                "SELECT value FROM metadata WHERE key = 'snapshot_signature'"
            ).fetchone()
            reset_snapshot = prior_signature is None or prior_signature[0] != snapshot_signature
            event_ids_ready = connection.execute(
                "SELECT value FROM metadata WHERE key = 'event_ids_ready'"
            ).fetchone() == ("1",)
            if reset_snapshot:
                snapshot_bytes = self.manifest_path().read_bytes()
                try:
                    snapshot = json.loads(snapshot_bytes)
                except json.JSONDecodeError as exc:
                    raise LakeError("invalid lake manifest snapshot") from exc
                if not isinstance(snapshot, dict) or not isinstance(snapshot.get("files"), list):
                    raise LakeError("invalid lake manifest snapshot files list")
                snapshot_entries = [LakeFile.from_dict(row) for row in snapshot.get("files", [])]
                old_digest = connection.execute(
                    "SELECT value FROM metadata WHERE key = 'manifest_sha256'"
                ).fetchone()
                legacy_ids_match = (
                    snapshot.get("manifest_format") != 2
                    and old_digest is not None
                    and old_digest[0] == hashlib.sha256(snapshot_bytes).hexdigest()
                )
                manifest_format = snapshot.get("manifest_format", 1)
                if not isinstance(manifest_format, int):
                    raise LakeError(f"invalid lake manifest format: {manifest_format!r}")
                if manifest_format < 2:
                    self._write_manifest(snapshot)
                    stat = self.manifest_path().stat()
                    snapshot_signature = f"{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ino}"
                elif manifest_format > 2:
                    raise LakeError(f"unsupported lake manifest format: {manifest_format}")
                elif snapshot.get("journal_file") != MANIFEST_JOURNAL_NAME:
                    raise LakeError("unsupported lake manifest journal")

                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DELETE FROM lake_files")
                self._insert_file_entries(connection, snapshot_entries)
                self._set_metadata(connection, "snapshot_signature", snapshot_signature)
                self._set_metadata(connection, "manifest_journal_bytes", "0")
                event_ids_ready = legacy_ids_match and prior_signature is None
                self._set_metadata(connection, "event_ids_ready", "1" if event_ids_ready else "0")
                connection.commit()
                journal_offset = 0
            else:
                row = connection.execute(
                    "SELECT value FROM metadata WHERE key = 'manifest_journal_bytes'"
                ).fetchone()
                journal_offset = int(row[0]) if row else 0

            journal_size = (
                self.manifest_journal_path.stat().st_size
                if self.manifest_journal_path.exists()
                else 0
            )
            if journal_size < journal_offset:
                raise LakeError("lake manifest journal was truncated")
            if journal_size > journal_offset:
                replayed, journal_offset = self._replay_manifest_journal_locked(
                    connection, journal_offset
                )
                if replayed:
                    event_ids_ready = False
                journal_size = (
                    self.manifest_journal_path.stat().st_size
                    if self.manifest_journal_path.exists()
                    else 0
                )

            if journal_offset != journal_size:
                raise LakeError("lake manifest journal contains an incomplete record")

            if not event_ids_ready:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DELETE FROM event_ids")
                for row in connection.execute("SELECT path FROM lake_files"):
                    parquet = pq.ParquetFile(self._root / row[0])
                    for batch in parquet.iter_batches(columns=["event_id"], batch_size=100_000):
                        connection.executemany(
                            "INSERT OR IGNORE INTO event_ids(event_id) VALUES (?)",
                            ((event_id,) for event_id in batch.column(0).to_pylist()),
                        )
                self._set_metadata(connection, "event_ids_ready", "1")
                connection.commit()
            return connection
        except BaseException:
            connection.close()
            raise

    @staticmethod
    def _set_metadata(connection: sqlite3.Connection, key: str, value: str) -> None:
        """Store one durable metadata value in the rebuildable index."""
        connection.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)", (key, value)
        )

    @staticmethod
    def _insert_file_entries(connection: sqlite3.Connection, entries: list[LakeFile]) -> None:
        """Insert file metadata into the indexed current manifest."""
        connection.executemany(
            """INSERT OR REPLACE INTO lake_files(
                   path, rows, bytes, min_occurred_at, max_occurred_at, written_at
               ) VALUES (?, ?, ?, ?, ?, ?)""",
            [
                (
                    entry.path,
                    entry.rows,
                    entry.bytes,
                    entry.min_occurred_at,
                    entry.max_occurred_at,
                    entry.written_at,
                )
                for entry in entries
            ],
        )

    def _replay_manifest_journal_locked(
        self, connection: sqlite3.Connection, offset: int
    ) -> tuple[bool, int]:
        """Apply only journal records not yet committed to the SQLite index."""
        journal_path = self.manifest_journal_path
        replayed = False
        complete_offset = offset
        connection.execute("BEGIN IMMEDIATE")
        with journal_path.open("r+b") as journal:
            journal.seek(offset)
            while line := journal.readline():
                if not line.endswith(b"\n"):
                    break
                try:
                    change = json.loads(line)
                    if change["op"] == "add":
                        self._insert_file_entries(connection, [LakeFile.from_dict(change["file"])])
                    elif change["op"] == "remove":
                        connection.execute(
                            "DELETE FROM lake_files WHERE path = ?", (change["path"],)
                        )
                    else:
                        raise LakeError(f"unknown manifest journal operation: {change['op']}")
                except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                    connection.rollback()
                    raise LakeError("invalid lake manifest journal record") from exc
                complete_offset += len(line)
                replayed = True
            if complete_offset < journal_path.stat().st_size:
                journal.truncate(complete_offset)
                journal.flush()
                os.fsync(journal.fileno())
        LakeWriter._set_metadata(connection, "manifest_journal_bytes", str(complete_offset))
        connection.commit()
        return replayed, complete_offset

    @staticmethod
    def _existing_event_ids_locked(
        connection: sqlite3.Connection, event_ids: list[str]
    ) -> set[str]:
        """Look up only candidate ids, keeping SQLite variable use bounded."""
        found: set[str] = set()
        for offset in range(0, len(event_ids), 500):
            batch = event_ids[offset : offset + 500]
            if not batch:
                continue
            placeholders = ", ".join("?" for _ in batch)
            rows = connection.execute(
                f"SELECT event_id FROM event_ids WHERE event_id IN ({placeholders})", batch
            )
            found.update(row[0] for row in rows)
        return found

    def _record_manifest_changes_locked(
        self,
        *,
        additions: list[LakeFile],
        removals: Iterable[str] = (),
        event_ids: Iterable[str] = (),
    ) -> None:
        """Append manifest deltas, then commit their indexed projection."""
        removals = tuple(removals)
        event_ids = tuple(event_ids)
        changes = [{"op": "add", "file": entry.to_dict()} for entry in additions] + [
            {"op": "remove", "path": path} for path in removals
        ]
        if not changes:
            return
        self._root.mkdir(parents=True, exist_ok=True)
        initial_size = (
            self.manifest_journal_path.stat().st_size if self.manifest_journal_path.exists() else 0
        )
        encoded = b"".join(
            (json.dumps(change, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
            for change in changes
        )
        with self.manifest_journal_path.open("ab") as journal:
            written = journal.write(encoded)
            if written != len(encoded):
                raise OSError(f"short manifest journal write: {written} of {len(encoded)} bytes")
            journal.flush()
            os.fsync(journal.fileno())

        connection = sqlite3.connect(self.event_index_path, timeout=30.0)
        try:
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("BEGIN IMMEDIATE")
            prior_offset = connection.execute(
                "SELECT value FROM metadata WHERE key = 'manifest_journal_bytes'"
            ).fetchone()
            if (int(prior_offset[0]) if prior_offset else 0) != initial_size:
                raise LakeError("manifest journal changed outside the lake writer lock")
            self._insert_file_entries(connection, additions)
            connection.executemany(
                "DELETE FROM lake_files WHERE path = ?", ((path,) for path in removals)
            )
            connection.executemany(
                "INSERT OR IGNORE INTO event_ids(event_id) VALUES (?)",
                ((event_id,) for event_id in event_ids),
            )
            self._set_metadata(connection, "manifest_journal_bytes", str(initial_size + written))
            self._set_metadata(connection, "event_ids_ready", "1")
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def verify_files(self, files: list[LakeFile]) -> int:
        """Verify only newly written Parquet files without rescanning history."""
        import pyarrow.parquet as pq

        with self._manifest_lock():
            connection = self._ensure_event_index_locked()
            try:
                registered = {}
                for offset in range(0, len(files), 500):
                    batch = files[offset : offset + 500]
                    if not batch:
                        continue
                    placeholders = ", ".join("?" for _ in batch)
                    rows = connection.execute(
                        f"""SELECT path, rows, bytes, min_occurred_at, max_occurred_at,
                                   written_at FROM lake_files WHERE path IN ({placeholders})""",
                        [entry.path for entry in batch],
                    )
                    registered.update(
                        {
                            row[0]: LakeFile(
                                path=row[0],
                                rows=row[1],
                                bytes=row[2],
                                min_occurred_at=row[3],
                                max_occurred_at=row[4],
                                written_at=row[5],
                            )
                            for row in rows
                        }
                    )
            finally:
                connection.close()
        verified = 0
        for entry in files:
            if registered.get(entry.path) != entry:
                raise LakeError(f"new lake file is not registered exactly: {entry.path}")
            path = self._root / entry.path
            if not path.exists():
                raise LakeError(f"manifest entry missing on disk: {entry.path}")
            if path.stat().st_size != entry.bytes:
                raise LakeError(f"{entry.path}: size mismatch after write")
            row_count = pq.ParquetFile(path).metadata.num_rows
            if row_count != entry.rows:
                raise LakeError(
                    f"{entry.path}: row mismatch after write "
                    f"(manifest {entry.rows}, disk {row_count})"
                )
            verified += row_count
        return verified

    def compact(self) -> list[LakeFile]:
        """Rewrite the lake as one file per partition; returns the new entries.

        Old files are merged per ``event_date`` partition. The replacement and
        removal records are journaled before old files are deleted, so a crash
        leaves enough state to recover the current file set. A no-op when every
        partition already has exactly one file.
        """
        with self._manifest_lock():
            entries, compacted = self._compact_locked()
        if compacted and self.verify() != sum(entry.rows for entry in entries):
            raise LakeError("verification failed right after compaction")
        return entries

    def _compact_locked(self) -> tuple[list[LakeFile], bool]:
        """Compact partitions while holding the lake-wide manifest lock."""
        entries = self._read_manifest_entries_locked()
        per_partition: dict[str, list[LakeFile]] = {}
        for entry in entries:
            day = entry.path.split("/", 1)[0].removeprefix("event_date=")
            per_partition.setdefault(day, []).append(entry)
        if all(len(files) == 1 for files in per_partition.values()):
            return entries, False

        import pyarrow as pa
        import pyarrow.parquet as pq

        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        new_entries: list[LakeFile] = []
        old_paths: list[Path] = []
        removed_paths: list[str] = []
        for day in sorted(per_partition):
            files = per_partition[day]
            table = pa.concat_tables([pq.read_table(self._root / e.path) for e in files])
            rel_path = f"event_date={day}/events-{uuid.uuid4().hex[:12]}.parquet"
            abs_path = self._root / rel_path
            abs_path.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(table, abs_path, compression="zstd", compression_level=self._level)
            timestamps = table.column("occurred_at").to_pylist()
            new_entries.append(
                LakeFile(
                    path=rel_path,
                    rows=table.num_rows,
                    bytes=abs_path.stat().st_size,
                    min_occurred_at=min(timestamps),
                    max_occurred_at=max(timestamps),
                    written_at=now,
                )
            )
            old_paths.extend(self._root / e.path for e in files)
            removed_paths.extend(e.path for e in files)

        self._record_manifest_changes_locked(
            additions=new_entries,
            removals=removed_paths,
        )
        for path in old_paths:
            path.unlink()
        return new_entries, True

    # -- manifest ---------------------------------------------------------

    def _write_manifest(self, manifest: dict[str, Any]) -> None:
        """Atomically write a baseline snapshot, used only for initial migration."""
        self._root.mkdir(parents=True, exist_ok=True)
        tmp = self.manifest_path().with_suffix(".json.tmp")
        snapshot = {
            "lake_version": LAKE_VERSION,
            "manifest_format": 2,
            "journal_file": MANIFEST_JOURNAL_NAME,
            "files": list(manifest.get("files", [])),
        }
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.manifest_path())

    def read_manifest(self) -> list[LakeFile]:
        """Return the current manifest file set, migrating legacy metadata if needed."""
        manifest_path = self.manifest_path()
        if not manifest_path.is_file():
            return []
        with self._manifest_lock():
            try:
                snapshot = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                snapshot = None
            if isinstance(snapshot, dict) and isinstance(snapshot.get("files"), list):
                manifest_format = snapshot.get("manifest_format", 1)
                if (
                    not isinstance(manifest_format, bool)
                    and isinstance(manifest_format, int)
                    and 1 <= manifest_format < 2
                ):
                    self._write_manifest(snapshot)
                    self.manifest_journal_path.touch(exist_ok=True)
        return self.read_manifest_metadata()

    def read_manifest_metadata(self) -> list[LakeFile]:
        """Read the current manifest and journal without Parquet or index scans."""
        manifest_path = self.manifest_path()
        if not manifest_path.is_file():
            return []

        with self._manifest_lock():
            try:
                snapshot = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise LakeError("invalid lake manifest snapshot") from exc
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("files"), list):
                raise LakeError("invalid lake manifest snapshot files list")

            manifest_format = snapshot.get("manifest_format", 1)
            if (
                isinstance(manifest_format, bool)
                or not isinstance(manifest_format, int)
                or manifest_format < 1
                or manifest_format > 2
            ):
                raise LakeError(f"unsupported lake manifest format: {manifest_format!r}")

            entries: dict[str, LakeFile] = {}
            for raw_entry in snapshot["files"]:
                entry = self._manifest_entry(raw_entry)
                entries[entry.path] = entry

            if manifest_format == 2:
                if snapshot.get("journal_file") != MANIFEST_JOURNAL_NAME:
                    raise LakeError("unsupported lake manifest journal")
                journal_path = self.manifest_journal_path
                if not journal_path.is_file():
                    raise LakeError("lake manifest journal is missing")
                try:
                    with journal_path.open("rb") as journal:
                        for line in journal:
                            if not line.endswith(b"\n"):
                                raise LakeError(
                                    "lake manifest journal contains an incomplete record"
                                )
                            try:
                                change = json.loads(line)
                                if not isinstance(change, dict):
                                    raise ValueError("journal change must be an object")
                                operation = change.get("op")
                                if operation == "add":
                                    entry = self._manifest_entry(change.get("file"))
                                    entries[entry.path] = entry
                                elif operation == "remove":
                                    path = change.get("path")
                                    if not isinstance(path, str) or not path:
                                        raise ValueError("removed manifest path must be a string")
                                    entries.pop(path, None)
                                else:
                                    raise ValueError(f"unknown manifest operation: {operation!r}")
                            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                                raise LakeError("invalid lake manifest journal record") from exc
                except OSError as exc:
                    raise LakeError("could not read lake manifest journal") from exc

            return [entries[path] for path in sorted(entries)]

    @staticmethod
    def _manifest_entry(value: object) -> LakeFile:
        """Parse one manifest entry and attach consistent corruption context."""
        if not isinstance(value, dict):
            raise LakeError("lake manifest entries must be objects")
        if isinstance(value.get("rows"), bool) or isinstance(value.get("bytes"), bool):
            raise LakeError("lake manifest row and byte counts must be integers")
        try:
            entry = LakeFile.from_dict(value)
        except (KeyError, TypeError, ValueError) as exc:
            raise LakeError("invalid lake manifest file entry") from exc
        if (
            not entry.path
            or Path(entry.path).is_absolute()
            or ".." in Path(entry.path).parts
            or entry.rows < 0
            or entry.bytes < 0
        ):
            raise LakeError("invalid lake manifest file path or counts")
        return entry

    def _read_manifest_entries_locked(self) -> list[LakeFile]:
        """Read current file metadata while the manifest lock is held."""
        connection = self._ensure_event_index_locked()
        try:
            rows = connection.execute(
                """SELECT path, rows, bytes, min_occurred_at, max_occurred_at, written_at
                   FROM lake_files ORDER BY path"""
            ).fetchall()
        finally:
            connection.close()
        return [
            LakeFile(
                path=row[0],
                rows=row[1],
                bytes=row[2],
                min_occurred_at=row[3],
                max_occurred_at=row[4],
                written_at=row[5],
            )
            for row in rows
        ]

    def verify(self) -> int:
        """Check manifest and Parquet footer metadata; return registered row count.

        Every manifest entry must exist on disk with the recorded size and
        footer row count; every Parquet file on disk must be registered. This
        metadata-only check avoids decoding every data page. Use
        :meth:`verify_contents` for a bounded-memory full read.
        """
        import pyarrow.parquet as pq

        entries = self.read_manifest()
        registered = {entry.path for entry in entries}
        total = 0
        for entry in entries:
            abs_path = self._root / entry.path
            if not abs_path.exists():
                raise LakeError(f"manifest entry missing on disk: {entry.path}")
            actual_bytes = abs_path.stat().st_size
            if actual_bytes != entry.bytes:
                raise LakeError(
                    f"{entry.path}: size mismatch (manifest {entry.bytes}, disk {actual_bytes})"
                )
            row_count = pq.ParquetFile(abs_path).metadata.num_rows
            if row_count != entry.rows:
                raise LakeError(
                    f"{entry.path}: row mismatch (manifest {entry.rows}, disk {row_count})"
                )
            total += row_count
        on_disk = {p.relative_to(self._root).as_posix() for p in self._root.rglob("*.parquet")}
        unregistered = on_disk - registered
        if unregistered:
            raise LakeError(f"unregistered parquet files: {sorted(unregistered)[:5]}")
        return total

    def verify_contents(self, *, batch_size: int = 65_536) -> int:
        """Read every registered Parquet data page in bounded batches.

        This slower integrity check detects unreadable pages while keeping
        memory proportional to ``batch_size``. It is intentionally separate
        from the metadata-only :meth:`verify` used for routine checks.
        """
        import pyarrow.parquet as pq

        if batch_size < 1:
            raise ValueError("batch_size must be positive")

        entries = self.read_manifest()
        registered = {entry.path for entry in entries}
        total = 0
        for entry in entries:
            abs_path = self._root / entry.path
            if not abs_path.is_file():
                raise LakeError(f"manifest entry missing on disk: {entry.path}")
            actual_bytes = abs_path.stat().st_size
            if actual_bytes != entry.bytes:
                raise LakeError(
                    f"{entry.path}: size mismatch (manifest {entry.bytes}, disk {actual_bytes})"
                )
            try:
                parquet_file = pq.ParquetFile(abs_path)
                row_count = sum(batch.num_rows for batch in parquet_file.iter_batches(batch_size))
            except Exception as exc:
                raise LakeError(f"{entry.path}: unreadable Parquet contents") from exc
            if row_count != entry.rows:
                raise LakeError(
                    f"{entry.path}: row mismatch (manifest {entry.rows}, disk {row_count})"
                )
            total += row_count

        on_disk = {
            path.relative_to(self._root).as_posix() for path in self._root.rglob("*.parquet")
        }
        unregistered = on_disk - registered
        if unregistered:
            raise LakeError(f"unregistered parquet files: {sorted(unregistered)[:5]}")
        return total


def persist_events(events: list[SemanticEvent], root: Path) -> list[LakeFile]:
    """Buffer, flush and verify one batch of events into the lake.

    Single entry point for callers (CLI, seeders) so the write→flush→manifest
    sequence cannot be half-done: forgetting ``flush()`` silently drops events
    because ``write_events`` only buffers.
    """
    writer = LakeWriter(root)
    writer.write_events(events)
    files = writer.flush()
    expected = sum(entry.rows for entry in files)
    if files and writer.verify_files(files) != expected:
        raise LakeError("manifest verification failed right after flush")
    return files


def lake_query(
    sql: str,
    root: Path | None = None,
    *,
    max_rows: int = MAX_LAKE_QUERY_ROWS,
) -> list[dict[str, Any]]:
    """Run one DuckDB SQL query over the whole lake with a bounded result.

    The SQL sees a single relation ``events`` covering every registered
    Parquet file, with Hive partition columns materialized (``event_date``).
    Results are fetched in batches and fail closed if they exceed ``max_rows``.
    DuckDB is an optional dependency; a clear error is raised when missing.
    """
    if max_rows < 1 or max_rows > MAX_LAKE_QUERY_ROWS:
        raise ValueError(f"max_rows must be between 1 and {MAX_LAKE_QUERY_ROWS}")
    try:
        import duckdb
    except ImportError as exc:  # pragma: no cover - depends on env
        raise LakeError(
            "duckdb is required for lake queries; install it with the lake extras"
        ) from exc

    writer = LakeWriter(root) if root is not None else LakeWriter(default_lake_root())
    # Manifest-authoritative: only files the manifest registers are visible to
    # queries — a crashed/partial writer file or an orphan never leaks in.
    files = [str(writer.root / entry.path) for entry in writer.read_manifest()]
    if not files:
        return []
    quoted = ", ".join("'" + f.replace("'", "''") + "'" for f in files)
    con = duckdb.connect()
    con.execute(
        f"CREATE VIEW events AS SELECT * FROM read_parquet([{quoted}], "
        f"hive_partitioning=true, union_by_name=true)"
    )
    try:
        result = con.execute(sql)
        columns = [d[0] for d in result.description]
        rows: list[tuple[Any, ...]] = []
        while len(rows) <= max_rows:
            batch = result.fetchmany(min(1_000, max_rows + 1 - len(rows)))
            if not batch:
                break
            rows.extend(batch)
        if len(rows) > max_rows:
            raise LakeError(f"query result exceeds the {max_rows}-row limit")
        return [dict(zip(columns, row, strict=True)) for row in rows]
    finally:
        con.close()
