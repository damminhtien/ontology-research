"""Tests for the append-only event log and event contract."""

from __future__ import annotations

import errno
import json
import sqlite3

import pytest

from foundry.events import (
    EventLog,
    EventLogLocked,
    event_from_dict,
    event_to_dict,
    make_event,
)
from foundry.namespaces import CORE_ONTOLOGY_NS, DEFAULT_LITERAL_DATATYPE
from foundry.versioning import EVENT_SCHEMA_VERSION as SCHEMA_VERSION


class TestEventContract:
    def test_make_event_rejects_unknown_type(self):
        with pytest.raises(ValueError, match="unknown event type"):
            make_event("EntityDeleted", {})

    def test_make_event_assigns_id_and_timestamp(self):
        event = make_event("EntityCreated", {"entity_id": "urn:x:1"})
        assert event.event_id
        assert event.schema_version == SCHEMA_VERSION
        assert event.occurred_at.endswith("Z")

    def test_round_trip_serialization(self):
        original = make_event("EntityCreated", {"entity_id": "urn:x:1", "confidence": None})
        restored = event_from_dict(json.loads(json.dumps(event_to_dict(original))))
        assert restored == original

    def test_from_dict_rejects_missing_fields(self):
        with pytest.raises(ValueError, match="missing field"):
            event_from_dict({"schema_version": SCHEMA_VERSION})

    def test_from_dict_rejects_invalid_schema_version(self):
        with pytest.raises(ValueError, match="invalid schema_version"):
            event_from_dict({"event_id": "abc"})

    def test_from_dict_rejects_newer_schema_version(self):
        record = event_to_dict(make_event("EntityCreated", {}))
        record["schema_version"] = SCHEMA_VERSION + 1
        with pytest.raises(ValueError, match="newer than supported"):
            event_from_dict(record)

    def test_from_dict_rejects_upcast_gap(self):
        record = event_to_dict(make_event("EntityCreated", {}))
        record["schema_version"] = 0  # no path from a version that was never registered
        with pytest.raises(ValueError, match="no upcast path"):
            event_from_dict(record)

    def test_valid_at_round_trips(self):
        event = make_event(
            "EntityCreated",
            {"entity_id": "urn:x:1", "name": "x"},
            valid_at="2026-07-01T00:00:00Z",
        )
        assert event.valid_at == "2026-07-01T00:00:00Z"
        restored = event_from_dict(json.loads(json.dumps(event_to_dict(event))))
        assert restored == event

    def test_v3_location_event_upcasts_to_generic_assertion_without_changing_event_id(self):
        event_id = "f00d" * 8
        record = {
            "event_id": event_id,
            "event_type": "LocationObserved",
            "schema_version": 3,
            "occurred_at": "2026-08-01T00:00:00Z",
            "valid_at": None,
            "sequence": 17,
            "payload": {
                "entity_id": "urn:world:entity:one",
                "location_uri": "https://data.example/location/one",
                "valid_from": "2026-07-01T00:00:00Z",
                "source_ids": ["ais-feed"],
                "confidence": 0.9,
            },
        }
        event = event_from_dict(record)
        assert event.event_type == "AssertionMade"
        assert event.event_id == event_id
        assert event.sequence == 17
        assert event.payload["assertion_id"] == f"urn:assert:legacy:{event_id}"
        assert event.payload["subject_id"] == "urn:world:entity:one"
        assert event.payload["predicate_iri"] == CORE_ONTOLOGY_NS + "locatedAt"
        assert event.payload["object"] == {
            "kind": "location",
            "value": "https://data.example/location/one",
        }
        assert event.payload["source_ids"] == ["urn:source:ais-feed"]
        assert event.payload["valid_until"] is None

    def test_valid_at_defaults_to_none(self):
        assert make_event("EntityCreated", {}).valid_at is None


