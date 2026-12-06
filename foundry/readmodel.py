"""Materialized read model for operational queries.

Write model = append-only event log (correctness / provenance / history).
This module defines the operational read-store contract and its in-memory
implementation. PostgreSQL lives in ``foundry.postgres_readmodel`` and answers
the same hot queries without loading the full projection into process memory.

Design contract (ADR-0004):
- Projector owns write semantics; ReadModel only exposes reads.
- ``ReadModelStore`` is the projector-facing contract.
- ``ReadModel`` is a test and offline implementation; operational data is
  persisted by ``PostgresReadModelStore``.
"""

from __future__ import annotations

import json
import pickle
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from foundry.namespaces import CORE_LOCATED_AT, normalize_surface, require_absolute_iri
from foundry.query_service import QueryPage


def parse_instant(text: str) -> datetime:
    """Parse an xsd:dateTime instant ('…Z' or offset) to an aware datetime.

    Raises:
        ValueError: On malformed input or a naive (timezone-less) value.
    """
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"invalid instant {text!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"instant {text!r} must be timezone-aware")
    return parsed


def format_instant(moment: datetime) -> str:
    """Format an aware datetime as xsd:dateTime with trailing Z for UTC."""
    return moment.isoformat().replace("+00:00", "Z")


def _catalog_filter_matches(value: object, query: str, operator: str) -> bool:
    """Apply one typed preview comparison to an in-memory read-model value."""
    if operator == "contains":
        return query.casefold() in json.dumps(value, ensure_ascii=False, default=str).casefold()
    if isinstance(value, (list, tuple, set)) and operator in {"eq", "neq"}:
        found = query in value
        return found if operator == "eq" else not found
    if value is None:
        return operator == "eq" and query.casefold() == "null"
    if isinstance(value, str):
        try:
            actual_time = datetime.fromisoformat(value.replace("Z", "+00:00"))
            expected_time = datetime.fromisoformat(query.replace("Z", "+00:00"))
        except ValueError:
            actual_time = expected_time = None
        if actual_time is not None and expected_time is not None:
            if actual_time.tzinfo is None:
                actual_time = actual_time.replace(tzinfo=UTC)
            if expected_time.tzinfo is None:
                expected_time = expected_time.replace(tzinfo=UTC)
            try:
                if operator == "eq":
                    return actual_time == expected_time
                if operator == "neq":
                    return actual_time != expected_time
                if operator == "gt":
                    return actual_time > expected_time
                if operator == "gte":
                    return actual_time >= expected_time
                if operator == "lt":
                    return actual_time < expected_time
                if operator == "lte":
                    return actual_time <= expected_time
            except TypeError:
                return False
    expected: object = query
    if isinstance(value, bool):
        if query.casefold() not in {"true", "false"}:
            return False
        expected = query.casefold() == "true"
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            expected = float(query)
        except ValueError:
            return False
    try:
        if operator == "eq":
            return value == expected
        if operator == "neq":
            return value != expected
        if operator == "gt":
            return value > expected
        if operator == "gte":
            return value >= expected
        if operator == "lt":
            return value < expected
        if operator == "lte":
            return value <= expected
    except TypeError:
        return False
    return False


def _catalog_sort_key(value: object) -> tuple[int, object]:
    """Keep preview ordering deterministic across mixed typed read-model values."""
    if value is None:
        return (3, "")
    if isinstance(value, bool):
        return (0, int(value))
    if isinstance(value, (int, float)):
        return (0, float(value))
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return (2, value.casefold())
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return (1, moment)
    return (2, json.dumps(value, ensure_ascii=False, default=str).casefold())


def parse_crs84_location(location_uri: str) -> tuple[float, float] | None:
    """Return latitude/longitude from a source-position IRI, if it is valid."""
    prefix = "urn:osint:crs84:"
    if not location_uri.startswith(prefix):
        return None
    coordinates = location_uri.removeprefix(prefix).split(":")
    if len(coordinates) != 2:
        return None
    try:
        latitude, longitude = map(float, coordinates)
    except ValueError:
        return None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None
    return latitude, longitude


def _identity_reports(evidence: tuple[dict, ...]) -> tuple[dict[str, str], ...]:
    """Extract source-reported target identity fields from position evidence."""
    allowed = {
        "reported_name",
        "registration",
        "operator",
        "country",
        "country_code",
        "callsign",
        "aircraft_type",
        "ship_type",
        "mmsi",
        "imo",
    }
    reports: dict[tuple[tuple[str, str], ...], dict[str, str]] = {}
    for item in evidence:
        raw_identity = item.get("reported_identity")
        if not isinstance(raw_identity, dict):
            continue
        report = {
            key: value.strip()[:200]
            for key, value in raw_identity.items()
            if key in allowed and isinstance(value, str) and value.strip()
        }
        source_id = item.get("source_id")
        if isinstance(source_id, str) and source_id.strip():
            report["source_id"] = source_id.strip()[:200]
        if report:
            reports[tuple(sorted(report.items()))] = report
    return tuple(reports[key] for key in sorted(reports))


@dataclass(frozen=True)
class EntityView:
    """Projection of one entity as the operational API sees it."""

    entity_id: str
    entity_type: str
    name: str
    first_seen: str
    last_event_time: str


@dataclass(frozen=True)
class LocationFact:
    """One unique location value active at a valid-time instant."""

    location_uri: str
    as_of: str
    source_ids: tuple[str, ...] = ()
    assertion_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class LocationResolution:
    """Location lookup outcome; conflicting active values stay explicit."""

    status: str  # none | unique | conflict
    fact: LocationFact | None = None
    conflicts: tuple[LocationFact, ...] = ()


@dataclass
class _EntityRecord:
    entity_type: str
    name: str
    first_seen: str
    last_event_time: str


@dataclass
class _LocationEntry:
    location_uri: str
    valid_from: datetime
    valid_until: datetime | None
    source_ids: tuple[str, ...]
    assertion_id: str


@dataclass
class _TrackRecord:
    """One derived track hypothesis (tracking vertical, Phase 4)."""

    entity_id: str
    subject_name: str
    observation_ids: tuple[str, ...]
    source_ids: tuple[str, ...]


