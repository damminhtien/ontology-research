"""Immutable domain events and an append-only event log.

Canonical knowledge changes are recorded as facts-on-a-log: events are never
mutated or deleted in place; corrections are new events that supersede older
ones. This module defines the event contract (versioned in the root ``VERSION``
file, history in ``CHANGELOG-DATA.md``) and a JSONL-backed append-only store.
The store is deliberately boring so the transport can be swapped for a
Kafka-style stream later without touching the payload contract.

Invariant: once appended, bytes in the log file are never rewritten.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from foundry.namespaces import DEFAULT_LITERAL_DATATYPE, resolve_legacy_predicate
from foundry.provenance import (
    content_sha256,
    normalize_evidence,
    normalize_source_id,
    normalize_source_ids,
    stable_source_record_key,
)
from foundry.versioning import EVENT_SCHEMA_VERSION

EVENT_TYPE_ENTITY_CREATED = "EntityCreated"
EVENT_TYPE_LOCATION_OBSERVED = "LocationObserved"
EVENT_TYPE_ENTITY_MERGED = "EntityMerged"
EVENT_TYPE_EXTERNAL_ID_BOUND = "ExternalIdBound"
EVENT_TYPE_SOURCE_RECORD_MATCHED = "SourceRecordMatched"
EVENT_TYPE_ENTITY_CANNOT_LINK = "EntityCannotLinkAsserted"
EVENT_TYPE_REVIEW_QUEUED = "ResolutionReviewQueued"
EVENT_TYPE_REVIEW_RESOLVED = "ResolutionReviewResolved"
EVENT_TYPE_ENTITY_SPLIT = "EntitySplit"
EVENT_TYPE_DOCUMENT_REGISTERED = "DocumentRegistered"
EVENT_TYPE_ASSERTION_MADE = "AssertionMade"
EVENT_TYPE_ASSERTION_SUPERSEDED = "AssertionSuperseded"
EVENT_TYPE_SENSOR_REGISTERED = "SensorRegistered"
EVENT_TYPE_OBSERVATION_RECORDED = "ObservationRecorded"
EVENT_TYPE_TRACK_OBSERVED = "TrackObserved"

EVENT_TYPES = frozenset(
    {
        EVENT_TYPE_ENTITY_CREATED,
        EVENT_TYPE_ENTITY_MERGED,
        EVENT_TYPE_EXTERNAL_ID_BOUND,
        EVENT_TYPE_SOURCE_RECORD_MATCHED,
        EVENT_TYPE_ENTITY_CANNOT_LINK,
        EVENT_TYPE_REVIEW_QUEUED,
        EVENT_TYPE_REVIEW_RESOLVED,
        EVENT_TYPE_ENTITY_SPLIT,
        EVENT_TYPE_DOCUMENT_REGISTERED,
        EVENT_TYPE_ASSERTION_MADE,
        EVENT_TYPE_ASSERTION_SUPERSEDED,
        EVENT_TYPE_SENSOR_REGISTERED,
        EVENT_TYPE_OBSERVATION_RECORDED,
        EVENT_TYPE_TRACK_OBSERVED,
    }
)


def utc_now_iso() -> str:
    """Return the current UTC instant as an xsd:dateTime lexical form."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class SemanticEvent:
    """A single immutable canonical fact.

    Attributes:
        event_id: Unique identifier (uuid4 hex) assigned at creation time.
        event_type: Discriminator, one of ``EVENT_TYPES``.
        schema_version: Payload contract version the event was written with.
        occurred_at: Record time — the UTC instant the event entered the log
            (xsd:dateTime form). This is when *we* learned the fact, not when
            it held in the world; see ``valid_at``.
        payload: Event-specific fields; must only contain JSON-serializable values.
        valid_at: Valid time — the instant the fact holds in the real world
            (e.g. when the location was actually occupied). ``None`` means the
            valid time coincides with the record time. Distinguishing the two
            matters for out-of-band or retrospective facts.
        sequence: 1-based position in the log, assigned by :class:`EventLog`
            on append. ``None`` only for records read from legacy pre-v2
            logs, where consumers fall back to the physical line position.
    """

    event_id: str
    event_type: str
    schema_version: int
    occurred_at: str
    payload: dict[str, Any]
    valid_at: str | None = None
    sequence: int | None = None
    idempotency_key: str | None = None
    request_fingerprint: str | None = None
    operation_event_count: int | None = None


def make_event(
    event_type: str,
    payload: dict[str, Any],
    *,
    valid_at: str | None = None,
) -> SemanticEvent:
    """Build a new event with a fresh id, timestamp and current schema version.

    Args:
        event_type: One of ``EVENT_TYPES``.
        payload: Event-specific fields.
        valid_at: Valid time of the fact; omit when the fact holds now.

    Raises:
        ValueError: If ``event_type`` is not a known event type.
    """
    if event_type not in EVENT_TYPES:
        raise ValueError(
            f"unknown event type {event_type!r}; expected one of {sorted(EVENT_TYPES)}"
        )
    normalized_payload = dict(payload)
    if normalized_payload.get("source_id"):
        normalized_payload["source_id"] = normalize_source_id(normalized_payload["source_id"])
    if "source_ids" in normalized_payload:
        normalized_payload["source_ids"] = list(
            normalize_source_ids(normalized_payload["source_ids"])
        )
    if event_type == EVENT_TYPE_ASSERTION_MADE and normalized_payload.get("evidence") is not None:
        sources, evidence = normalize_evidence(
            normalized_payload.get("source_ids") or (), normalized_payload["evidence"]
        )
        normalized_payload["source_ids"] = list(sources)
        normalized_payload["evidence"] = list(evidence)
    return SemanticEvent(
        event_id=uuid.uuid4().hex,
        event_type=event_type,
        schema_version=EVENT_SCHEMA_VERSION,
        occurred_at=utc_now_iso(),
        payload=normalized_payload,
        valid_at=valid_at,
    )


def event_to_dict(event: SemanticEvent) -> dict[str, Any]:
    """Serialize an event to a plain dictionary for JSON transport."""
    return asdict(event)


def _upcast_v1_to_v2(data: dict[str, Any]) -> dict[str, Any]:
    """v1 → v2: add the valid-time header and the log sequence field.

    v1 records carry neither field: ``valid_at`` becomes ``None`` (the v1
    contract had a single timestamp) and ``sequence`` stays ``None`` so
    readers fall back to the physical line position of the append-only file.
    """
    data = dict(data)
    data["schema_version"] = 2
    data["valid_at"] = None
    data["sequence"] = None
    return data