class TestAppendOnlyLog:
    def test_append_and_replay_round_trip(self, tmp_path):
        log = EventLog(tmp_path / "events.jsonl")
        events = [
            make_event("EntityCreated", {"entity_id": f"urn:x:{i}", "name": f"e{i}"})
            for i in range(3)
        ]
        log.extend(events)

        replayed = log.read_all()
        assert [e.event_id for e in replayed] == [e.event_id for e in events]
        assert list(log.iter_all()) == replayed

    def test_iter_after_sequence_skips_completed_segments(self, tmp_path):
        log = EventLog(tmp_path / "events.jsonl", max_segment_bytes=1)
        log.extend(make_event("EntityCreated", {"n": i}) for i in range(5))

        remaining = list(log.iter_after_sequence(3))

        assert [event.sequence for event in remaining] == [4, 5]
        assert [event.payload["n"] for event in remaining] == [3, 4]
        assert log.last_sequence == 5

    def test_recent_events_use_sequence_and_type_indexes(self, tmp_path):
        log = EventLog(tmp_path / "recent.jsonl", max_segment_bytes=1)
        log.extend(
            [
                make_event("EntityCreated", {"n": 1}),
                make_event("DocumentRegistered", {"document_id": "urn:doc:1"}),
                make_event("EntityCreated", {"n": 2}),
            ]
        )

        total, recent = log.recent_events(limit=1, event_types=("EntityCreated",))

        assert total == 2
        assert [(event.sequence, event.payload["n"]) for event in recent] == [(3, 2)]
        assert log.recent_events(limit=2)[1][0].sequence == 3

    def test_event_type_counts_use_the_sidecar_index(self, tmp_path):
        log = EventLog(tmp_path / "type-counts.jsonl", max_segment_bytes=1)
        log.extend(
            [
                make_event("EntityCreated", {"n": 1}),
                make_event("DocumentRegistered", {"document_id": "urn:doc:1"}),
                make_event("EntityCreated", {"n": 2}),
            ]
        )

        assert log.event_type_counts() == {"DocumentRegistered": 1, "EntityCreated": 2}

    def test_iter_recent_events_pages_newest_first_with_type_filter(self, tmp_path):
        log = EventLog(tmp_path / "recent-pages.jsonl", max_segment_bytes=1)
        log.extend(
            [
                make_event("EntityCreated", {"n": 1}),
                make_event("DocumentRegistered", {"document_id": "urn:doc:1"}),
                make_event("EntityCreated", {"n": 2}),
                make_event("DocumentRegistered", {"document_id": "urn:doc:2"}),
                make_event("EntityCreated", {"n": 3}),
            ]
        )

        events = list(log.iter_recent_events(event_types=("EntityCreated",), batch_size=2))

        assert [(event.sequence, event.payload["n"]) for event in events] == [
            (5, 3),
            (3, 2),
            (1, 1),
        ]

    def test_streaming_reader_does_not_hold_writer_lock(self, tmp_path):
        log = EventLog(tmp_path / "events.jsonl")
        log.extend(make_event("EntityCreated", {"n": i}) for i in range(3))
        reader = log.iter_after_sequence(0)

        assert next(reader).payload["n"] == 0
        log.append(make_event("EntityCreated", {"n": 3}))

        assert [event.payload["n"] for event in reader] == [1, 2]
        assert [event.payload["n"] for event in log.iter_all()] == [0, 1, 2, 3]

    def test_event_id_and_assertion_status_indexes_survive_segment_rolls(self, tmp_path):
        log = EventLog(tmp_path / "indexed.jsonl", max_segment_bytes=1)
        assertion = make_event("AssertionMade", {"assertion_id": "urn:assert:test"})
        document = make_event("DocumentRegistered", {"document_id": "urn:doc:test"})
        retraction = make_event(
            "AssertionSuperseded", {"assertion_id": "urn:assert:test", "reason": "test"}
        )
        log.extend(
            [
                make_event("EntityCreated", {"entity_id": "urn:test:entity"}),
                document,
                assertion,
                retraction,
            ]
        )
        stored = log.read_all()

        assert [log.event_by_id(event.event_id) for event in stored] == stored
        assert log.event_by_id("missing-event") is None
        assert log.has_assertion("urn:assert:test")
        assert log.is_assertion_superseded("urn:assert:test")
        assert not log.is_assertion_superseded("missing-assertion")
        assert log.document_by_id("urn:doc:test").payload["document_id"] == "urn:doc:test"

    def test_event_id_indexes_rebuild_from_existing_segment_metadata(self, tmp_path):
        path = tmp_path / "rebuild-index.jsonl"
        log = EventLog(path, max_segment_bytes=1)
        assertion = make_event("AssertionMade", {"assertion_id": "urn:assert:legacy"})
        log.append(assertion)
        stored = EventLog(path).read_all()[0]
        with sqlite3.connect(log.index_path) as connection:
            connection.execute("DROP TABLE event_offsets")
            connection.execute("DROP TABLE assertion_status")
            connection.execute("DELETE FROM metadata WHERE key = 'event_offset_index'")

        reopened = EventLog(path)
        assert reopened.event_by_id(stored.event_id) == stored
        assert reopened.has_assertion("urn:assert:legacy")

    def test_append_updates_only_changed_segment_metadata(self, tmp_path, monkeypatch):
        log = EventLog(tmp_path / "events.jsonl", max_segment_bytes=1)
        log.extend(make_event("EntityCreated", {"n": i}) for i in range(5))
        statements: list[str] = []
        original_connect = log._connect

        def traced_connect():
            connection = original_connect()
            connection.set_trace_callback(statements.append)
            return connection

        monkeypatch.setattr(log, "_connect", traced_connect)
        log.append(make_event("EntityCreated", {"n": 5}))

        normalized = [statement.lstrip().upper() for statement in statements]
        assert not any(statement.startswith("DELETE FROM SEGMENTS") for statement in normalized)
        assert sum(statement.startswith("INSERT INTO SEGMENTS") for statement in normalized) == 1

    def test_append_uses_bounded_recovery_after_index_initialization(self, tmp_path, monkeypatch):
        log = EventLog(tmp_path / "events.jsonl", max_segment_bytes=1)
        log.extend(make_event("EntityCreated", {"n": i}) for i in range(10))

        def unexpected_full_recovery(_connection):
            raise AssertionError("normal append must not scan every segment")

        monkeypatch.setattr(log, "_recover_files", unexpected_full_recovery)
        log.append(make_event("EntityCreated", {"n": 10}))

        assert log.last_sequence == 11
        latest = log.read_all()[-1]
        assert log.event_by_id(latest.event_id) == latest

    def test_checkpoint_reads_use_sequence_index_without_loading_all_segments(
        self, tmp_path, monkeypatch
    ):
        log = EventLog(tmp_path / "events.jsonl", max_segment_bytes=1)
        log.extend(make_event("EntityCreated", {"n": i}) for i in range(100))

        def unexpected_segment_scan(_connection):
            raise AssertionError("point and suffix reads must use indexed segment ranges")

        monkeypatch.setattr(log, "_segment_rows", unexpected_segment_scan)

        assert log.last_sequence == 100
        assert log.has_data()
        assert [event.sequence for event in log.iter_after_sequence(99)] == [100]

    def test_append_recovers_interrupted_active_segment_rotation(self, tmp_path):
        path = tmp_path / "events.jsonl"
        log = EventLog(path, max_segment_bytes=10_000)
        log.append(make_event("EntityCreated", {"n": 1}))
        committed_bytes = path.stat().st_size

        orphan_archive = path.with_name(log._archive_name(1))
        path.rename(orphan_archive)
        path.write_text('{"uncommitted": true}\n', encoding="utf-8")

        log.append(make_event("EntityCreated", {"n": 2}))

        events = EventLog(path).read_all()
        assert [event.payload["n"] for event in events] == [1, 2]
        assert path.stat().st_size > committed_bytes
        assert not orphan_archive.exists()

    def test_append_removes_uncommitted_segments_after_archived_checkpoint(self, tmp_path):
        path = tmp_path / "events.jsonl"
        log = EventLog(path, max_segment_bytes=1)
        log.append(make_event("EntityCreated", {"n": 1}))
        orphan_archive = path.with_name(log._archive_name(2))
        orphan_archive.write_text("not committed\n", encoding="utf-8")
        path.write_text("also not committed\n", encoding="utf-8")

        log.append(make_event("EntityCreated", {"n": 2}))

        events = EventLog(path).read_all()
        assert [event.payload["n"] for event in events] == [1, 2]

    def test_read_all_empty_when_no_file(self, tmp_path):
        assert EventLog(tmp_path / "missing.jsonl").read_all() == []

    def test_corrupt_line_fails_loudly(self, tmp_path):
        path = tmp_path / "events.jsonl"
        path.write_text('{"broken": true}\n', encoding="utf-8")
        with pytest.raises(ValueError, match="invalid schema_version"):
            EventLog(path).read_all()

    def test_log_is_append_only_by_contract(self, tmp_path):
        """The API surface must not expose update/delete operations."""
        public_api = {name for name in dir(EventLog) if not name.startswith("_")}
        forbidden = {"update", "delete", "truncate", "rewrite", "remove", "pop"}
        assert not public_api & forbidden