@dataclass
class _AssertionRecord:
    """One entry in the assertion ledger (docs/architecture.md §4.2)."""

    subject_id: str
    predicate_iri: str
    object: dict
    valid_from: str
    valid_until: str | None
    source_ids: tuple[str, ...]
    evidence: tuple[dict, ...]
    recorded_at: str
    model_score: float | None
    evidence_quality: str
    status: str  # asserted | superseded | retracted
    original_subject_id: str
    subject_ref: dict | None = None
    subject_status: str = "resolved"
    superseded_by: str | None = None
    superseded_reason: str | None = None


class ReadModelStore(Protocol):
    """Storage contract consumed by the event projector and operational API."""

    def transaction(self) -> AbstractContextManager[object]:
        """Scope one event application and its checkpoint atomically."""
        ...

    def is_applied(self, event_id: str) -> bool:
        """Check whether an event was already processed."""
        ...

    def mark_applied(
        self, event_id: str, sequence: int | None, event_time: datetime | None = None
    ) -> None:
        """Record a projected event and advance the checkpoint."""
        ...

    def mark_skipped(
        self, event_id: str, sequence: int | None, event_time: datetime | None = None
    ) -> None:
        """Record an unsupported event as processed."""
        ...

    def touch(self, event_time: datetime) -> None:
        """Advance projection freshness metadata."""
        ...

    def touch_source(self, source_id: str, event_time: datetime) -> None:
        """Record the newest event time attributed to one source."""
        ...

    def upsert_entity(
        self,
        entity_id: str,
        entity_type: str,
        name: str,
        event_time: datetime,
        aliases: tuple[str, ...] | list[str] = (),
    ) -> None:
        """Apply an entity creation or enrichment event."""
        ...

    def merge_entities(self, survivor_id: str, duplicate_id: str, event_time: datetime) -> None:
        """Apply an entity merge event."""
        ...

    def unmerge_entities(self, survivor_id: str, duplicate_id: str, event_time: datetime) -> None:
        """Apply an entity split event."""
        ...

    def add_assertion(self, payload: dict) -> None:
        """Apply an assertion creation event."""
        ...

    def quality_assertion_summary(self) -> dict:
        """Summarize active assertions and entity relationship endpoints."""
        ...

    def supersede_assertion(self, assertion_id: str, reason: str = "") -> None:
        """Retract an assertion in the read projection."""
        ...

    def add_track(self, payload: dict) -> None:
        """Apply a track observation event."""
        ...

    @property
    def checkpoint_sequence(self) -> int | None:
        """Return the last log sequence committed to this projection."""
        ...

    @property
    def applied_event_count(self) -> int:
        """Return the number of projected events."""
        ...

    @property
    def pending_count(self) -> int:
        """Count assertions whose subject reference is unresolved."""
        ...

    def get_entity(self, entity_id: str) -> EntityView | None:
        """Look up one canonical entity."""
        ...

    def get_entities(self, entity_ids: Iterable[str]) -> dict[str, EntityView]:
        """Look up a bounded set of canonical entities."""
        ...

    def merged_into_many(self, entity_ids: Iterable[str]) -> dict[str, str]:
        """Return direct merge targets for a bounded set of ids."""
        ...

    def query_timeout(self, timeout_ms: int) -> AbstractContextManager[object]:
        """Apply a backend query timeout for one service operation."""
        ...

    def find_entities_page(
        self,
        name: str,
        *,
        limit: int,
        offset: int,
        sort_by: str,
        descending: bool,
    ) -> QueryPage[EntityView]:
        """Find normalized primary-name and alias matches in stable order."""
        ...

    def assertions_as_of_page(
        self,
        subject_id: str,
        instant: datetime,
        *,
        predicate_iri: str | None,
        object_kind: str | None,
        limit: int,
        offset: int = 0,
    ) -> QueryPage[dict]:
        """Return a bounded page of assertions valid at the requested instant."""
        ...

    def assertion_history_page(
        self,
        subject_id: str,
        *,
        include_superseded: bool,
        predicate_iri: str | None,
        limit: int,
        offset: int,
        sort_by: str,
        descending: bool,
    ) -> QueryPage[dict]:
        """Return a bounded page of recorded assertion history for one entity."""
        ...

    def entities_at_page(
        self, location_uri: str, instant: datetime, *, limit: int, offset: int
    ) -> QueryPage[str]:
        """Return a bounded page of uniquely located entities."""
        ...

    def tracks_page(self, entity_id: str, *, limit: int, offset: int) -> QueryPage[dict]:
        """Return a bounded page of tracks for an entity."""
        ...

    def merged_into(self, entity_id: str) -> str | None:
        """Return the current survivor for a merged entity."""
        ...

    def find_by_name(self, name: str) -> list[EntityView]:
        """Find exact primary-name matches."""
        ...

    def current_location(self, entity_id: str) -> LocationFact | None:
        """Return a unique location active now."""
        ...

    def location_as_of(self, entity_id: str, instant: datetime) -> LocationFact | None:
        """Return a unique location active at a valid-time instant."""
        ...

    def location_resolution(self, entity_id: str, instant: datetime) -> LocationResolution:
        """Return none, one location, or all conflicting locations."""
        ...

    def location_conflicts(
        self, entity_id: str, instant: datetime | None = None
    ) -> tuple[LocationFact, ...]:
        """List active conflicting locations."""
        ...

    def entities_at(self, location_uri: str, instant: datetime | None = None) -> set[str]:
        """Find entities uniquely at one location and instant."""
        ...

    def get_assertion(self, assertion_id: str) -> dict | None:
        """Return one assertion with provenance and temporal values."""
        ...

    def active_assertions(self, subject_id: str, predicate_iri: str | None = None) -> list[dict]:
        """List current assertions for one subject."""
        ...

    def assertions_as_of(
        self, subject_id: str, instant: datetime, predicate_iri: str | None = None
    ) -> list[dict]:
        """List assertions active at a valid-time instant."""
        ...

    def get_track(self, track_id: str) -> dict | None:
        """Return one track and its observation references."""
        ...

    def tracks_of(self, entity_id: str) -> list[dict]:
        """List tracks assigned to one entity."""
        ...

    def geospatial_positions_page(
        self,
        *,
        limit: int,
        offset: int,
        bbox: tuple[float, float, float, float] | None = None,
        filter_col: str | None = None,
        filter_val: str | None = None,
        filter_operator: str = "contains",
        sort_by: str | None = None,
    ) -> QueryPage[dict]:
        """Page each entity's latest source-backed coordinate observation."""
        ...

    def catalog_entities_page(
        self,
        *,
        limit: int,
        offset: int,
        filter_col: str | None = None,
        filter_val: str | None = None,
        filter_operator: str = "contains",
        sort_by: str | None = None,
    ) -> QueryPage[EntityView]:
        """Page current entity records for authorized catalog inspection."""
        ...

    def catalog_assertions_page(
        self,
        *,
        limit: int,
        offset: int,
        filter_col: str | None = None,
        filter_val: str | None = None,
        filter_operator: str = "contains",
        sort_by: str | None = None,
    ) -> QueryPage[dict]:
        """Page assertion ledger rows for authorized catalog inspection."""
        ...

    def catalog_semantic_counts(self) -> dict[str, dict[str, int]]:
        """Return bounded class and predicate count aggregates for the catalog."""
        ...

    def stats(self, now: datetime | None = None) -> dict:
        """Return operational counts, apply latency, and source freshness."""
        ...