def _upcast_v2_to_v3(data: dict[str, Any]) -> dict[str, Any]:
    """v2 → v3: ``AssertionMade`` payload carries the semantic contract.

    v2 recorded the relation as a bare name (``locatedAt``) which the RDF
    mapping could not place in the graph — two assertions differing only in
    their relation mapped to identical RDF. v3 records the absolute property
    IRI (``…/ontology/core#locatedAt``) instead, and states a literal object's
    type explicitly (``datatype_iri`` XOR ``language``, ``xsd:string`` by
    default) so ``"250"`` no longer loses whether it was a string or a number.

    The v2 bare name is mapped through :data:`LEGACY_PREDICATE_IRIS` — an
    explicit table, never ``core#<name>`` for whatever name the record happens
    to carry. An unknown legacy name raises: failing loudly beats silently
    fabricating a relation IRI that no release ever declared.

    Only the payload of ``AssertionMade`` changes; every other event type just
    advances its version marker.

    Raises:
        ValueError: On a v2 ``AssertionMade`` carrying a bare relation name
            outside the legacy table, or a malformed object.
    """
    data = dict(data)
    data["schema_version"] = 3
    if data.get("event_type") == EVENT_TYPE_ASSERTION_MADE:
        payload = dict(data.get("payload") or {})
        predicate = payload.pop("predicate", None)
        if isinstance(predicate, str) and "predicate_iri" not in payload:
            payload["predicate_iri"] = resolve_legacy_predicate(predicate)

        obj = dict(payload.get("object") or {})
        if obj.get("kind") == "literal":
            obj.setdefault("datatype_iri", DEFAULT_LITERAL_DATATYPE)
            obj.setdefault("language", None)
        payload["object"] = obj
        data["payload"] = payload
    return data


def _upcast_v3_to_v4(data: dict[str, Any]) -> dict[str, Any]:
    """v3 → v4: use generic assertions and normalize temporal/provenance data.

    Historical ``LocationObserved`` records become ``AssertionMade`` records
    with the original event ID and sequence. Their assertion IDs are derived
    from the immutable event ID, so repeated replay produces the same claim.
    Unresolved subjects stay typed references in the payload and never become
    canonical entities. Observation events retain their position and typed
    measurement slots for the ``ObservationResult`` projection.
    """
    data = dict(data)
    data["schema_version"] = 4
    event_type = data.get("event_type")
    payload = dict(data.get("payload") or {})

    if event_type == EVENT_TYPE_LOCATION_OBSERVED:
        event_id = str(data.get("event_id", ""))
        entity_id = payload.get("entity_id") or ""
        subject_ref = None
        if not entity_id:
            from foundry.namespaces import pending_reference_iri

            surface_form = str(payload.get("entity_ref") or "").strip()
            subject_ref = {
                "reference_id": pending_reference_iri(surface_form),
                "surface_form": surface_form,
                "entity_type": payload.get("entity_type"),
            }
        source_ids, evidence = normalize_evidence(payload.get("source_ids") or ())
        payload = {
            "assertion_id": f"urn:assert:legacy:{event_id}",
            "subject_id": entity_id,
            "subject_ref": subject_ref,
            "predicate_iri": "https://damminhtien.github.io/ontology-research/ontology/core#locatedAt",
            "object": {"kind": "location", "value": payload["location_uri"]},
            "valid_from": payload.get("valid_from") or data.get("occurred_at"),
            "valid_until": None,
            "source_ids": list(source_ids),
            "evidence": list(evidence),
            "confidence": payload.get("confidence"),
            "supersedes": None,
        }
        data["event_type"] = EVENT_TYPE_ASSERTION_MADE
    elif event_type == EVENT_TYPE_ASSERTION_MADE:
        if "valid_until" not in payload:
            payload["valid_until"] = payload.pop("valid_to", None)
        source_ids, evidence = normalize_evidence(
            payload.get("source_ids") or (), payload.get("evidence")
        )
        payload["source_ids"] = list(source_ids)
        payload["evidence"] = list(evidence)
        payload.setdefault("subject_ref", None)
    elif event_type == EVENT_TYPE_OBSERVATION_RECORDED:
        payload.setdefault("position_uri", payload.pop("location_uri", None))
        payload.setdefault("measurements", [])
        source_ids, evidence = normalize_evidence(
            payload.get("source_ids") or (), payload.get("evidence")
        )
        payload["source_ids"] = list(source_ids)
        payload["evidence"] = list(evidence)
        payload.setdefault(
            "observation_result_id", f"urn:observation-result:{data.get('event_id', '')}"
        )
    else:
        if "source_ids" in payload:
            payload["source_ids"] = list(normalize_source_ids(payload["source_ids"]))
        if payload.get("source_id"):
            from foundry.provenance import normalize_source_id

            payload["source_id"] = normalize_source_id(payload["source_id"])

    data["payload"] = payload
    return data


def _upcast_v4_to_v5(data: dict[str, Any]) -> dict[str, Any]:
    """v4 → v5: add optional durable-operation idempotency metadata."""
    data = dict(data)
    data["schema_version"] = 5
    data.setdefault("idempotency_key", None)
    data.setdefault("request_fingerprint", None)
    data.setdefault("operation_event_count", None)
    return data