class TestSequenceStamping:
    def test_append_stamps_sequential_sequences(self, tmp_path):
        log = EventLog(tmp_path / "events.jsonl")
        for i in range(3):
            log.append(make_event("EntityCreated", {"entity_id": f"urn:x:{i}"}))
        replayed = log.read_all()
        assert [e.sequence for e in replayed] == [1, 2, 3]

    def test_extend_continues_sequence_across_instances(self, tmp_path):
        path = tmp_path / "events.jsonl"
        EventLog(path).extend([make_event("EntityCreated", {"n": 1}) for _ in range(2)])
        EventLog(path).extend([make_event("EntityCreated", {"n": 3}) for _ in range(2)])
        assert [e.sequence for e in EventLog(path).read_all()] == [1, 2, 3, 4]

    def test_reused_writer_refreshes_sequence_after_other_instance_appends(self, tmp_path):
        path = tmp_path / "events.jsonl"
        writer = EventLog(path)
        writer.append(make_event("EntityCreated", {"n": 1}))

        EventLog(path).append(make_event("EntityCreated", {"n": 2}))
        writer.append(make_event("EntityCreated", {"n": 3}))

        assert [e.sequence for e in EventLog(path).read_all()] == [1, 2, 3]

    def test_discontinuity_fails_loudly(self, tmp_path):
        """A record claiming a sequence other than its position is corruption."""
        path = tmp_path / "events.jsonl"
        log = EventLog(path)
        log.extend([make_event("EntityCreated", {"n": i}) for i in range(3)])
        lines = path.read_text(encoding="utf-8").splitlines()
        doctored = json.loads(lines[1])
        doctored["sequence"] = 99  # in-place rewrite simulating tampering
        lines[1] = json.dumps(doctored, ensure_ascii=False, sort_keys=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="sequence discontinuity"):
            log.read_all()