class ReadModel:
    """In-memory read model over the canonical event stream for tests/offline use.

    Thread safety is deliberately out of scope for the in-memory scaffold;
    a future store-backed implementation owns concurrency.
    """

    def __init__(self) -> None:
        """Start empty; the projector fills records."""
        self._entities: dict[str, _EntityRecord] = {}
        self._merged_records: dict[str, _EntityRecord] = {}
        self._location_history: dict[str, list[_LocationEntry]] = {}
        self._pending_assertions: dict[str, set[str]] = {}
        self._name_owners: dict[str, set[str]] = {}
        self._names_by_entity: dict[str, set[str]] = {}
        self._by_location: dict[str, set[str]] = {}
        self._current_location: dict[str, str] = {}
        self._merged_into: dict[str, str] = {}
        self._assertions: dict[str, _AssertionRecord] = {}
        self._tracks: dict[str, _TrackRecord] = {}
        self._applied_event_ids: set[str] = set()
        self._processed_event_ids: set[str] = set()
        self._checkpoint_sequence: int | None = None
        self._last_event_time: datetime | None = None
        self._source_last_event_time: dict[str, datetime] = {}

    # -- write surface (called by the projector only) -----------------------

    def upsert_entity(
        self,
        entity_id: str,
        entity_type: str,
        name: str,
        event_time: datetime,
        aliases: tuple[str, ...] | list[str] = (),
    ) -> None:
        """Record an entity and link references whose names now resolve uniquely."""
        existing = self._entities.get(entity_id)
        if existing is None:
            self._entities[entity_id] = _EntityRecord(
                entity_type=entity_type,
                name=name,
                first_seen=event_time.isoformat(),
                last_event_time=event_time.isoformat(),
            )
        elif event_time.isoformat() > existing.last_event_time:
            existing.last_event_time = event_time.isoformat()
        for surface in (name, *aliases):
            normalized = normalize_surface(surface)
            if not normalized:
                continue
            self._name_owners.setdefault(normalized, set()).add(entity_id)
            self._names_by_entity.setdefault(entity_id, set()).add(normalized)
            self._resolve_pending_references(normalized)

    def _canonical_id(self, entity_id: str) -> str:
        """Follow recorded entity merges to the current canonical ID."""
        visited: set[str] = set()
        while entity_id in self._merged_into and entity_id not in visited:
            visited.add(entity_id)
            entity_id = self._merged_into[entity_id]
        return entity_id

    def _location_entry(self, assertion_id: str, record: _AssertionRecord) -> _LocationEntry | None:
        if (
            record.predicate_iri != CORE_LOCATED_AT
            or record.object.get("kind") != "location"
            or record.status != "asserted"
        ):
            return None
        return _LocationEntry(
            location_uri=record.object["value"],
            valid_from=parse_instant(record.valid_from),
            valid_until=parse_instant(record.valid_until) if record.valid_until else None,
            source_ids=record.source_ids,
            assertion_id=assertion_id,
        )

    def _attach_location_claim(self, assertion_id: str, record: _AssertionRecord) -> None:
        if not record.subject_id:
            return
        entry = self._location_entry(assertion_id, record)
        if entry is None:
            return
        history = self._location_history.setdefault(record.subject_id, [])
        history[:] = [item for item in history if item.assertion_id != assertion_id]
        history.append(entry)
        history.sort(key=lambda item: (item.valid_from, item.assertion_id))
        self._refresh_location_index(record.subject_id)

    def _remove_location_claim(self, assertion_id: str, entity_id: str) -> None:
        history = self._location_history.get(entity_id)
        if history is None:
            return
        history[:] = [item for item in history if item.assertion_id != assertion_id]
        if not history:
            self._location_history.pop(entity_id, None)
        self._refresh_location_index(entity_id)

    def _resolve_pending_references(self, normalized_surface: str) -> int:
        assertion_ids = {
            assertion_id
            for assertion_id, record in self._assertions.items()
            if record.subject_ref
            and normalize_surface(record.subject_ref["surface_form"]) == normalized_surface
        }
        linked = 0
        for assertion_id in assertion_ids:
            record = self._assertions.get(assertion_id)
            if record is None:
                continue
            expected_type = record.subject_ref.get("entity_type") if record.subject_ref else None
            owners = {
                self._canonical_id(entity_id)
                for entity_id in self._name_owners.get(normalized_surface, set())
                if expected_type is None
                or (
                    self._entities.get(self._canonical_id(entity_id), None) is not None
                    and self._entities[self._canonical_id(entity_id)].entity_type == expected_type
                )
            }
            previous_subject = record.subject_id
            if len(owners) == 1:
                record.subject_id = next(iter(owners))
                record.subject_status = "resolved"
                self._pending_assertions.get(normalized_surface, set()).discard(assertion_id)
            else:
                record.subject_id = ""
                record.subject_status = "ambiguous" if owners else "unresolved"
                self._pending_assertions.setdefault(normalized_surface, set()).add(assertion_id)
            if previous_subject and previous_subject != record.subject_id:
                self._remove_location_claim(assertion_id, previous_subject)
            if record.subject_id:
                self._attach_location_claim(assertion_id, record)
                if previous_subject != record.subject_id:
                    linked += 1
        if not self._pending_assertions.get(normalized_surface):
            self._pending_assertions.pop(normalized_surface, None)
        return linked

    @property
    def pending_count(self) -> int:
        """Assertions whose noncanonical subject is unresolved or ambiguous."""
        return sum(
            1
            for record in self._assertions.values()
            if record.subject_ref is not None and not record.subject_id
        )

    def _refresh_location_index(self, entity_id: str) -> None:
        """Keep the reverse index correct after one entity's history changes.

        Streaming-safe: safe to call after every single apply instead of only
        at the end of a full replay.
        """
        resolution = self.location_resolution(entity_id, datetime.now(UTC))
        current = resolution.fact.location_uri if resolution.status == "unique" else None
        previous = self._current_location.get(entity_id)
        if previous == current and (current is not None or entity_id not in self._current_location):
            return
        if previous is not None:
            bucket = self._by_location.get(previous)
            if bucket is not None:
                bucket.discard(entity_id)
                if not bucket:
                    del self._by_location[previous]
        if current is not None:
            self._by_location.setdefault(current, set()).add(entity_id)
            self._current_location[entity_id] = current
        else:
            self._current_location.pop(entity_id, None)

    def merge_entities(self, survivor_id: str, duplicate_id: str, event_time: datetime) -> None:
        """Fold a merged duplicate into its survivor (``EntityMerged`` projection).

        Moves the duplicate's location history onto the survivor, removes the
        duplicate from the entity and location indexes and records a redirect
        so point lookups on the old id can be chased. Idempotent: re-applying
        a merge is a no-op.
        """
        history = self._location_history.pop(duplicate_id, None)
        if history:
            target = self._location_history.setdefault(survivor_id, [])
            target.extend(history)
            target.sort(key=lambda e: (e.valid_from, e.assertion_id))
        record = self._entities.pop(duplicate_id, None)
        if record is not None:
            # tombstone: an EntitySplit can restore the entity view from here
            self._merged_records[duplicate_id] = record
        self._merged_into[duplicate_id] = survivor_id
        # assertions follow their subject through the merge
        for assertion_id, record in self._assertions.items():
            if record.subject_id == duplicate_id:
                record.subject_id = survivor_id
                self._attach_location_claim(assertion_id, record)
        for normalized in self._names_by_entity.get(duplicate_id, set()):
            self._resolve_pending_references(normalized)
        self._refresh_location_index(survivor_id)
        self._current_location.pop(duplicate_id, None)
        self.touch(event_time)

    def unmerge_entities(self, survivor_id: str, duplicate_id: str, event_time: datetime) -> None:
        """Undo an ``EntityMerged`` projection (``EntitySplit`` event).

        Restores the duplicate's entity view from the merge tombstone and
        clears the redirect. Assertions whose original subject was the
        duplicate move back with it, so the location indexes match the
        restored identity split.
        Idempotent: splitting an unmerged pair is a no-op.
        """
        record = self._merged_records.pop(duplicate_id, None)
        if record is None:
            return  # never merged (or already split): nothing to restore
        self._entities[duplicate_id] = record
        self._merged_into.pop(duplicate_id, None)
        for assertion_id, assertion in self._assertions.items():
            if assertion.original_subject_id == duplicate_id:
                if assertion.subject_id and assertion.subject_id != duplicate_id:
                    self._remove_location_claim(assertion_id, assertion.subject_id)
                assertion.subject_id = duplicate_id
                self._attach_location_claim(assertion_id, assertion)
        for normalized in self._names_by_entity.get(duplicate_id, set()):
            self._resolve_pending_references(normalized)
        self._refresh_location_index(survivor_id)
        self._refresh_location_index(duplicate_id)
        self.touch(event_time)

    # -- apply bookkeeping (per-event idempotency + checkpoint) ---------------

    def is_applied(self, event_id: str) -> bool:
        """True when this exact event was already folded into the model."""
        return event_id in self._processed_event_ids

    def mark_applied(
        self, event_id: str, sequence: int | None, event_time: datetime | None = None
    ) -> None:
        """Record one applied event and advance the checkpoint watermark."""
        del event_time  # in-memory replay has no durable apply timestamp
        self._applied_event_ids.add(event_id)
        self._processed_event_ids.add(event_id)
        if sequence is not None and (
            self._checkpoint_sequence is None or sequence > self._checkpoint_sequence
        ):
            self._checkpoint_sequence = sequence

    def mark_skipped(
        self, event_id: str, sequence: int | None, event_time: datetime | None = None
    ) -> None:
        """Record an unknown event as processed so future replay can resume."""
        del event_time
        self._processed_event_ids.add(event_id)
        if sequence is not None and (
            self._checkpoint_sequence is None or sequence > self._checkpoint_sequence
        ):
            self._checkpoint_sequence = sequence

    @property
    def checkpoint_sequence(self) -> int | None:
        """Highest log sequence folded into the model (checkpoint anchor)."""
        return self._checkpoint_sequence

    @property
    def applied_event_count(self) -> int:
        """Number of distinct events applied (for checkpoint reporting)."""
        return len(self._applied_event_ids)

    def touch(self, event_time: datetime) -> None:
        """Track the newest event time folded into the projection."""
        if self._last_event_time is None or event_time > self._last_event_time:
            self._last_event_time = event_time

    def touch_source(self, source_id: str, event_time: datetime) -> None:
        """Track the newest projected event attributed to a source."""
        source_times = getattr(self, "_source_last_event_time", None)
        if source_times is None:
            source_times = self._source_last_event_time = {}
        if source_id not in source_times or source_times[source_id] < event_time:
            source_times[source_id] = event_time

    def transaction(self) -> AbstractContextManager[object]:
        """Provide interface parity; in-memory writes are not transactional."""
        return nullcontext()

    def query_timeout(self, timeout_ms: int) -> AbstractContextManager[object]:
        """Keep interface parity; Python memory calls cannot be interrupted."""
        del timeout_ms
        return nullcontext()

    # -- read surface ---------------------------------------------------------

    def get_entity(self, entity_id: str) -> EntityView | None:
        """Q1 point lookup by canonical id."""
        record = self._entities.get(entity_id)
        if record is None:
            return None
        return EntityView(
            entity_id=entity_id,
            entity_type=record.entity_type,
            name=record.name,
            first_seen=record.first_seen,
            last_event_time=record.last_event_time,
        )

    def get_entities(self, entity_ids: Iterable[str]) -> dict[str, EntityView]:
        """Look up several live entities in memory."""
        return {
            entity_id: view
            for entity_id in set(entity_ids)
            if (view := self.get_entity(entity_id)) is not None
        }

    def merged_into(self, entity_id: str) -> str | None:
        """Survivor id when ``entity_id`` was merged away, else ``None``."""
        return self._merged_into.get(entity_id)

    def merged_into_many(self, entity_ids: Iterable[str]) -> dict[str, str]:
        """Return direct merge targets for several ids."""
        return {
            entity_id: self._merged_into[entity_id]
            for entity_id in set(entity_ids)
            if entity_id in self._merged_into
        }

    def find_by_name(self, name: str) -> list[EntityView]:
        """Exact-name lookup (case-insensitive) - used by the demo query API."""
        needle = name.casefold()
        return [
            self.get_entity(entity_id)
            for entity_id, record in self._entities.items()
            if record.name.casefold() == needle
        ]

    def find_entities_page(
        self,
        name: str,
        *,
        limit: int,
        offset: int,
        sort_by: str,
        descending: bool,
    ) -> QueryPage[EntityView]:
        """Find exact normalized primary-name and alias candidates."""
        normalized = normalize_surface(name)
        entity_ids = {
            self._canonical_id(entity_id)
            for entity_id in self._name_owners.get(normalized, set())
            if normalized
        }
        views = [
            view for entity_id in entity_ids if (view := self.get_entity(entity_id)) is not None
        ]
        views.sort(key=lambda view: view.entity_id)
        views.sort(key=lambda view: getattr(view, sort_by), reverse=descending)
        total = len(views)
        items = tuple(views[offset : offset + limit])
        return QueryPage(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
            has_more=offset + len(items) < total,
        )

    def catalog_entities_page(
        self,
        *,
        limit: int,
        offset: int,
        filter_col: str | None = None,
        filter_val: str | None = None,
        filter_operator: str = "contains",
        sort_by: str | None = None,
    ) -> QueryPage[EntityView]:
        """Return a stable bounded page of current live entities."""
        views = [
            view
            for entity_id in sorted(self._entities)
            if entity_id not in self._merged_into
            if (view := self.get_entity(entity_id)) is not None
        ]
        allowed = {"entity_id", "entity_type", "name", "first_seen", "last_event_time"}
        if filter_col and filter_val is not None and filter_col in allowed:
            views = [
                view
                for view in views
                if _catalog_filter_matches(getattr(view, filter_col), filter_val, filter_operator)
            ]
        if sort_by in allowed:
            views.sort(key=lambda view: _catalog_sort_key(getattr(view, sort_by)))
        else:
            views.sort(key=lambda view: view.entity_id)
        total = len(views)
        items = tuple(views[offset : offset + limit])
        return QueryPage(items, total, limit, offset, offset + len(items) < total)

    def quality_assertion_summary(self) -> dict:
        """Count active assertions and endpoint IDs in the in-memory projection."""
        active = [record for record in self._assertions.values() if record.status == "asserted"]
        linked = set()
        for record in active:
            if record.object.get("kind") == "entity" and record.subject_id:
                linked.add(record.subject_id)
                if record.object.get("value"):
                    linked.add(record.object["value"])
        return {
            "assertions": len(active),
            "with_sources": sum(bool(record.source_ids) for record in active),
            "linked_entity_ids": linked,
        }

    def catalog_assertions_page(
        self,
        *,
        limit: int,
        offset: int,
        filter_col: str | None = None,
        filter_val: str | None = None,
        filter_operator: str = "contains",
        sort_by: str | None = None,
    ) -> QueryPage[dict]:
        """Return an ordered bounded page of the assertion ledger."""
        assertion_ids = sorted(
            self._assertions,
            key=lambda assertion_id: (
                self._assertions[assertion_id].recorded_at,
                assertion_id,
            ),
            reverse=True,
        )
        items = [
            assertion
            for assertion_id in assertion_ids
            if (assertion := self.get_assertion(assertion_id)) is not None
        ]
        allowed = {
            "assertion_id",
            "subject_id",
            "subject_status",
            "predicate_iri",
            "valid_from",
            "valid_until",
            "recorded_at",
            "status",
            "evidence_quality",
        }
        if filter_col and filter_val is not None and filter_col in allowed:
            items = [
                item
                for item in items
                if _catalog_filter_matches(item.get(filter_col), filter_val, filter_operator)
            ]
        if sort_by in allowed:
            items.sort(key=lambda item: _catalog_sort_key(item.get(sort_by)))
        else:
            items.sort(
                key=lambda item: (item.get("recorded_at") or "", item["assertion_id"]),
                reverse=True,
            )
        total = len(items)
        page = tuple(items[offset : offset + limit])
        return QueryPage(page, total, limit, offset, offset + len(page) < total)

    def catalog_semantic_counts(self) -> dict[str, dict[str, int]]:
        """Aggregate current entity types and assertion predicates in memory."""
        entity_types = Counter(
            record.entity_type
            for entity_id, record in self._entities.items()
            if entity_id not in self._merged_into
        )
        predicates = Counter(
            str(assertion.predicate_iri)
            for assertion in self._assertions.values()
            if assertion.predicate_iri
        )
        return {
            "entity_types": dict(sorted(entity_types.items())),
            "assertion_predicates": dict(sorted(predicates.items())),
        }

    def current_location(self, entity_id: str) -> LocationFact | None:
        """Return the unique location active now, or ``None`` for none/conflict."""
        return self.location_resolution(entity_id, datetime.now(UTC)).fact

    def location_as_of(self, entity_id: str, instant: datetime) -> LocationFact | None:
        """Return the unique location active at ``instant`` under [from, until)."""
        return self.location_resolution(entity_id, instant).fact

    def location_resolution(self, entity_id: str, instant: datetime) -> LocationResolution:
        """Resolve location claims without silently choosing between conflicts."""
        if instant.tzinfo is None:
            raise ValueError("location lookup instant must be timezone-aware")
        canonical_id = self._canonical_id(entity_id)
        history = self._location_history.get(canonical_id, ())
        grouped: dict[str, list[_LocationEntry]] = {}
        for entry in history:
            assertion = self._assertions.get(entry.assertion_id)
            if assertion is None or assertion.status != "asserted":
                continue
            if entry.valid_from <= instant and (
                entry.valid_until is None or instant < entry.valid_until
            ):
                grouped.setdefault(entry.location_uri, []).append(entry)
        facts = tuple(
            LocationFact(
                location_uri=location_uri,
                as_of=format_instant(max(entry.valid_from for entry in entries)),
                source_ids=tuple(
                    sorted({source for entry in entries for source in entry.source_ids})
                ),
                assertion_ids=tuple(sorted(entry.assertion_id for entry in entries)),
            )
            for location_uri, entries in sorted(grouped.items())
        )
        if not facts:
            return LocationResolution("none")
        if len(facts) == 1:
            return LocationResolution("unique", fact=facts[0])
        return LocationResolution("conflict", conflicts=facts)

    def location_conflicts(
        self, entity_id: str, instant: datetime | None = None
    ) -> tuple[LocationFact, ...]:
        """Return all active distinct location values when the lookup conflicts."""
        at = instant or datetime.now(UTC)
        result = self.location_resolution(entity_id, at)
        return result.conflicts if result.status == "conflict" else ()

    def entities_at(self, location_uri: str, instant: datetime | None = None) -> set[str]:
        """Entities uniquely at ``location_uri`` at an instant.

        The query checks current assertion validity so an interval ending does
        not leave an expired value in the reverse projection.
        """
        at = instant or datetime.now(UTC)
        return {
            entity_id
            for entity_id in self._location_history
            if (fact := self.location_resolution(entity_id, at)).status == "unique"
            and fact.fact is not None
            and fact.fact.location_uri == location_uri
        }

    def stats(self, now: datetime | None = None) -> dict:
        """Return projection counts, apply latency, and source freshness."""
        from foundry.events import utc_now_iso

        current = now or parse_instant(utc_now_iso())
        last_event_time = getattr(self, "_last_event_time", None)
        source_times = getattr(self, "_source_last_event_time", {})
        current_facts = [
            resolution.fact
            for entity_id in self._location_history
            if (resolution := self.location_resolution(entity_id, current)).status == "unique"
            and resolution.fact is not None
        ]
        locations = {fact.location_uri for fact in current_facts}
        return {
            "entities": len(self._entities),
            "with_location": len(current_facts),
            "locations": len(locations),
            "assertions": len(self._assertions),
            "tracks": len(self._tracks),
            "pending_observations": self.pending_count,
            "pending_assertions": self.pending_count,
            "last_projected_event_time": (
                format_instant(last_event_time.astimezone(UTC)) if last_event_time else None
            ),
            "last_apply_event_sequence": None,
            "last_apply_event_recorded_at": None,
            "last_applied_at": None,
            "last_apply_latency_seconds": None,
            "source_freshness": [
                {
                    "source_id": source_id,
                    "last_recorded_event_at": format_instant(event_time.astimezone(UTC)),
                    "age_seconds": max(0.0, (current - event_time).total_seconds()),
                }
                for source_id, event_time in sorted(source_times.items())
            ],
        }

    # -- track store (tracking vertical, Phase 4) ------------------------------

    def add_track(self, payload: dict) -> None:
        """Fold one ``TrackObserved`` into the track store."""
        self._tracks[payload["track_id"]] = _TrackRecord(
            entity_id=payload["entity_id"],
            subject_name=payload.get("subject_name", ""),
            observation_ids=tuple(payload.get("observation_ids") or ()),
            source_ids=tuple(payload.get("source_ids") or ()),
        )

    def get_track(self, track_id: str) -> dict | None:
        """Ledger entry for one track (None when unknown)."""
        record = self._tracks.get(track_id)
        if record is None:
            return None
        return {
            "track_id": track_id,
            "entity_id": record.entity_id,
            "subject_name": record.subject_name,
            "observation_ids": list(record.observation_ids),
            "source_ids": list(record.source_ids),
        }

    def tracks_of(self, entity_id: str) -> list[dict]:
        """All tracks hypothesized about one entity."""
        return [
            self.get_track(track_id)
            for track_id, record in self._tracks.items()
            if record.entity_id == entity_id
        ]

    def tracks_page(self, entity_id: str, *, limit: int, offset: int) -> QueryPage[dict]:
        """Page tracks in stable track identifier order."""
        tracks = self.tracks_of(entity_id)
        tracks.sort(key=lambda track: track["track_id"])
        total = len(tracks)
        items = tuple(tracks[offset : offset + limit])
        return QueryPage(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
            has_more=offset + len(items) < total,
        )

    def geospatial_positions_page(
        self,
        *,
        limit: int,
        offset: int,
        bbox: tuple[float, float, float, float] | None = None,
        filter_col: str | None = None,
        filter_val: str | None = None,
        filter_operator: str = "contains",
        sort_by: str | None = None,
    ) -> QueryPage[dict]:
        """Return latest source-backed coordinates without implying they are live.

        Expired observations remain visible with their source timestamp. Conflicting
        coordinates at the same latest observation time remain separate records.
        """
        locations_by_entity: dict[str, dict[str, dict]] = {}
        now = datetime.now(UTC)

        for entity_id, history in self._location_history.items():
            entity = self.get_entity(entity_id)
            if entity is None:
                continue
            index = bisect_right(history, now, key=lambda item: item.valid_from) - 1
            while index >= 0:
                observed_at = history[index].valid_from
                same_time_start = index
                while (
                    same_time_start > 0 and history[same_time_start - 1].valid_from == observed_at
                ):
                    same_time_start -= 1
                valid_entries = []
                for entry in history[same_time_start : index + 1]:
                    assertion = self._assertions.get(entry.assertion_id)
                    coordinates = parse_crs84_location(entry.location_uri)
                    if (
                        assertion is not None
                        and assertion.status == "asserted"
                        and assertion.subject_status == "resolved"
                        and entry.source_ids
                        and coordinates is not None
                    ):
                        valid_entries.append((entry, assertion, coordinates))
                if valid_entries:
                    entity_locations: dict[str, dict] = {}
                    for entry, assertion, coordinates in valid_entries:
                        location = entity_locations.setdefault(
                            entry.location_uri,
                            {
                                "entity_id": entity_id,
                                "name": entity.name,
                                "entity_type": entity.entity_type,
                                "location_uri": entry.location_uri,
                                "latitude": coordinates[0],
                                "longitude": coordinates[1],
                                "observed_at": format_instant(observed_at),
                                "recorded_at": assertion.recorded_at,
                                "source_ids": set(),
                                "assertion_ids": set(),
                                "identity_reports": {},
                            },
                        )
                        location["source_ids"].update(assertion.source_ids)
                        location["assertion_ids"].add(entry.assertion_id)
                        for report in _identity_reports(assertion.evidence):
                            location["identity_reports"][tuple(sorted(report.items()))] = report
                    locations_by_entity[entity_id] = entity_locations
                    break
                index = same_time_start - 1

        positions = []
        for locations in locations_by_entity.values():
            conflict = len(locations) > 1
            for location in locations.values():
                positions.append(
                    {
                        **location,
                        "source_ids": sorted(location["source_ids"]),
                        "assertion_ids": sorted(location["assertion_ids"]),
                        "identity_reports": [
                            location["identity_reports"][key]
                            for key in sorted(location["identity_reports"])
                        ],
                        "location_conflict": conflict,
                    }
                )
        positions.sort(
            key=lambda item: (
                parse_instant(item["observed_at"]),
                item["entity_id"],
                item["location_uri"],
            ),
            reverse=True,
        )
        if bbox is not None:
            west, south, east, north = bbox
            positions = [
                item
                for item in positions
                if south <= item["latitude"] <= north
                and (
                    west <= item["longitude"] <= east
                    if west <= east
                    else item["longitude"] >= west or item["longitude"] <= east
                )
            ]
        allowed = {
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
        }
        if filter_col and filter_val is not None and filter_col in allowed:
            positions = [
                item
                for item in positions
                if _catalog_filter_matches(item.get(filter_col), filter_val, filter_operator)
            ]
        if sort_by in allowed:
            positions.sort(
                key=lambda item: (
                    _catalog_sort_key(item.get(sort_by)),
                    item["entity_id"],
                    item["location_uri"],
                )
            )
        else:
            positions.sort(
                key=lambda item: (
                    parse_instant(item["observed_at"]),
                    item["entity_id"],
                    item["location_uri"],
                ),
                reverse=True,
            )
        total = len(positions)
        items = tuple(positions[offset : offset + limit])
        return QueryPage(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
            has_more=offset + len(items) < total,
        )

    # -- assertion ledger (docs/architecture.md §4.2) -------------------------

    def add_assertion(self, payload: dict) -> None:
        """Fold one ``AssertionMade`` into the ledger."""
        assertion_id = payload["assertion_id"]
        subject_ref = payload.get("subject_ref")
        subject_id = payload.get("subject_id") or ""
        if subject_id:
            subject_id = self._canonical_id(subject_id)
        record = _AssertionRecord(
            subject_id=subject_id,
            predicate_iri=payload["predicate_iri"],
            object=dict(payload["object"]),
            valid_from=payload["valid_from"],
            valid_until=payload.get("valid_until", payload.get("valid_to")),
            source_ids=tuple(payload.get("source_ids") or ()),
            evidence=tuple(dict(item) for item in (payload.get("evidence") or ())),
            recorded_at=payload.get("recorded_at", ""),
            model_score=payload.get("model_score", payload.get("confidence")),
            evidence_quality=payload.get("evidence_quality", "unknown"),
            status="asserted",
            original_subject_id=payload.get("subject_id") or "",
            subject_ref=dict(subject_ref) if subject_ref else None,
            subject_status="unresolved" if subject_ref else "resolved",
        )
        self._assertions[assertion_id] = record
        superseded = payload.get("supersedes")
        if superseded is not None and superseded in self._assertions:
            previous = self._assertions[superseded]
            previous.status = "superseded"
            previous.superseded_by = assertion_id
            if previous.subject_id:
                self._refresh_location_index(previous.subject_id)
        if record.subject_ref:
            normalized = normalize_surface(record.subject_ref["surface_form"])
            self._pending_assertions.setdefault(normalized, set()).add(assertion_id)
            self._resolve_pending_references(normalized)
        else:
            self._attach_location_claim(assertion_id, record)

    def supersede_assertion(self, assertion_id: str, reason: str = "") -> None:
        """Retract one assertion without a replacement.

        Raises:
            ValueError: If the assertion is not in the ledger (log corruption).
        """
        record = self._assertions.get(assertion_id)
        if record is None:
            raise ValueError(f"assertion {assertion_id!r} not in ledger; log is corrupt")
        record.status = "retracted"
        record.superseded_reason = reason
        if record.subject_id:
            self._refresh_location_index(record.subject_id)

    def get_assertion(self, assertion_id: str) -> dict | None:
        """Full ledger entry for one assertion (None when unknown)."""
        record = self._assertions.get(assertion_id)
        if record is None:
            return None
        return {
            "assertion_id": assertion_id,
            "subject_id": record.subject_id,
            "subject_ref": dict(record.subject_ref) if record.subject_ref else None,
            "subject_status": record.subject_status,
            "predicate_iri": record.predicate_iri,
            "object": dict(record.object),
            "valid_from": record.valid_from,
            "valid_until": record.valid_until,
            "recorded_at": record.recorded_at,
            "source_ids": list(record.source_ids),
            "evidence": [dict(item) for item in record.evidence],
            "model_score": record.model_score,
            "evidence_quality": record.evidence_quality,
            "status": record.status,
            "superseded_by": record.superseded_by,
            "superseded_reason": record.superseded_reason,
        }

    def active_assertions(self, subject_id: str, predicate_iri: str | None = None) -> list[dict]:
        """Non-superseded assertions for a subject, optionally by relation.

        ``predicate_iri`` is the absolute relation IRI the ledger stores
        (``core:memberOf``); a bare local name is rejected rather than
        resolved, so a query can never silently match the wrong relation.

        Raises:
            ValueError: On a blank or relative ``predicate_iri``.
        """
        wanted = (
            require_absolute_iri(predicate_iri, "predicate_iri")
            if predicate_iri is not None
            else None
        )
        return [
            entry
            for entry in (
                self.get_assertion(aid)
                for aid, record in self._assertions.items()
                if record.subject_id == subject_id
                and record.status == "asserted"
                and (wanted is None or record.predicate_iri == wanted)
            )
            if entry is not None
        ]

    def assertions_as_of(
        self,
        subject_id: str,
        instant: datetime,
        predicate_iri: str | None = None,
    ) -> list[dict]:
        """Return resolved, non-superseded assertions valid at one instant.

        Validity is half-open: ``valid_from <= instant < valid_until``. An
        omitted end has no upper bound. This temporal read applies to every
        predicate, including relationships such as ``core:memberOf``; location
        lookups use the specialized conflict-aware ``location_resolution``.
        """
        if instant.tzinfo is None:
            raise ValueError("instant must be timezone-aware")
        wanted = (
            require_absolute_iri(predicate_iri, "predicate_iri")
            if predicate_iri is not None
            else None
        )
        canonical_subject = self._canonical_id(subject_id)
        matches = []
        for assertion_id, record in self._assertions.items():
            if (
                record.subject_id != canonical_subject
                or record.status != "asserted"
                or record.subject_status != "resolved"
                or (wanted is not None and record.predicate_iri != wanted)
            ):
                continue
            start = parse_instant(record.valid_from)
            end = parse_instant(record.valid_until) if record.valid_until else None
            if start <= instant and (end is None or instant < end):
                entry = self.get_assertion(assertion_id)
                if entry is not None:
                    matches.append(entry)
        return matches

    def assertions_as_of_page(
        self,
        subject_id: str,
        instant: datetime,
        *,
        predicate_iri: str | None = None,
        object_kind: str | None = None,
        limit: int,
        offset: int = 0,
    ) -> QueryPage[dict]:
        """Return an ordered bounded page of active assertions."""
        matches = self.assertions_as_of(subject_id, instant, predicate_iri)
        if object_kind is not None:
            matches = [item for item in matches if item["object"].get("kind") == object_kind]
        matches.sort(key=lambda item: (item["valid_from"], item["assertion_id"]))
        total = len(matches)
        items = tuple(matches[offset : offset + limit])
        return QueryPage(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
            has_more=offset + len(items) < total,
        )

    def assertion_history_page(
        self,
        subject_id: str,
        *,
        include_superseded: bool = True,
        predicate_iri: str | None = None,
        limit: int,
        offset: int,
        sort_by: str = "recorded_at",
        descending: bool = True,
    ) -> QueryPage[dict]:
        """Page all assertions currently assigned to the entity, including history."""
        canonical_subject = self._canonical_id(subject_id)
        wanted = (
            require_absolute_iri(predicate_iri, "predicate_iri")
            if predicate_iri is not None
            else None
        )
        matches = [
            item
            for assertion_id, record in self._assertions.items()
            if record.subject_id == canonical_subject
            and (include_superseded or record.status == "asserted")
            and (wanted is None or record.predicate_iri == wanted)
            if (item := self.get_assertion(assertion_id)) is not None
        ]
        matches.sort(
            key=lambda item: (item.get(sort_by) or "", item["assertion_id"]),
            reverse=descending,
        )
        total = len(matches)
        items = tuple(matches[offset : offset + limit])
        return QueryPage(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
            has_more=offset + len(items) < total,
        )

    def entities_at_page(
        self, location_uri: str, instant: datetime, *, limit: int, offset: int
    ) -> QueryPage[str]:
        """Page unique-location matches in canonical identifier order."""
        entities = sorted(self.entities_at(location_uri, instant))
        total = len(entities)
        items = tuple(entities[offset : offset + limit])
        return QueryPage(
            items=items,
            total=total,
            limit=limit,
            offset=offset,
            has_more=offset + len(items) < total,
        )

    # -- internal maintenance (projector-only, keeps indexes consistent) -------

    def save_snapshot(self, path) -> None:
        """Persist the model state for incremental resume (a cache, not truth).

        The event log stays the single source of truth (ADR-0002/0004); the
        snapshot only spares a server restart a full replay. Written
        atomically (tmp + rename).
        """
        path = path if isinstance(path, Path) else Path(path)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(pickle.dumps(self, protocol=pickle.HIGHEST_PROTOCOL))
        tmp.replace(path)

    @staticmethod
    def load_snapshot(path) -> ReadModel | None:
        """Restore a persisted model; ``None`` when missing or corrupt.

        A corrupt cache degrades to a full replay — it must never take the
        console down, so any deserialization problem is swallowed here.
        """
        path = path if isinstance(path, Path) else Path(path)
        if not path.exists():
            return None
        try:
            model = pickle.loads(path.read_bytes())
        except Exception:
            return None
        return model if isinstance(model, ReadModel) else None

    def rebuild_location_index(self) -> None:
        """Recompute unique-current-location indexes from active assertions."""
        self._by_location = {}
        self._current_location = {}
        for entity_id in self._location_history:
            self._refresh_location_index(entity_id)
