"""Tests for the Parquet+zstd lake archive (foundry.lake)."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from foundry.events import SemanticEvent
from foundry.lake import (
    MANIFEST_JOURNAL_NAME,
    LakeError,
    LakeWriter,
    lake_query,
    parse_occurred_at,
    persist_events,
)
from foundry.versioning import EVENT_SCHEMA_VERSION as SCHEMA_VERSION


def _events(n: int, day: str = "2026-01-15", prefix: str = "test") -> list[SemanticEvent]:
    events = []
    for i in range(n):
        etype = "EntityCreated" if i % 2 == 0 else "AssertionMade"
        payload = (
            {"entity_id": f"e{i}", "name": f"entity-{i}", "seq": i}
            if etype == "EntityCreated"
            else {
                "assertion_id": f"urn:assert:{i}",
                "subject_id": f"urn:entity:{i}",
                "subject_ref": None,
                "predicate_iri": "https://damminhtien.github.io/ontology-research/ontology/core#locatedAt",
                "object": {"kind": "location", "value": f"urn:location:{i}"},
                "valid_from": f"{day}T00:00:00Z",
                "valid_until": None,
                "source_ids": ["urn:source:test"],
                "evidence": [{"source_id": "urn:source:test", "locator": None, "span": None}],
                "confidence": 0.9,
                "supersedes": None,
                "seq": i,
            }
        )
        events.append(
            SemanticEvent(
                event_id=f"{prefix}-{day}-{i:04d}",
                event_type=etype,
                schema_version=SCHEMA_VERSION,
                occurred_at=f"{day}T0{i % 10}:00:00Z",
                payload=payload,
            )
        )
    return events


@pytest.fixture()
def lake_root(tmp_path: Path) -> Path:
    return tmp_path / "lake"


class TestWriter:
    def test_flush_creates_partition_and_manifest(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        w.write_events(_events(3))
        written = w.flush()
        assert len(written) == 1
        assert written[0].path.startswith("event_date=")
        assert written[0].rows == 3
        assert (lake_root / written[0].path).exists()
        assert (lake_root / "manifest.json").exists()

    def test_read_manifest_replays_journal_without_building_event_index(self, lake_root: Path):
        lake_root.mkdir(parents=True)
        (lake_root / "manifest.json").write_text(
            json.dumps(
                {
                    "manifest_format": 2,
                    "journal_file": MANIFEST_JOURNAL_NAME,
                    "files": [],
                }
            ),
            encoding="utf-8",
        )
        old_entry = {
            "path": "event_date=2026-01-15/old.parquet",
            "rows": 2,
            "bytes": 100,
            "min_occurred_at": "2026-01-15T00:00:00Z",
            "max_occurred_at": "2026-01-15T01:00:00Z",
            "written_at": "2026-01-15T02:00:00Z",
        }
        current_entry = {**old_entry, "path": "event_date=2026-01-15/current.parquet"}
        changes = [
            {"op": "add", "file": old_entry},
            {"op": "add", "file": current_entry},
            {"op": "remove", "path": old_entry["path"]},
        ]
        (lake_root / MANIFEST_JOURNAL_NAME).write_text(
            "".join(json.dumps(change) + "\n" for change in changes),
            encoding="utf-8",
        )
        writer = LakeWriter(lake_root)

        entries = writer.read_manifest()

        assert [(entry.path, entry.rows) for entry in entries] == [(current_entry["path"], 2)]
        assert not writer.event_index_path.exists()

    def test_rotation_splits_files(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root, max_rows_per_file=2)
        w.write_events(_events(5))
        written = w.flush()
        assert [f.rows for f in written] == [2, 2, 1]
        assert w.verify() == 5

    def test_partitions_split_by_day(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        w.write_events(_events(2, day="2026-01-15"))
        w.write_events(_events(2, day="2026-02-20"))
        written = w.flush()
        assert sorted(f.path.split("/")[0] for f in written) == [
            "event_date=2026-01-15",
            "event_date=2026-02-20",
        ]

    def test_empty_flush_is_noop(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        assert w.flush() == []
        assert not (lake_root / "manifest.json").exists()

    def test_flush_clears_buffer(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        w.write_events(_events(2))
        w.flush()
        assert w.flush() == []

    def test_rejects_unknown_event_type(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        bad = SemanticEvent("x", "Bogus", 1, "2026-01-15T00:00:00Z", {})
        with pytest.raises(LakeError, match="unknown event type"):
            w.write_events([bad])

    def test_invalid_constructor_args(self, lake_root: Path) -> None:
        with pytest.raises(ValueError, match="max_rows_per_file"):
            LakeWriter(lake_root, max_rows_per_file=0)
        with pytest.raises(ValueError, match="compression_level"):
            LakeWriter(lake_root, compression_level=99)

    def test_zstd_compression_lands_on_disk(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        w.write_events(_events(3))
        written = w.flush()
        meta = pq.ParquetFile(lake_root / written[0].path).metadata
        assert meta.row_group(0).column(0).compression.upper() == "ZSTD"


class TestVerify:
    def test_verify_uses_parquet_metadata_and_full_check_reads_batches(
        self, lake_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        writer = LakeWriter(lake_root)
        writer.write_events(_events(3))
        writer.flush()

        original_parquet_file = pq.ParquetFile

        class MetadataOnlyParquetFile:
            def __init__(self, path):
                self._parquet_file = original_parquet_file(path)
                self.metadata = self._parquet_file.metadata

            def iter_batches(self, *args, **kwargs):
                raise OSError("simulated unreadable data page")

        monkeypatch.setattr(pq, "ParquetFile", MetadataOnlyParquetFile)
        assert writer.verify() == 3
        with pytest.raises(LakeError, match="unreadable Parquet contents"):
            writer.verify_contents()

    def test_verify_detects_missing_file(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        w.write_events(_events(3))
        w.flush()
        (lake_root / w.read_manifest()[0].path).unlink()
        with pytest.raises(LakeError, match="missing on disk"):
            w.verify()

    def test_verify_detects_tampered_size(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        w.write_events(_events(3))
        w.flush()
        target = lake_root / w.read_manifest()[0].path
        target.write_bytes(target.read_bytes() + b"x")
        with pytest.raises(LakeError, match="size mismatch"):
            w.verify()

    def test_verify_detects_unregistered_file(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        w.write_events(_events(3))
        w.flush()
        rogue_dir = lake_root / "event_date=1999-01-01"
        rogue_dir.mkdir()
        pq.write_table(pa.table({"a": [1]}), rogue_dir / "rogue.parquet")
        with pytest.raises(LakeError, match="unregistered"):
            w.verify()


class TestQuery:
    def test_roundtrip_and_partition_pruning(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        w.write_events(_events(4, day="2026-03-01"))
        w.write_events(_events(2, day="2026-03-02"))
        w.flush()

        rows = lake_query(
            "SELECT event_date, count(*) AS n FROM events GROUP BY 1 ORDER BY 1",
            root=lake_root,
        )
        assert [(r["event_date"], r["n"]) for r in rows] == [
            (date(2026, 3, 1), 4),
            (date(2026, 3, 2), 2),
        ]

    def test_payload_roundtrip(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        events = _events(2)
        w.write_events(events)
        w.flush()
        rows = lake_query(
            "SELECT event_id, payload_json FROM events ORDER BY event_id",
            root=lake_root,
        )
        by_id = {r["event_id"]: r["payload_json"] for r in rows}
        for event in events:
            assert json.loads(by_id[event.event_id]) == event.payload

    def test_partition_pruning_counts(self, lake_root: Path) -> None:
        w = LakeWriter(lake_root)
        w.write_events(_events(3, day="2026-05-01"))
        w.flush()
        rows = lake_query(
            "SELECT count(*) AS n FROM events WHERE event_date = DATE '2026-05-01'",
            root=lake_root,
        )
        assert rows[0]["n"] == 3

    def test_empty_lake_returns_no_rows(self, lake_root: Path) -> None:
        assert lake_query("SELECT 1 AS x FROM events", root=lake_root) == []

    def test_query_rejects_results_over_the_configured_row_limit(self, lake_root: Path) -> None:
        writer = LakeWriter(lake_root)
        writer.write_events(_events(3))
        writer.flush()

        with pytest.raises(LakeError, match="exceeds the 2-row limit"):
            lake_query("SELECT event_id FROM events", root=lake_root, max_rows=2)


class TestDefaults:
    def test_parse_occurred_at(self) -> None:
        dt = parse_occurred_at("2026-01-15T10:30:00Z")
        assert dt == datetime(2026, 1, 15, 10, 30, tzinfo=UTC)

    def test_env_override(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from foundry import lake

        env_root = tmp_path / "env-lake"
        monkeypatch.setenv("FOUNDRY_LAKE_ROOT", str(env_root))
        assert lake.default_lake_root() == env_root


class TestPersistEvents:
    def test_persist_events_writes_files_and_manifest(self, tmp_path: Path) -> None:
        """Regression: callers must not be able to drop events by forgetting flush()."""
        files = persist_events(_events(5), tmp_path)
        assert len(files) == 1
        assert sum(f.rows for f in files) == 5
        writer = LakeWriter(tmp_path)
        assert writer.manifest_path().exists()
        assert writer.verify() == 5

    def test_persist_events_second_batch_appends(self, tmp_path: Path) -> None:
        persist_events(_events(3), tmp_path)
        files = persist_events(_events(2, day="2026-01-16"), tmp_path)
        assert [f.rows for f in files] == [2]
        assert LakeWriter(tmp_path).verify() == 5

    def test_manifest_flush_appends_deltas_without_rewriting_snapshot(self, tmp_path: Path) -> None:
        writer = LakeWriter(tmp_path)
        first_events = _events(1, prefix="first")
        first = persist_events(first_events, tmp_path)
        snapshot = writer.manifest_path().read_bytes()

        second_events = _events(1, prefix="second")
        second = persist_events(second_events, tmp_path)

        assert writer.manifest_path().read_bytes() == snapshot
        assert len(writer.read_manifest()) == 2
        assert len(writer.manifest_journal_path.read_text(encoding="utf-8").splitlines()) == 2
        assert writer.verify_files(first + second) == 2

    def test_manifest_indexes_rebuild_from_snapshot_and_journal(self, tmp_path: Path) -> None:
        events = _events(3)
        files = persist_events(events, tmp_path)
        writer = LakeWriter(tmp_path)
        writer.event_index_path.unlink()

        reopened = LakeWriter(tmp_path)
        assert reopened.read_manifest() == files
        assert reopened.verify() == 3
        assert persist_events(events, tmp_path) == []

    def test_legacy_manifest_migrates_to_snapshot_and_journal(self, tmp_path: Path) -> None:
        events = _events(3)
        files = persist_events(events, tmp_path)
        writer = LakeWriter(tmp_path)
        writer.manifest_path().write_text(
            json.dumps({"lake_version": 1, "files": [entry.to_dict() for entry in files]}),
            encoding="utf-8",
        )
        writer.manifest_journal_path.unlink()
        writer.event_index_path.unlink()

        reopened = LakeWriter(tmp_path)

        assert reopened.read_manifest() == files
        assert (
            json.loads(reopened.manifest_path().read_text(encoding="utf-8"))["manifest_format"] == 2
        )
        assert reopened.manifest_journal_path.exists()
        assert persist_events(events, tmp_path) == []

    def test_persist_events_empty_batch_is_noop(self, tmp_path: Path) -> None:
        assert persist_events([], tmp_path) == []
        assert LakeWriter(tmp_path).verify() == 0

    def test_concurrent_flushes_serialize_manifest_updates(self, tmp_path, monkeypatch):
        first_at_manifest = threading.Event()
        release_first = threading.Event()
        second_at_manifest = threading.Event()
        original_record_changes = LakeWriter._record_manifest_changes_locked

        def controlled_record_changes(self, **changes):
            thread_name = threading.current_thread().name
            if thread_name == "lake-first":
                first_at_manifest.set()
                if not release_first.wait(timeout=5):
                    raise TimeoutError("test did not release the first lake writer")
            elif thread_name == "lake-second":
                second_at_manifest.set()
            original_record_changes(self, **changes)

        monkeypatch.setattr(
            LakeWriter, "_record_manifest_changes_locked", controlled_record_changes
        )
        first = LakeWriter(tmp_path)
        first.write_events(_events(2, prefix="first"))
        second = LakeWriter(tmp_path)
        second.write_events(_events(2, prefix="second"))

        def flush_as(writer, name):
            threading.current_thread().name = name
            return writer.flush()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first_future = executor.submit(flush_as, first, "lake-first")
            assert first_at_manifest.wait(timeout=5)
            second_future = executor.submit(flush_as, second, "lake-second")
            try:
                assert not second_at_manifest.wait(timeout=0.2)
            finally:
                release_first.set()
            first_future.result(timeout=5)
            second_future.result(timeout=5)

        assert LakeWriter(tmp_path).verify() == 4


class TestDedupAndCompaction:
    """B3: idempotent persistence, compaction, manifest-authoritative queries."""

    def test_repersisting_the_same_events_is_idempotent(self, tmp_path: Path) -> None:
        events = _events(5)
        persist_events(events, tmp_path)
        assert LakeWriter(tmp_path).verify() == 5

        files = persist_events(events, tmp_path)
        assert files == []  # every id already registered
        assert LakeWriter(tmp_path).verify() == 5

    def test_duplicates_within_one_batch_are_dropped(self, tmp_path: Path) -> None:
        events = _events(3)
        files = persist_events([*events, *events], tmp_path)
        assert sum(f.rows for f in files) == 3
        assert LakeWriter(tmp_path).verify() == 3

    def test_compaction_merges_files_per_partition(self, tmp_path: Path) -> None:
        persist_events(_events(4), tmp_path)  # partition 2026-01-15
        persist_events(
            _events(2, day="2026-01-15", prefix="extra"), tmp_path
        )  # same partition, new ids
        persist_events(_events(3, day="2026-01-16"), tmp_path)

        writer = LakeWriter(tmp_path)
        assert len(writer.read_manifest()) == 3
        new_entries = writer.compact()
        assert [f.rows for f in new_entries] == [6, 3]  # one file per partition
        assert writer.verify() == 9

        # content survived the merge; queries see one file per partition
        rows = lake_query("SELECT count(*) AS n FROM events", root=tmp_path)
        assert rows[0]["n"] == 9
        # second compaction is a no-op
        assert writer.compact() == new_entries

    def test_append_checks_only_new_parquet_files_after_compaction(self, tmp_path, monkeypatch):
        writer = LakeWriter(tmp_path, max_rows_per_file=1)
        writer.write_events(_events(2))
        writer.flush()
        writer.compact()
        old_paths = {tmp_path / entry.path for entry in writer.read_manifest()}
        original_parquet_file = pq.ParquetFile

        def reject_old_file_scan(path, *args, **kwargs):
            if Path(path) in old_paths:
                raise AssertionError("an append must not rescan prior Parquet files")
            return original_parquet_file(path, *args, **kwargs)

        def reject_full_verification(self):
            raise AssertionError("an append must not run a full-lake integrity scan")

        monkeypatch.setattr(pq, "ParquetFile", reject_old_file_scan)
        monkeypatch.setattr(LakeWriter, "verify", reject_full_verification)

        written = persist_events(_events(1, day="2026-01-16"), tmp_path)

        assert len(written) == 1
        assert LakeWriter(tmp_path).existing_event_ids() == {
            *[event.event_id for event in _events(2)],
            _events(1, day="2026-01-16")[0].event_id,
        }

    def test_query_ignores_files_outside_the_manifest(self, tmp_path: Path) -> None:
        persist_events(_events(3), tmp_path)
        # an orphan parquet (crashed writer) must never leak into queries
        orphan = tmp_path / "event_date=2026-01-15" / "events-orphan.parquet"
        orphan.write_bytes(b"not really parquet, but the glob would try")
        rows = lake_query("SELECT count(*) AS n FROM events", root=tmp_path)
        assert rows[0]["n"] == 3