class TestSegmentedTransport:
    def test_roll_preserves_order_and_global_sequence(self, tmp_path):
        path = tmp_path / "log.jsonl"
        log = EventLog(path, max_segment_bytes=1)  # roll every record
        log.extend([make_event("EntityCreated", {"n": i}) for i in range(5)])
        log.append(make_event("EntityCreated", {"n": 5}))

        archives = sorted(tmp_path.glob("log-*.jsonl"))
        assert len(archives) == 6  # each full segment is archived immediately
        replayed = EventLog(path).read_all()
        assert [e.payload["n"] for e in replayed] == list(range(6))
        assert [e.sequence for e in replayed] == [1, 2, 3, 4, 5, 6]

    def test_large_extend_keeps_segments_within_configured_limit(self, tmp_path):
        path = tmp_path / "log.jsonl"
        log = EventLog(path, max_segment_bytes=500)
        log.extend(make_event("EntityCreated", {"n": i, "name": f"entity-{i}"}) for i in range(8))

        sizes = [size for _name, size, _mtime in log.fingerprint()]
        assert len(sizes) > 1
        assert all(size <= 500 for size in sizes)
        assert len(list(log.iter_all())) == 8

    def test_sequence_continues_across_instances_and_rolls(self, tmp_path):
        path = tmp_path / "log.jsonl"
        EventLog(path, max_segment_bytes=1).extend(
            [make_event("EntityCreated", {"n": i}) for i in range(3)]
        )
        EventLog(path, max_segment_bytes=1).append(make_event("EntityCreated", {"n": 3}))
        replayed = EventLog(path).read_all()
        assert [e.sequence for e in replayed] == [1, 2, 3, 4]

    def test_uncommitted_tail_is_skipped_on_read_and_truncated_on_append(self, tmp_path):
        path = tmp_path / "log.jsonl"
        log = EventLog(path)
        log.append(make_event("EntityCreated", {"n": 1}))
        with path.open("a", encoding="utf-8") as handle:
            handle.write('{"event_id": "partial"')  # crash mid-write, no newline

        # read: the partial tail is not a committed record
        replayed = log.read_all()
        assert len(replayed) == 1

        # append: the partial tail is truncated, never concatenated onto
        log.append(make_event("EntityCreated", {"n": 2}))
        replayed = log.read_all()
        assert [e.payload["n"] for e in replayed] == [1, 2]
        assert [e.sequence for e in replayed] == [1, 2]

    def test_concurrent_writer_is_rejected_not_interleaved(self, tmp_path):
        import fcntl

        path = tmp_path / "log.jsonl"
        log = EventLog(path)
        lock_handle = log.lock_path.open("a+")
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(EventLogLocked, match="another writer holds"):
                log.append(make_event("EntityCreated", {"n": 1}))
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
            lock_handle.close()
        # after the lock is released, appending works
        log.append(make_event("EntityCreated", {"n": 1}))
        assert len(log.read_all()) == 1

    def test_batch_is_idempotent_and_rejects_key_reuse(self, tmp_path):
        log = EventLog(tmp_path / "events.jsonl")
        key = "ingest:registry:record-17:v3"
        fingerprint = "f" * 64
        original = log.commit(
            [
                make_event("EntityCreated", {"entity_id": "urn:x:one"}),
                make_event("AssertionMade", {"assertion_id": "urn:assert:one"}),
            ],
            idempotency_key=key,
            request_fingerprint=fingerprint,
        )
        retry = log.commit(
            [
                make_event("EntityCreated", {"entity_id": "urn:x:one"}),
                make_event("AssertionMade", {"assertion_id": "urn:assert:one"}),
            ],
            idempotency_key=key,
            request_fingerprint=fingerprint,
        )

        assert not original.duplicate
        assert retry.duplicate
        assert retry.events == original.events
        assert [event.sequence for event in log.read_all()] == [1, 2]
        with pytest.raises(ValueError, match="different request"):
            log.commit(
                [make_event("EntityCreated", {"entity_id": "urn:x:other"})],
                idempotency_key=key,
                request_fingerprint="different",
            )

    def test_sequence_allocator_does_not_rescan_after_index_initialization(
        self, tmp_path, monkeypatch
    ):
        log = EventLog(tmp_path / "events.jsonl")
        log.append(make_event("EntityCreated", {"n": 1}))

        def unexpected_scan():
            raise AssertionError("legacy scan should run only once")

        monkeypatch.setattr(log, "_scan_legacy_segments", unexpected_scan)
        log.append(make_event("EntityCreated", {"n": 2}))
        assert [event.sequence for event in log.read_all()] == [1, 2]

    def test_disk_full_does_not_publish_a_partial_batch(self, tmp_path, monkeypatch):
        log = EventLog(tmp_path / "events.jsonl")
        log.append(make_event("EntityCreated", {"n": 1}))
        original_write = log._write_bytes
        writes = 0

        def fail_on_second_write(handle, data):
            nonlocal writes
            writes += 1
            if writes == 2:
                raise OSError(errno.ENOSPC, "No space left on device")
            original_write(handle, data)

        monkeypatch.setattr(log, "_write_bytes", fail_on_second_write)
        with pytest.raises(OSError) as exc_info:
            log.extend(
                [
                    make_event("EntityCreated", {"n": 2}),
                    make_event("EntityCreated", {"n": 3}),
                ]
            )
        assert exc_info.value.errno == errno.ENOSPC
        assert [event.payload["n"] for event in log.read_all()] == [1]
        monkeypatch.setattr(log, "_write_bytes", original_write)
        log.append(make_event("EntityCreated", {"n": 4}))
        assert [event.sequence for event in log.read_all()] == [1, 2]

    def test_fsync_failure_after_write_recovers_previous_commit(self, tmp_path, monkeypatch):
        log = EventLog(tmp_path / "events.jsonl")
        log.append(make_event("EntityCreated", {"n": 1}))
        original_fsync = log._fsync_file
        calls = 0

        def fail_once(handle):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError(errno.EIO, "simulated crash before fsync")
            original_fsync(handle)

        monkeypatch.setattr(log, "_fsync_file", fail_once)
        with pytest.raises(OSError, match="simulated crash"):
            log.extend(
                [
                    make_event("EntityCreated", {"n": 2}),
                    make_event("EntityCreated", {"n": 3}),
                ]
            )
        assert [event.payload["n"] for event in log.read_all()] == [1]
        log.append(make_event("EntityCreated", {"n": 4}))
        assert [event.payload["n"] for event in log.read_all()] == [1, 4]
        assert [event.sequence for event in log.read_all()] == [1, 2]

    def test_failed_batch_that_rotated_segment_restores_old_active(self, tmp_path, monkeypatch):
        log = EventLog(tmp_path / "events.jsonl", max_segment_bytes=180)
        log.append(make_event("EntityCreated", {"n": 1}))
        before = log.read_all()
        original_write = log._write_bytes
        writes = 0

        def fail_on_second_write(handle, data):
            nonlocal writes
            writes += 1
            if writes == 2:
                raise OSError(errno.ENOSPC, "simulated disk full after rotation")
            original_write(handle, data)

        monkeypatch.setattr(log, "_write_bytes", fail_on_second_write)
        with pytest.raises(OSError, match="disk full"):
            log.extend(
                [
                    make_event("EntityCreated", {"n": 2, "long": "x" * 100}),
                    make_event("EntityCreated", {"n": 3, "long": "y" * 100}),
                ]
            )
        assert log.read_all() == before
        log.append(make_event("EntityCreated", {"n": 4}))
        assert [event.sequence for event in log.read_all()] == [1, 2]

    def test_max_segment_bytes_must_be_positive(self, tmp_path):
        with pytest.raises(ValueError, match="max_segment_bytes"):
            EventLog(tmp_path / "log.jsonl", max_segment_bytes=0)