def _upcast_v5_to_v6(data: dict[str, Any]) -> dict[str, Any]:
    """v5 → v6: make document lineage and assertion time/score semantics explicit."""
    data = dict(data)
    data["schema_version"] = 6
    payload = dict(data.get("payload") or {})
    event_type = data.get("event_type")
    if event_type == EVENT_TYPE_ASSERTION_MADE:
        payload["recorded_at"] = payload.get("recorded_at") or data.get("occurred_at")
        if "model_score" not in payload:
            payload["model_score"] = payload.pop("confidence", None)
        else:
            payload.pop("confidence", None)
        payload.setdefault("evidence_quality", "unknown")
        payload.setdefault("status", "asserted")
    elif event_type == EVENT_TYPE_DOCUMENT_REGISTERED:
        source_system = str(payload.get("source_system") or "legacy")
        source_id = normalize_source_id(str(payload.get("source_id") or source_system))
        record_id = str(
            payload.get("source_record_id") or payload.get("uri") or payload["document_id"]
        )
        if not payload.get("content_hash"):
            stable_content = json.dumps(
                {
                    "uri": payload.get("uri"),
                    "title": payload.get("title"),
                    "content_ref": payload.get("content_ref"),
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            payload["content_hash"] = content_sha256(stable_content)
        payload.setdefault("source_id", source_id)
        payload.setdefault("source_record_id", record_id)
        payload.setdefault("source_record_key", stable_source_record_key(source_id, record_id))
        payload.setdefault("recorded_at", payload.get("registered_at") or data.get("occurred_at"))
    elif event_type == EVENT_TYPE_ENTITY_CREATED:
        raw_source_id = payload.get("source_id")
        source_id = normalize_source_id(str(raw_source_id or "legacy"))
        record_id = str(payload.get("source_record_id") or f"event:{data.get('event_id', '')}")
        payload.setdefault("source_id", source_id)
        payload.setdefault("source_record_id", record_id)
        payload.setdefault("source_record_key", stable_source_record_key(source_id, record_id))
        if not payload.get("content_hash"):
            stable_content = json.dumps(
                {
                    key: payload.get(key)
                    for key in ("entity_type", "name", "name_aliases", "external_ids")
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            payload["content_hash"] = content_sha256(stable_content)
    data["payload"] = payload
    return data


#: Upcast chain: maps a record's schema version to the function rewriting it
#: one version forward. Every historical version must stay registered here —
#: removing one breaks replay of logs written under it.
UPCASTERS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    1: _upcast_v1_to_v2,
    2: _upcast_v2_to_v3,
    3: _upcast_v3_to_v4,
    4: _upcast_v4_to_v5,
    5: _upcast_v5_to_v6,
}


def _upcast(data: dict[str, Any]) -> dict[str, Any]:
    """Rewrite a record forward to the current schema version.

    Raises:
        ValueError: If the record is newer than the supported version or has
            no registered upcast path.
    """
    try:
        version = int(data["schema_version"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid schema_version {data.get('schema_version')!r}") from exc
    if version > EVENT_SCHEMA_VERSION:
        raise ValueError(
            f"event schema version {version} is newer than supported {EVENT_SCHEMA_VERSION}"
        )
    while version != EVENT_SCHEMA_VERSION:
        upcast = UPCASTERS.get(version)
        if upcast is None:
            raise ValueError(f"no upcast path from schema version {version}")
        data = upcast(data)
        version = int(data["schema_version"])
    return data


def event_from_dict(data: dict[str, Any]) -> SemanticEvent:
    """Rebuild an event from its dictionary form.

    Records written under older schema versions are upcast forward; this is
    the only sanctioned migration mechanism for the log (records are never
    rewritten in place — ADR-0002).

    Raises:
        ValueError: If required fields are missing, the record is invalid, or
            no upcast path exists.
    """
    data = _upcast(data)
    try:
        sequence = data.get("sequence")
        event = SemanticEvent(
            event_id=data["event_id"],
            event_type=data["event_type"],
            schema_version=int(data["schema_version"]),
            occurred_at=data["occurred_at"],
            payload=dict(data["payload"]),
            valid_at=data.get("valid_at"),
            sequence=int(sequence) if sequence is not None else None,
            idempotency_key=data.get("idempotency_key"),
            request_fingerprint=data.get("request_fingerprint"),
            operation_event_count=(
                int(data["operation_event_count"])
                if data.get("operation_event_count") is not None
                else None
            ),
        )
    except KeyError as exc:
        raise ValueError(f"event record missing field: {exc}") from exc

    if event.event_type not in EVENT_TYPES:
        raise ValueError(f"unknown event type {event.event_type!r}")
    return event


class EventLogLocked(RuntimeError):
    """Raised when another process holds the log's writer lock."""


class IdempotencyKeyConflict(ValueError):
    """Raised when one idempotency key is reused for a different request."""


@dataclass(frozen=True)
class AppendResult:
    """The events committed by an append operation."""

    events: tuple[SemanticEvent, ...]
    duplicate: bool


class EventLog:
    """Append-only JSONL event store with segmented, single-writer transport.

    Storage layout for a log bound to ``path`` (the *base*, e.g.
    ``data/production.jsonl``):

    - the base file is the **active segment** — appends land here;
    - when the active segment reaches ``max_segment_bytes``, or before the
      next record would exceed it, the segment is renamed to
      ``<stem>-000001.jsonl``, ``<stem>-000002.jsonl``, … (ordered archives)
      and a fresh base file takes over; reads visit archives oldest-first,
      the base last;
    - ``sequence`` is a global 1-based offset across all segments, so the log
      can be replayed, checkpointed and verified as one logical stream.

    Write discipline:

    - a writer holds an exclusive ``flock`` on ``<path>.lock`` for the whole
      append batch; a second concurrent writer fails fast with
      :class:`EventLogLocked` instead of interleaving lines;
    - a batch may span segments; each completed segment and the final active
      segment are flushed and ``fsync``-ed before the call returns — a reported
      success survives a crash;
    - a trailing unterminated line (crash mid-write) is not a committed
      record: reads skip it and the next append truncates it.

    There is no update or delete operation by design — history is immutable
    and corrections are new events that supersede earlier ones (ADR-0002).
    """

    #: Rolled archives keep this many digits between stem and suffix.
    ARCHIVE_DIGITS = 6

    def __init__(self, path: Path, *, max_segment_bytes: int = 32 * 1024 * 1024) -> None:
        """Bind the log to ``path``; files are created on first append.

        Args:
            path: Base path of the log (the active segment).
            max_segment_bytes: Maximum segment size, except when one record by
                itself exceeds the limit.
        """
        if max_segment_bytes < 1:
            raise ValueError("max_segment_bytes must be >= 1")
        self._path = path
        self._max_segment_bytes = max_segment_bytes
        self._next_seq: int | None = None
        self._index_ready = False
        self._index_ready_lock = threading.Lock()

    @property
    def path(self) -> Path:
        """Base path of the log (the active segment)."""
        return self._path

    @property
    def lock_path(self) -> Path:
        """Writer lock file guarding append batches."""
        return self._path.with_suffix(self._path.suffix + ".lock")

    @property
    def index_path(self) -> Path:
        """Sidecar containing durable sequence and commit metadata."""
        return self._path.with_suffix(self._path.suffix + ".index.sqlite3")

    # -- segment layout ------------------------------------------------------

    def _archives(self) -> list[Path]:
        """Rolled archive segments in replay order (oldest first)."""
        parent = self._path.parent
        if not parent.exists():
            return []
        prefix = f"{self._path.stem}-"
        digits = self.ARCHIVE_DIGITS
        candidates = parent.glob(f"{prefix}[0-9]*{self._path.suffix}")
        return sorted(
            (p for p in candidates if p.stem[len(prefix) :].isdigit()),
            key=lambda p: (len(p.stem) != len(prefix) + digits, p.name),
        )

    def _segments(self) -> list[Path]:
        """All segment files in replay order (archives, then the active base)."""
        segments = self._archives()
        if self._path.exists():
            segments.append(self._path)
        return segments

    def has_data(self) -> bool:
        """Return whether any event has crossed the durable commit point."""
        return self._read_index_value("SELECT 1 FROM segments LIMIT 1", ()) is not None

    def fingerprint(self) -> tuple[tuple[str, int, int], ...]:
        """Return segment paths, sizes, and mtimes in replay order.

        Consumers use this to invalidate projections when an archive is
        created or the active segment grows.
        """
        fingerprint = []
        for filename, _size, _first, _last in self._indexed_segments():
            segment = self._path.parent / filename
            stat = segment.stat()
            fingerprint.append((segment.as_posix(), stat.st_size, stat.st_mtime_ns))
        return tuple(fingerprint)

    def _read_lock(self):
        """Acquire a shared lock so readers cannot race a segment rename."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.lock_path.open("a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
        return handle

    def _archive_name(self, number: int) -> str:
        """Return the filename for an archived segment number."""
        return f"{self._path.stem}-{number:0{self.ARCHIVE_DIGITS}d}{self._path.suffix}"

    def _connect(self) -> sqlite3.Connection:
        """Open the metadata index with full SQLite durability."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        initialize = not self.index_path.exists()
        connection = sqlite3.connect(self.index_path, timeout=30.0)
        connection.execute("PRAGMA synchronous=FULL")
        if initialize:
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.execute(
                """CREATE TABLE segments (
                       order_index INTEGER PRIMARY KEY,
                       filename TEXT NOT NULL UNIQUE,
                       committed_bytes INTEGER NOT NULL,
                       first_sequence INTEGER NOT NULL,
                       last_sequence INTEGER NOT NULL
                   )"""
            )
            connection.execute(
                "CREATE TABLE event_ids (event_id TEXT PRIMARY KEY, sequence INTEGER NOT NULL)"
            )
            connection.execute(
                """CREATE TABLE idempotency (
                       key TEXT PRIMARY KEY,
                       fingerprint TEXT NOT NULL,
                       first_sequence INTEGER NOT NULL,
                       last_sequence INTEGER NOT NULL,
                       events_json TEXT NOT NULL
                   )"""
            )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS event_offsets (
                   event_id TEXT PRIMARY KEY,
                   sequence INTEGER NOT NULL,
                   filename TEXT NOT NULL,
                   byte_offset INTEGER NOT NULL,
                   byte_length INTEGER NOT NULL,
                   event_type TEXT NOT NULL
               )"""
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS event_offsets_by_sequence ON event_offsets(sequence)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS event_offsets_by_type_sequence "
            "ON event_offsets(event_type, sequence DESC)"
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS assertion_status (
                   assertion_id TEXT PRIMARY KEY,
                   is_superseded INTEGER NOT NULL DEFAULT 0,
                   superseded_by TEXT
               )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS assertion_events (
                   assertion_id TEXT PRIMARY KEY,
                   event_id TEXT NOT NULL
               )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS document_ids (
                   document_id TEXT PRIMARY KEY,
                   event_id TEXT NOT NULL
               )"""
        )
        return connection

    @staticmethod
    def _fsync_file(handle) -> None:
        """Flush a file object to stable storage."""
        handle.flush()
        os.fsync(handle.fileno())

    @staticmethod
    def _write_bytes(handle, data: bytes) -> None:
        """Write a complete byte sequence or fail on a short write."""
        written = handle.write(data)
        if written != len(data):
            raise OSError(f"short event-log write: {written} of {len(data)} bytes")

    def _fsync_directory(self) -> None:
        """Persist directory entry changes such as segment rotation."""
        descriptor = os.open(self._path.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _scan_legacy_segments(self) -> list[tuple[str, int, int, int]]:
        """One-time scan to initialize metadata for a pre-index event log."""
        result: list[tuple[str, int, int, int]] = []
        sequence = 0
        for segment in self._segments():
            raw = segment.read_bytes()
            if not raw.endswith(b"\n"):
                if segment != self._path:
                    raise ValueError(f"archived segment has an unterminated tail: {segment}")
                raw = raw[: raw.rfind(b"\n") + 1]
                with segment.open("r+b") as handle:
                    handle.truncate(len(raw))
                    self._fsync_file(handle)
            first_sequence = sequence + 1
            for line_number, raw_line in enumerate(raw.splitlines(keepends=True), start=1):
                sequence += 1
                try:
                    event = event_from_dict(json.loads(raw_line))
                except (ValueError, json.JSONDecodeError) as exc:
                    raise ValueError(f"{segment}:{line_number}: {exc}") from exc
                if event.sequence is not None and event.sequence != sequence:
                    raise ValueError(
                        f"{segment}:{line_number}: sequence discontinuity: "
                        f"record claims {event.sequence}, physical position is {sequence}"
                    )
            if raw:
                result.append((segment.name, len(raw), first_sequence, sequence))
        return result

    @staticmethod
    def _iter_segment_event_rows(
        path: Path, segments: Iterable[tuple[str, int, int, int]]
    ) -> Iterator[tuple[SemanticEvent, str, int, int]]:
        """Stream events with their byte offsets inside committed segments."""
        for filename, size, first, _last in segments:
            with (path.parent / filename).open("rb") as handle:
                remaining = size
                byte_offset = 0
                sequence = first - 1
                while remaining:
                    raw = handle.readline(remaining)
                    if not raw.endswith(b"\n"):
                        raise ValueError(f"committed event record is truncated in {filename}")
                    sequence += 1
                    event = event_from_dict(json.loads(raw))
                    if event.sequence is not None and event.sequence != sequence:
                        raise ValueError(
                            f"sequence discontinuity in {filename}: "
                            f"record claims {event.sequence}, expected {sequence}"
                        )
                    if event.sequence is None:
                        event = replace(event, sequence=sequence)
                    yield event, filename, byte_offset, len(raw)
                    remaining -= len(raw)
                    byte_offset += len(raw)

    @staticmethod
    def _index_domain_events(
        connection: sqlite3.Connection, events: Iterable[SemanticEvent]
    ) -> None:
        """Batch assertion and document lookup indexes into a few SQL calls."""
        assertion_ids = []
        assertion_events = []
        superseded = []
        retracted = []
        documents = []
        for event in events:
            payload = event.payload
            if event.event_type == EVENT_TYPE_ASSERTION_MADE:
                assertion_id = payload.get("assertion_id")
                if isinstance(assertion_id, str):
                    assertion_ids.append((assertion_id,))
                    assertion_events.append((assertion_id, event.event_id))
                    superseded_id = payload.get("supersedes")
                    if isinstance(superseded_id, str):
                        superseded.append((assertion_id, superseded_id))
            elif event.event_type == EVENT_TYPE_ASSERTION_SUPERSEDED:
                assertion_id = payload.get("assertion_id")
                if isinstance(assertion_id, str):
                    retracted.append((assertion_id,))
            elif event.event_type == EVENT_TYPE_DOCUMENT_REGISTERED:
                document_id = payload.get("document_id")
                if isinstance(document_id, str):
                    documents.append((document_id, event.event_id))
        if assertion_ids:
            connection.executemany(
                "INSERT OR IGNORE INTO assertion_status(assertion_id) VALUES (?)",
                assertion_ids,
            )
            connection.executemany(
                "INSERT OR REPLACE INTO assertion_events(assertion_id, event_id) VALUES (?, ?)",
                assertion_events,
            )
        if superseded:
            connection.executemany(
                """UPDATE assertion_status SET is_superseded = 1, superseded_by = ?
                   WHERE assertion_id = ?""",
                superseded,
            )
        if retracted:
            connection.executemany(
                "UPDATE assertion_status SET is_superseded = 1 WHERE assertion_id = ?",
                retracted,
            )
        if documents:
            connection.executemany(
                "INSERT OR REPLACE INTO document_ids(document_id, event_id) VALUES (?, ?)",
                documents,
            )

    @staticmethod
    def _store_idempotency_group(
        connection: sqlite3.Connection, group: list[SemanticEvent]
    ) -> None:
        """Persist one contiguous idempotent operation during index rebuild."""
        if not group:
            return
        key = group[0].idempotency_key
        if key is None:
            return
        expected_count = group[0].operation_event_count or len(group)
        fingerprint = group[0].request_fingerprint
        if len(group) != expected_count or not fingerprint:
            raise ValueError(f"incomplete idempotency metadata for operation {key!r}")
        encoded = json.dumps(
            [event_to_dict(item) for item in group], ensure_ascii=False, sort_keys=True
        )
        connection.execute(
            "INSERT INTO idempotency VALUES (?, ?, ?, ?, ?)",
            (key, fingerprint, group[0].sequence or 0, group[-1].sequence or 0, encoded),
        )

    def _initialize_index(self, connection: sqlite3.Connection) -> None:
        """Migrate a legacy log once or initialize an empty one."""
        initialized = connection.execute(
            "SELECT 1 FROM metadata WHERE key='last_sequence'"
        ).fetchone()
        if initialized is None:
            segments = self._scan_legacy_segments() if self._segments() else []
            last_sequence = segments[-1][3] if segments else 0
            connection.execute("BEGIN IMMEDIATE")
            try:
                for order_index, row in enumerate(segments):
                    connection.execute(
                        "INSERT INTO segments VALUES (?, ?, ?, ?, ?)",
                        (order_index, *row),
                    )
                connection.execute(
                    "INSERT INTO metadata(key, value) VALUES ('last_sequence', ?)",
                    (str(last_sequence),),
                )
                self._rebuild_event_indexes(connection, segments, rebuild_idempotency=True)
                connection.execute(
                    "INSERT INTO metadata(key, value) VALUES ('event_offset_index', '2')"
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        elif (
            connection.execute(
                "SELECT 1 FROM metadata WHERE key='event_offset_index' AND value='2'"
            ).fetchone()
            is None
        ):
            segments = self._segment_rows(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._rebuild_event_indexes(connection, segments, rebuild_idempotency=False)
                connection.execute(
                    "INSERT OR REPLACE INTO metadata(key, value) VALUES ('event_offset_index', '2')"
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def _rebuild_event_indexes(
        self,
        connection: sqlite3.Connection,
        segments: Iterable[tuple[str, int, int, int]],
        *,
        rebuild_idempotency: bool,
    ) -> None:
        """Rebuild random-access and assertion status indexes in one pass."""
        connection.execute("DELETE FROM event_offsets")
        connection.execute("DELETE FROM assertion_status")
        connection.execute("DELETE FROM assertion_events")
        connection.execute("DELETE FROM document_ids")
        if rebuild_idempotency:
            connection.execute("DELETE FROM event_ids")
            connection.execute("DELETE FROM idempotency")
        group: list[SemanticEvent] = []
        current_key: str | None = None
        offset_batch = []
        event_id_batch = []
        domain_event_batch = []

        def flush_indexes() -> None:
            if offset_batch:
                connection.executemany(
                    """INSERT INTO event_offsets(
                           event_id, sequence, filename, byte_offset, byte_length, event_type
                       ) VALUES (?, ?, ?, ?, ?, ?)""",
                    offset_batch,
                )
                offset_batch.clear()
            if event_id_batch:
                connection.executemany(
                    "INSERT INTO event_ids(event_id, sequence) VALUES (?, ?)", event_id_batch
                )
                event_id_batch.clear()
            if domain_event_batch:
                self._index_domain_events(connection, domain_event_batch)
                domain_event_batch.clear()

        for event, filename, byte_offset, byte_length in self._iter_segment_event_rows(
            self._path, segments
        ):
            if rebuild_idempotency:
                event_id_batch.append((event.event_id, event.sequence or 0))
            offset_batch.append(
                (
                    event.event_id,
                    event.sequence or 0,
                    filename,
                    byte_offset,
                    byte_length,
                    event.event_type,
                )
            )
            domain_event_batch.append(event)
            if len(offset_batch) >= 500:
                flush_indexes()
            if not rebuild_idempotency:
                continue
            if event.idempotency_key != current_key:
                self._store_idempotency_group(connection, group)
                group = []
                current_key = event.idempotency_key
            if current_key is not None:
                group.append(event)
        flush_indexes()
        if rebuild_idempotency:
            self._store_idempotency_group(connection, group)
        self._fsync_directory()

    @staticmethod
    def _segment_rows(connection: sqlite3.Connection) -> list[tuple[str, int, int, int]]:
        return connection.execute(
            "SELECT filename, committed_bytes, first_sequence, last_sequence "
            "FROM segments ORDER BY order_index"
        ).fetchall()

    def _recover_files(self, connection: sqlite3.Connection) -> None:
        """Restore files to the byte offsets published by the last commit."""
        rows = self._segment_rows(connection)
        expected = {row[0]: row for row in rows}
        base_name = self._path.name
        archive_count = sum(filename != base_name for filename in expected)
        if base_name in expected and not self._path.exists():
            moved_active = self._path.with_name(self._archive_name(archive_count + 1))
            if moved_active.exists():
                moved_active.rename(self._path)
        changed_directory = False
        for segment in self._segments():
            if segment.name not in expected:
                segment.unlink()
                changed_directory = True
        for filename, committed_bytes, _first, _last in rows:
            segment = self._path.parent / filename
            if not segment.exists():
                raise ValueError(f"committed event-log segment is missing: {segment}")
            actual_size = segment.stat().st_size
            if actual_size < committed_bytes:
                raise ValueError(
                    f"committed event-log segment is truncated: {segment} "
                    f"({actual_size} < {committed_bytes})"
                )
            if actual_size > committed_bytes:
                with segment.open("r+b") as handle:
                    handle.truncate(committed_bytes)
                    self._fsync_file(handle)
        if changed_directory:
            self._fsync_directory()

    def _recover_writer_files(self, connection: sqlite3.Connection) -> None:
        """Recover only the active segment and the one possible orphan archive.

        A writer transaction can only rename the committed active segment to
        the next archive number. Earlier segments are immutable, so scanning
        every file and every metadata row on each append is unnecessary.
        Full verification remains available through the explicit recovery and
        audit paths.
        """
        row = connection.execute(
            "SELECT order_index, filename, committed_bytes, first_sequence, last_sequence "
            "FROM segments ORDER BY order_index DESC LIMIT 1"
        ).fetchone()
        active_is_committed = row is not None and row[1] == self._path.name
        if active_is_committed:
            archive_row = connection.execute(
                "SELECT filename FROM segments WHERE order_index = ?",
                (row[0] - 1,),
            ).fetchone()
            archive_filename = archive_row[0] if archive_row else None
        else:
            archive_filename = row[1] if row is not None else None

        archive_number = self._archive_number(archive_filename) if archive_filename else 0
        orphan_archive = self._path.with_name(self._archive_name(archive_number + 1))
        changed_directory = False

        if active_is_committed:
            if orphan_archive.exists():
                if self._path.exists():
                    self._path.unlink()
                orphan_archive.rename(self._path)
                changed_directory = True
            if not self._path.exists():
                raise ValueError(f"committed event-log segment is missing: {self._path}")
            committed_bytes = row[2]
            actual_size = self._path.stat().st_size
            if actual_size < committed_bytes:
                raise ValueError(
                    f"committed event-log segment is truncated: {self._path} "
                    f"({actual_size} < {committed_bytes})"
                )
            if actual_size > committed_bytes:
                with self._path.open("r+b") as handle:
                    handle.truncate(committed_bytes)
                    self._fsync_file(handle)
        else:
            if self._path.exists():
                self._path.unlink()
                changed_directory = True
            if orphan_archive.exists():
                orphan_archive.unlink()
                changed_directory = True

        if changed_directory:
            self._fsync_directory()

    @staticmethod
    def _archive_number(filename: str) -> int:
        """Parse an archive suffix, returning zero for the active filename."""
        stem = Path(filename).stem
        suffix = stem.rsplit("-", 1)[-1]
        return int(suffix) if suffix.isdigit() else 0

    def _writer_lock(self):
        """Acquire the exclusive writer lock; returns the open lock handle."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.lock_path.open("a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise EventLogLocked(
                f"another writer holds {self.lock_path}; refusing to interleave appends"
            ) from exc
        return handle

    def append(self, event: SemanticEvent) -> None:
        """Append one event durably to the end of the log.

        Segment bytes are durable before the sidecar publishes their sequence.

        Raises:
            EventLogLocked: If another writer holds the log lock.
        """
        self.commit([event])

    def extend(self, events: Iterable[SemanticEvent]) -> int:
        """Append many events in one locked, fsync-ed batch.

        Returns the number of events in the durable batch. The entire iterable
        is materialized before writing, and readers never observe a partial
        batch.

        Raises:
            EventLogLocked: If another writer holds the log lock.
        """
        return len(self.commit(events).events)

    def find_idempotency(
        self, key: str, *, request_fingerprint: str | None = None
    ) -> AppendResult | None:
        """Find a committed operation and verify that the key is not reused."""
        if not key.strip():
            raise ValueError("idempotency key must be non-empty")
        if not self.index_path.exists():
            self._ensure_index()
        lock = self._read_lock()
        try:
            connection = self._connect()
            try:
                row = connection.execute(
                    "SELECT fingerprint, events_json FROM idempotency WHERE key=?", (key,)
                ).fetchone()
            finally:
                connection.close()
            if row is None:
                return None
            fingerprint, encoded = row
            if request_fingerprint is not None and request_fingerprint != fingerprint:
                raise IdempotencyKeyConflict(
                    f"idempotency key {key!r} was already committed for a different request"
                )
            committed = tuple(event_from_dict(item) for item in json.loads(encoded))
            return AppendResult(committed, True)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()

    def commit(
        self,
        events: Iterable[SemanticEvent],
        *,
        idempotency_key: str | None = None,
        request_fingerprint: str | None = None,
    ) -> AppendResult:
        """Commit one logical event batch atomically and return stamped events.

        Data files are fsync-ed before the SQLite transaction publishes their
        committed byte offsets, the sequence allocator, event ids, and the
        idempotency result. SQLite's transaction commit is the batch boundary.
        A crash before it commits leaves bytes beyond the prior offsets, which
        readers ignore and the next writer truncates.
        """
        batch = tuple(events)
        if idempotency_key is not None and not idempotency_key.strip():
            raise ValueError("idempotency key must be non-empty")
        if idempotency_key is not None and not batch:
            raise ValueError("idempotent operation batch must contain at least one event")
        if not batch:
            return AppendResult((), False)
        if request_fingerprint is None:
            stable_request = [
                {
                    "event_type": event.event_type,
                    "payload": event.payload,
                    "valid_at": event.valid_at,
                }
                for event in batch
            ]
            request_fingerprint = hashlib.sha256(
                json.dumps(stable_request, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()

        lock = self._writer_lock()
        connection = None
        active_handle = None
        try:
            connection = self._connect()
            self._initialize_index(connection)
            self._recover_writer_files(connection)
            last_segment = connection.execute(
                "SELECT order_index, filename, committed_bytes, first_sequence, last_sequence "
                "FROM segments ORDER BY order_index DESC LIMIT 1"
            ).fetchone()
            segment_count = last_segment[0] + 1 if last_segment is not None else 0
            active_index = (
                last_segment[0] if last_segment and last_segment[1] == self._path.name else None
            )
            active_size = last_segment[2] if active_index is not None else 0
            active_first_sequence = last_segment[3] if active_index is not None else None
            active_last_sequence = last_segment[4] if active_index is not None else None
            archive_row = (
                connection.execute(
                    "SELECT filename FROM segments WHERE order_index = ?",
                    (last_segment[0] - 1,),
                ).fetchone()
                if active_index is not None and last_segment[0] > 0
                else None
            )
            archive_filename = (
                archive_row[0]
                if archive_row
                else last_segment[1]
                if last_segment is not None and active_index is None
                else None
            )
            archive_number = self._archive_number(archive_filename) if archive_filename else 0

            if idempotency_key is not None:
                prior = connection.execute(
                    "SELECT fingerprint, events_json FROM idempotency WHERE key=?",
                    (idempotency_key,),
                ).fetchone()
                if prior is not None:
                    if prior[0] != request_fingerprint:
                        raise IdempotencyKeyConflict(
                            f"idempotency key {idempotency_key!r} was already committed "
                            "for a different request"
                        )
                    committed = tuple(event_from_dict(item) for item in json.loads(prior[1]))
                    return AppendResult(committed, True)

            last_sequence_row = connection.execute(
                "SELECT value FROM metadata WHERE key='last_sequence'"
            ).fetchone()
            sequence = int(last_sequence_row[0]) if last_sequence_row else 0
            stamped_events = []
            for event in batch:
                sequence += 1
                stamped_events.append(
                    replace(
                        event,
                        sequence=sequence,
                        idempotency_key=idempotency_key,
                        request_fingerprint=(request_fingerprint if idempotency_key else None),
                        operation_event_count=(len(batch) if idempotency_key else None),
                    )
                )

            event_id_values = [event.event_id for event in stamped_events]
            existing_event_ids: set[str] = set()
            for offset in range(0, len(event_id_values), 500):
                batch_ids = event_id_values[offset : offset + 500]
                placeholders = ", ".join("?" for _ in batch_ids)
                rows = connection.execute(
                    f"SELECT event_id FROM event_ids WHERE event_id IN ({placeholders})",
                    batch_ids,
                ).fetchall()
                existing_event_ids.update(row[0] for row in rows)
            if existing_event_ids:
                duplicate = min(existing_event_ids)
                raise ValueError(f"event id {duplicate!r} is already committed")

            for event in stamped_events:
                try:
                    event_from_dict(event_to_dict(event))
                except ValueError as exc:
                    raise ValueError(f"invalid event {event.event_id!r}: {exc}") from exc

            connection.execute("BEGIN IMMEDIATE")
            changed_segments: dict[int, list] = {}
            if active_index is not None:
                changed_segments[active_index] = [
                    self._path.name,
                    active_size,
                    active_first_sequence,
                    active_last_sequence,
                ]
            written_segment_names: dict[int, str] = (
                {active_index: self._path.name} if active_index is not None else {}
            )
            changed_directory = False

            def sync_and_close() -> None:
                nonlocal active_handle
                if active_handle is not None:
                    self._fsync_file(active_handle)
                    active_handle.close()
                    active_handle = None

            def rotate_active() -> None:
                nonlocal active_size, active_index, active_first_sequence
                nonlocal active_last_sequence, archive_number, changed_directory
                sync_and_close()
                if active_size:
                    archive_name = self._archive_name(archive_number + 1)
                    self._path.rename(self._path.with_name(archive_name))
                    connection.execute(
                        "UPDATE event_offsets SET filename = ? WHERE filename = ?",
                        (archive_name, self._path.name),
                    )
                    if active_index is None:
                        raise RuntimeError("active event-log segment has no metadata index")
                    changed_segments[active_index][0] = archive_name
                    written_segment_names[active_index] = archive_name
                    archive_number += 1
                    changed_directory = True
                active_index = None
                active_size = 0
                active_first_sequence = None
                active_last_sequence = None

            written_positions: list[tuple[SemanticEvent, int, int, int]] = []
            try:
                for event in stamped_events:
                    line = (
                        json.dumps(event_to_dict(event), ensure_ascii=False, sort_keys=True) + "\n"
                    ).encode("utf-8")
                    if active_size and active_size + len(line) > self._max_segment_bytes:
                        rotate_active()
                    if active_handle is None:
                        if not self._path.exists():
                            changed_directory = True
                        active_handle = self._path.open("ab")
                    if active_index is None:
                        active_index = segment_count
                        segment_count += 1
                        active_first_sequence = event.sequence
                        changed_segments[active_index] = [
                            self._path.name,
                            0,
                            event.sequence,
                            event.sequence,
                        ]
                        written_segment_names[active_index] = self._path.name
                    byte_offset = active_size
                    self._write_bytes(active_handle, line)
                    written_positions.append((event, active_index, byte_offset, len(line)))
                    active_size += len(line)
                    active_last_sequence = event.sequence
                    active_row = changed_segments[active_index]
                    active_row[1] = active_size
                    active_row[3] = active_last_sequence
                    if active_size >= self._max_segment_bytes:
                        sync_and_close()
                        rotate_active()
                sync_and_close()
                if changed_directory:
                    self._fsync_directory()

                for order_index, row in changed_segments.items():
                    connection.execute(
                        """INSERT INTO segments (
                               order_index, filename, committed_bytes,
                               first_sequence, last_sequence
                           )
                           VALUES (?, ?, ?, ?, ?)
                           ON CONFLICT(order_index) DO UPDATE SET
                               filename = excluded.filename,
                               committed_bytes = excluded.committed_bytes,
                               first_sequence = excluded.first_sequence,
                               last_sequence = excluded.last_sequence""",
                        (order_index, *row),
                    )
                connection.execute(
                    "INSERT OR REPLACE INTO metadata(key, value) VALUES ('last_sequence', ?)",
                    (str(sequence),),
                )
                connection.executemany(
                    "INSERT INTO event_ids(event_id, sequence) VALUES (?, ?)",
                    [(event.event_id, event.sequence) for event in stamped_events],
                )
                offset_rows = []
                for event, segment_index, byte_offset, byte_length in written_positions:
                    offset_rows.append(
                        (
                            event.event_id,
                            event.sequence,
                            written_segment_names[segment_index],
                            byte_offset,
                            byte_length,
                            event.event_type,
                        )
                    )
                connection.executemany(
                    """INSERT INTO event_offsets(
                           event_id, sequence, filename, byte_offset, byte_length, event_type
                       ) VALUES (?, ?, ?, ?, ?, ?)""",
                    offset_rows,
                )
                self._index_domain_events(connection, stamped_events)
                if idempotency_key is not None:
                    encoded = json.dumps(
                        [event_to_dict(event) for event in stamped_events],
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    connection.execute(
                        "INSERT INTO idempotency VALUES (?, ?, ?, ?, ?)",
                        (
                            idempotency_key,
                            request_fingerprint,
                            stamped_events[0].sequence,
                            stamped_events[-1].sequence,
                            encoded,
                        ),
                    )
                connection.commit()
            except BaseException:
                if active_handle is not None:
                    active_handle.close()
                    active_handle = None
                connection.rollback()
                self._recover_files(connection)
                raise
            return AppendResult(tuple(stamped_events), False)
        finally:
            if connection is not None:
                connection.close()
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()

    def _ensure_index(self) -> None:
        """Initialize or migrate the sidecar and recover its writable tail."""
        lock = self._writer_lock()
        try:
            connection = self._connect()
            try:
                self._initialize_index(connection)
                self._recover_writer_files(connection)
            finally:
                connection.close()
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()

    def _indexed_segments(self) -> list[tuple[str, int, int, int]]:
        """Return only segment ranges published by a successful commit."""
        if not self.index_path.exists():
            self._ensure_index()
        lock = self._read_lock()
        try:
            connection = self._connect()
            try:
                self._initialize_index(connection)
                return self._segment_rows(connection)
            finally:
                connection.close()
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()

    def _open_segment_snapshot(
        self, *, after_sequence: int | None = None
    ) -> list[tuple[str, int, int, int, Any]]:
        """Open committed segment inodes under a short shared lock.

        Keeping descriptors open makes an active segment safe to rename while
        a consumer is processing yielded events. Reads remain bounded by the
        committed byte counts captured with the descriptors.
        """
        if not self.index_path.exists():
            self._ensure_index()
        lock = self._read_lock()
        opened: list[tuple[str, int, int, int, Any]] = []
        try:
            connection = self._connect()
            try:
                self._initialize_index(connection)
                if after_sequence is None:
                    segments = self._segment_rows(connection)
                else:
                    segments = connection.execute(
                        "SELECT filename, committed_bytes, first_sequence, last_sequence "
                        "FROM segments WHERE last_sequence > ? ORDER BY order_index",
                        (after_sequence,),
                    ).fetchall()
            finally:
                connection.close()
            for filename, committed_bytes, first, last in segments:
                if after_sequence is not None and last <= after_sequence:
                    continue
                segment = self._path.parent / filename
                opened.append((filename, committed_bytes, first, last, segment.open("rb")))
            return opened
        except BaseException:
            for *_metadata, handle in opened:
                handle.close()
            raise
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()

    def iter_all(self) -> Iterator[SemanticEvent]:
        """Yield events inside the durable byte ranges, in sequence order."""
        segments = self._open_segment_snapshot()
        try:
            position = 0
            for filename, committed_bytes, _first, _last, handle in segments:
                remaining = committed_bytes
                while remaining:
                    raw = handle.readline(remaining)
                    if not raw.endswith(b"\n"):
                        raise ValueError(f"committed event record is truncated in {filename}")
                    position += 1
                    try:
                        event = event_from_dict(json.loads(raw))
                        if event.sequence is not None and event.sequence != position:
                            raise ValueError(
                                f"sequence discontinuity: record claims {event.sequence}, "
                                f"physical position is {position}"
                            )
                    except (ValueError, json.JSONDecodeError) as exc:
                        raise ValueError(f"{filename}:{position}: {exc}") from exc
                    remaining -= len(raw)
                    yield event
        finally:
            for *_metadata, handle in segments:
                handle.close()

    def content_sha256(self) -> dict[str, int | str]:
        """Hash the committed byte ranges of one stable log snapshot in replay order."""
        segments = self._open_segment_snapshot()
        digest = hashlib.sha256()
        size = 0
        sequence = 0
        try:
            for filename, committed_bytes, _first, last, handle in segments:
                remaining = committed_bytes
                while remaining:
                    chunk = handle.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError(f"committed event-log segment is truncated: {filename}")
                    digest.update(chunk)
                    size += len(chunk)
                    remaining -= len(chunk)
                sequence = last
        finally:
            for *_metadata, handle in segments:
                handle.close()
        return {"sha256": digest.hexdigest(), "size_bytes": size, "last_sequence": sequence}

    def event_by_id(self, event_id: str) -> SemanticEvent | None:
        """Read one committed event through the byte-offset sidecar index."""
        self._ensure_offset_index()
        lock = self._read_lock()
        handle = None
        try:
            connection = self._connect()
            try:
                self._initialize_index(connection)
                row = connection.execute(
                    """SELECT sequence, filename, byte_offset, byte_length, event_type
                       FROM event_offsets WHERE event_id = ?""",
                    (event_id,),
                ).fetchone()
            finally:
                connection.close()
            if row is None:
                return None
            sequence, filename, byte_offset, byte_length, event_type = row
            handle = (self._path.parent / filename).open("rb")
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()
        try:
            handle.seek(byte_offset)
            raw = handle.read(byte_length)
        finally:
            handle.close()
        if len(raw) != byte_length or not raw.endswith(b"\n"):
            raise ValueError(f"indexed event record is truncated in {filename}")
        event = event_from_dict(json.loads(raw))
        if event.event_id != event_id or event.event_type != event_type:
            raise ValueError(f"event index mismatch for {event_id!r}")
        if event.sequence is not None and event.sequence != sequence:
            raise ValueError(f"event sequence index mismatch for {event_id!r}")
        return event if event.sequence is not None else replace(event, sequence=sequence)

    def recent_events(
        self,
        *,
        limit: int,
        offset: int = 0,
        event_types: Iterable[str] | None = None,
        before_sequence: int | None = None,
        include_total: bool = True,
    ) -> tuple[int | None, list[SemanticEvent]]:
        """Return newest indexed events and the exact matching count."""
        if limit < 1 or offset < 0:
            raise ValueError("limit must be positive and offset must be non-negative")
        selected_types = tuple(sorted(set(event_types))) if event_types is not None else ()
        if event_types is not None and not selected_types:
            return 0, []

        self._ensure_offset_index()
        lock = self._read_lock()
        handles: dict[str, Any] = {}
        try:
            connection = self._connect()
            try:
                self._initialize_index(connection)
                clauses = []
                parameters: tuple[Any, ...] = ()
                if event_types is not None:
                    placeholders = ", ".join("?" for _ in selected_types)
                    clauses.append(f"event_type IN ({placeholders})")
                    parameters = selected_types
                if before_sequence is not None:
                    clauses.append("sequence < ?")
                    parameters += (before_sequence,)
                where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
                total = (
                    connection.execute(
                        f"SELECT count(*) FROM event_offsets{where}", parameters
                    ).fetchone()[0]
                    if include_total
                    else None
                )
                rows = connection.execute(
                    f"""SELECT event_id, sequence, filename, byte_offset, byte_length, event_type
                        FROM event_offsets{where}
                        ORDER BY sequence DESC LIMIT ? OFFSET ?""",
                    (*parameters, limit, offset),
                ).fetchall()
                for filename in dict.fromkeys(row[2] for row in rows):
                    handles[filename] = (self._path.parent / filename).open("rb")
            finally:
                connection.close()
            events = []
            for event_id, sequence, filename, byte_offset, byte_length, event_type in rows:
                handle = handles[filename]
                handle.seek(byte_offset)
                raw = handle.read(byte_length)
                if len(raw) != byte_length or not raw.endswith(b"\n"):
                    raise ValueError(f"indexed event record is truncated in {filename}")
                event = event_from_dict(json.loads(raw))
                if event.event_id != event_id or event.event_type != event_type:
                    raise ValueError(f"event index mismatch for {event_id!r}")
                if event.sequence is not None and event.sequence != sequence:
                    raise ValueError(f"event sequence index mismatch for {event_id!r}")
                events.append(
                    event if event.sequence is not None else replace(event, sequence=sequence)
                )
            return total, events
        finally:
            for handle in handles.values():
                handle.close()
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()

    def event_type_counts(self) -> dict[str, int]:
        """Return event counts from the durable sidecar index, without reading JSONL."""
        self._ensure_offset_index()
        lock = self._read_lock()
        try:
            connection = self._connect()
            try:
                self._initialize_index(connection)
                rows = connection.execute(
                    """SELECT event_type, count(*)
                       FROM event_offsets GROUP BY event_type ORDER BY event_type"""
                ).fetchall()
            finally:
                connection.close()
            return {str(event_type): int(count) for event_type, count in rows}
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()

    def iter_recent_events(
        self,
        *,
        event_types: Iterable[str] | None = None,
        batch_size: int = 500,
    ) -> Iterator[SemanticEvent]:
        """Stream a stable log snapshot newest-first using bounded sidecar pages."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        selected_types = tuple(event_types) if event_types is not None else None
        snapshot_last_sequence = self.last_sequence
        if snapshot_last_sequence == 0:
            return
        cursor = snapshot_last_sequence + 1
        while True:
            _total, page = self.recent_events(
                limit=batch_size,
                event_types=selected_types,
                before_sequence=cursor,
                include_total=False,
            )
            if not page:
                return
            yield from page
            cursor = page[-1].sequence or 0

    def has_assertion(self, assertion_id: str) -> bool:
        """Return whether an assertion id is present in the durable event log."""
        row = self._read_index_value(
            "SELECT 1 FROM assertion_status WHERE assertion_id = ?", (assertion_id,)
        )
        return row is not None

    def is_assertion_superseded(self, assertion_id: str) -> bool:
        """Return assertion status from the rebuildable SQLite sidecar."""
        row = self._read_index_value(
            "SELECT is_superseded FROM assertion_status WHERE assertion_id = ?",
            (assertion_id,),
        )
        return bool(row and row[0])

    def document_by_id(self, document_id: str) -> SemanticEvent | None:
        """Read one DocumentRegistered event by its stable document IRI."""
        row = self._read_index_value(
            "SELECT event_id FROM document_ids WHERE document_id = ?", (document_id,)
        )
        if row is None:
            return None
        event = self.event_by_id(row[0])
        return (
            event
            if event is not None and event.event_type == EVENT_TYPE_DOCUMENT_REGISTERED
            else None
        )

    def assertion_event_by_id(self, assertion_id: str) -> SemanticEvent | None:
        """Read one AssertionMade event by its stable assertion IRI."""
        row = self._read_index_value(
            "SELECT event_id FROM assertion_events WHERE assertion_id = ?",
            (assertion_id,),
        )
        if row is None:
            return None
        event = self.event_by_id(row[0])
        return (
            event if event is not None and event.event_type == EVENT_TYPE_ASSERTION_MADE else None
        )

    def _ensure_offset_index(self) -> None:
        """Perform one-time sidecar backfill before fast per-id reads."""
        if self._index_ready:
            return
        with self._index_ready_lock:
            if not self._index_ready:
                self._ensure_index()
                self._index_ready = True

    def _read_index_value(self, query: str, params: tuple[object, ...]):
        """Run one indexed metadata lookup under the shared log lock."""
        self._ensure_offset_index()
        lock = self._read_lock()
        try:
            connection = self._connect()
            try:
                self._initialize_index(connection)
                return connection.execute(query, params).fetchone()
            finally:
                connection.close()
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()

    @property
    def last_sequence(self) -> int:
        """Highest committed global sequence, or zero for an empty log."""
        row = self._read_index_value("SELECT value FROM metadata WHERE key='last_sequence'", ())
        return int(row[0]) if row is not None else 0

    def iter_after_sequence(self, sequence: int) -> Iterator[SemanticEvent]:
        """Stream only committed events after a projection checkpoint.

        Segment metadata lets the reader skip complete segments without
        opening them. It validates sequence continuity in the first relevant
        segment onward; earlier segments were validated when their metadata
        was published or during full replay.
        """
        if sequence < 0:
            raise ValueError("sequence must be non-negative")
        segments = self._open_segment_snapshot(after_sequence=sequence)
        try:
            for filename, committed_bytes, first, _last, handle in segments:
                position = first - 1
                remaining = committed_bytes
                while remaining:
                    raw = handle.readline(remaining)
                    if not raw.endswith(b"\n"):
                        raise ValueError(f"committed event record is truncated in {filename}")
                    position += 1
                    try:
                        event = event_from_dict(json.loads(raw))
                        if event.sequence is not None and event.sequence != position:
                            raise ValueError(
                                f"sequence discontinuity: record claims {event.sequence}, "
                                f"physical position is {position}"
                            )
                    except (ValueError, json.JSONDecodeError) as exc:
                        raise ValueError(f"{filename}:{position}: {exc}") from exc
                    remaining -= len(raw)
                    if position > sequence:
                        if event.sequence is None:
                            event = replace(event, sequence=position)
                        yield event
        finally:
            for *_metadata, handle in segments:
                handle.close()

    def read_all(self) -> list[SemanticEvent]:
        """Replay the full log into a list for callers that need materialization."""
        return list(self.iter_all())