class TestUpcasters:
    def test_legacy_v1_record_upcasts_on_replay(self, tmp_path):
        """A pre-v2 log line (no valid_at/sequence) still replays correctly."""
        path = tmp_path / "events.jsonl"
        legacy = {
            "event_id": "deadbeef" * 4,
            "event_type": "EntityCreated",
            "schema_version": 1,
            "occurred_at": "2026-08-01T00:00:00Z",
            "payload": {"entity_id": "urn:x:legacy", "name": "Legacy"},
        }
        path.write_text(json.dumps(legacy) + "\n", encoding="utf-8")
        events = EventLog(path).read_all()
        assert len(events) == 1
        assert events[0].schema_version == SCHEMA_VERSION
        assert events[0].valid_at is None
        assert events[0].sequence is None  # falls back to physical position
        assert events[0].payload["entity_id"] == "urn:x:legacy"

    def test_mixed_legacy_and_current_log_replays_in_order(self, tmp_path):
        path = tmp_path / "events.jsonl"
        log = EventLog(path)
        log.append(make_event("EntityCreated", {"n": "current-1"}))
        legacy = {
            "event_id": "cafebabe" * 4,
            "event_type": "LocationObserved",
            "schema_version": 1,
            "occurred_at": "2026-08-01T00:00:00Z",
            "payload": {"entity_id": "urn:x:legacy", "location_uri": "urn:world:location:l"},
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(legacy) + "\n")
        # Simulate an old append-only log that was written without the new
        # metadata sidecar. The next writer performs the one-time migration.
        log.index_path.unlink()
        EventLog(path).append(make_event("EntityCreated", {"n": "current-2"}))
        replayed = EventLog(path).read_all()
        assert [e.payload.get("n") for e in replayed] == ["current-1", None, "current-2"]
        assert [e.schema_version for e in replayed] == [SCHEMA_VERSION] * 3

    def test_v2_assertion_record_upcasts_predicate_to_predicate_iri(self, tmp_path):
        """A v2 ``AssertionMade`` record replays with the relation as an IRI.

        v2 carried a bare relation name that the RDF mapping could not place in
        the graph; the upcaster resolves it against the core vocabulary, so the
        ledger and the mapping see one shape regardless of when the log was
        written.
        """
        path = tmp_path / "events.jsonl"
        legacy = {
            "event_id": "a11ce5ed" * 4,
            "event_type": "AssertionMade",
            "schema_version": 2,
            "occurred_at": "2026-08-01T00:00:00Z",
            "sequence": 1,
            "payload": {
                "assertion_id": "urn:assert:legacy",
                "subject_id": "urn:world:entity:legacy",
                "predicate": "locatedAt",
                "object": {"kind": "location", "value": "urn:world:location:l"},
                "valid_from": "2026-08-01T00:00:00Z",
                "valid_to": None,
                "source_ids": ["urn:doc:1"],
                "confidence": None,
                "supersedes": None,
            },
        }
        path.write_text(json.dumps(legacy) + "\n", encoding="utf-8")
        events = EventLog(path).read_all()
        assert events[0].schema_version == SCHEMA_VERSION
        assert events[0].payload["predicate_iri"] == CORE_ONTOLOGY_NS + "locatedAt"
        assert "predicate" not in events[0].payload

    def test_v2_literal_object_gains_explicit_type_on_upcast(self, tmp_path):
        """Pre-typed v2 literals become ``xsd:string`` with no language tag.

        v2 recorded only the lexical form, so ``"250"`` was ambiguous. The
        upcast states the type once so every v3 reader sees the same thing the
        writer meant.
        """
        path = tmp_path / "events.jsonl"
        legacy = {
            "event_id": "c0ffee" + "0" * 26,
            "event_type": "AssertionMade",
            "schema_version": 2,
            "occurred_at": "2026-08-01T00:00:00Z",
            "payload": {
                "assertion_id": "urn:assert:legacy-literal",
                "subject_id": "urn:world:entity:legacy",
                "predicate": "memberOf",
                "object": {"kind": "literal", "value": "Alpha"},
                "valid_from": "2026-08-01T00:00:00Z",
                "source_ids": ["urn:doc:1"],
                "confidence": None,
            },
        }
        path.write_text(json.dumps(legacy) + "\n", encoding="utf-8")
        events = EventLog(path).read_all()
        obj = events[0].payload["object"]
        assert obj == {
            "kind": "literal",
            "value": "Alpha",
            "datatype_iri": DEFAULT_LITERAL_DATATYPE,
            "language": None,
        }

    def test_v2_unknown_legacy_predicate_is_rejected(self):
        """An unknown bare relation name fails loudly instead of inventing an IRI."""
        record = {
            "event_id": "badbad" + "0" * 26,
            "event_type": "AssertionMade",
            "schema_version": 2,
            "occurred_at": "2026-08-01T00:00:00Z",
            "payload": {
                "assertion_id": "urn:assert:unknown-relation",
                "subject_id": "urn:world:entity:legacy",
                "predicate": "someRandomRelation",
                "object": {"kind": "entity", "value": "urn:world:entity:x"},
                "valid_from": "2026-08-01T00:00:00Z",
                "source_ids": ["urn:doc:1"],
            },
        }
        with pytest.raises(ValueError, match="unknown legacy predicate"):
            event_from_dict(record)

    def test_v2_entity_record_gains_source_record_metadata(self):
        """Legacy entities gain stable identity metadata during the v6 upcast."""
        record = {
            "event_id": "beef" * 8,
            "event_type": "EntityCreated",
            "schema_version": 2,
            "occurred_at": "2026-08-01T00:00:00Z",
            "payload": {"entity_id": "urn:x:1", "predicate": "not-a-relation"},
        }
        event = event_from_dict(record)
        assert event.schema_version == SCHEMA_VERSION
        assert event.payload["entity_id"] == "urn:x:1"
        assert event.payload["predicate"] == "not-a-relation"
        assert event.payload["source_id"] == "urn:source:legacy"
        assert event.payload["source_record_id"].startswith("event:")
        assert event.payload["source_record_key"].startswith("urn:source-record:")
        assert len(event.payload["content_hash"]) == 64

    def test_upcasters_table_covers_all_historical_versions(self):
        from foundry.events import UPCASTERS

        # every version below the current one must have a forward path,
        # otherwise old logs silently become unreadable
        assert {1} <= set(UPCASTERS)
        assert SCHEMA_VERSION - 1 in UPCASTERS


def test_content_sha256_hashes_all_segments_and_changes_for_same_size_content(tmp_path):
    from hashlib import sha256
    from pathlib import Path

    first = EventLog(tmp_path / "first.jsonl", max_segment_bytes=1)
    first.extend(
        [
            make_event("EntityCreated", {"name": "AAAA"}),
            make_event("EntityCreated", {"name": "BBBB"}),
        ]
    )
    snapshot = first.content_sha256()
    paths = [path for path, _size, _mtime in first.fingerprint()]
    data = b"".join(Path(path).read_bytes() for path in paths)
    assert snapshot["size_bytes"] == len(data)
    assert snapshot["sha256"] == sha256(data).hexdigest()
    assert snapshot["last_sequence"] == 2
    archive = Path(paths[0])
    archive.write_bytes(archive.read_bytes().replace(b"AAAA", b"CCCC"))
    changed = first.content_sha256()
    assert changed["size_bytes"] == snapshot["size_bytes"]
    assert changed["sha256"] != snapshot["sha256"]
