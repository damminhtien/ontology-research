"""PostgreSQL adapters for the operational identity registry.

The event log remains authoritative. These tables are disposable projections
that can be rebuilt by ``tools/project_events.py``.
"""

from __future__ import annotations

import atexit
import json
import threading
import weakref
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from pathlib import Path
from typing import TYPE_CHECKING

from foundry.identity import (
    IdentityEvidence,
    IdentityRecord,
    IdentityStore,
    SourceRecordIdentity,
    normalize_name,
)

if TYPE_CHECKING:
    from psycopg import Connection


MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations" / "postgres"


class PostgresDatabase:
    """Bounded psycopg connection pool with nested transaction support."""

    def __init__(
        self,
        dsn: str,
        *,
        min_connections: int = 1,
        max_connections: int = 16,
        pool_timeout: float = 30.0,
    ) -> None:
        """Bind a bounded connection pool to one libpq connection string."""
        if not dsn.strip():
            raise ValueError("PostgreSQL DSN must be non-empty")
        if min_connections < 0 or max_connections < max(1, min_connections):
            raise ValueError("invalid PostgreSQL connection pool bounds")
        if pool_timeout <= 0:
            raise ValueError("pool_timeout must be positive")
        try:
            from psycopg_pool import ConnectionPool
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL storage requires psycopg_pool; install project requirements"
            ) from exc
        self.dsn = dsn
        self._pool_timeout = pool_timeout
        self._pool = ConnectionPool(
            conninfo=dsn,
            min_size=min_connections,
            max_size=max_connections,
            timeout=pool_timeout,
            open=False,
        )
        self._pool_open_lock = threading.Lock()
        self._pool_opened = False
        self._pool_finalizer = weakref.finalize(self, self._pool.close)
        self._current: ContextVar[Connection | None] = ContextVar(
            f"foundry_pg_connection_{id(self)}", default=None
        )

    def _open_pool(self) -> None:
        """Start the pool once, when the first connection is requested."""
        if self._pool_opened:
            return
        with self._pool_open_lock:
            if not self._pool_opened:
                self._pool.open(wait=False)
                self._pool_opened = True

    @contextmanager
    def connection(self) -> Iterator[Connection]:
        """Use the active transaction connection or open a short-lived one."""
        active = self._current.get()
        if active is not None:
            yield active
            return
        self._open_pool()
        with self._pool.connection(timeout=self._pool_timeout) as connection:
            yield connection

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        """Open one transaction, reusing it for nested adapter operations."""
        active = self._current.get()
        if active is not None:
            yield active
            return
        self._open_pool()
        with self._pool.connection(timeout=self._pool_timeout) as connection:
            token: Token[Connection | None] = self._current.set(connection)
            try:
                yield connection
            finally:
                self._current.reset(token)

    def close(self) -> None:
        """Close pooled connections when the owning process or test is done."""
        if self._pool_finalizer.alive:
            self._pool_finalizer()

    def migrate(self) -> None:
        """Apply each ordered SQL migration once and record its completion."""
        migrations = sorted(MIGRATIONS.glob("*.sql"))
        if not migrations:
            return
        with self.transaction() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS foundry_schema_migrations (
                       version text PRIMARY KEY,
                       applied_at timestamptz NOT NULL DEFAULT now()
                   )"""
            )
        for migration in migrations:
            with self.transaction() as connection:
                connection.execute("SELECT pg_advisory_xact_lock(628041902118)")
                exists = connection.execute(
                    "SELECT 1 FROM foundry_schema_migrations WHERE version = %s",
                    (migration.name,),
                ).fetchone()
                if exists is not None:
                    continue
                connection.execute(migration.read_text(encoding="utf-8"), prepare=False)
                connection.execute(
                    "INSERT INTO foundry_schema_migrations(version) VALUES (%s)",
                    (migration.name,),
                )

    def reset_projection(self) -> None:
        """Clear rebuildable identity and read projections, preserving the log."""
        with self.transaction() as connection:
            connection.execute(
                """TRUNCATE TABLE projection_events, projection_source_freshness,
                   read_current_positions, read_tracks, read_assertions,
                   read_entity_names, read_entities,
                   identity_cannot_links, identity_source_records, identity_merges,
                   identity_external_ids, identity_alias_tokens, identity_aliases,
                   identity_entities"""
            )
            connection.execute(
                """UPDATE projection_state SET checkpoint_sequence = NULL,
                   applied_count = 0, last_event_time = NULL WHERE singleton = TRUE"""
            )

    def verify_projection(self, expected_sequence: int) -> dict[str, object]:
        """Check the durable checkpoint and event ledger against an event log."""
        with self.connection() as connection:
            row = connection.execute(
                """SELECT checkpoint_sequence, applied_count,
                          (SELECT count(*) FROM projection_events),
                          (SELECT max(sequence) FROM projection_events),
                          (SELECT count(*) FROM projection_events WHERE applied)
                   FROM projection_state WHERE singleton = TRUE"""
            ).fetchone()
        checkpoint, applied_count, recorded, maximum, actual_applied = row or (None, 0, 0, None, 0)
        expected_checkpoint = expected_sequence or None
        return {
            "expected_sequence": expected_sequence,
            "checkpoint_sequence": checkpoint,
            "applied_count": applied_count,
            "recorded_event_count": recorded,
            "maximum_recorded_sequence": maximum,
            "consistent": (
                (checkpoint or 0) == expected_sequence
                and maximum == expected_checkpoint
                and recorded == expected_sequence
                and applied_count == actual_applied
            ),
        }


_shared_database_lock = threading.Lock()
_shared_databases: dict[str, PostgresDatabase] = {}


def shared_database(dsn: str) -> PostgresDatabase:
    """Reuse one bounded pool per DSN within the current process."""
    with _shared_database_lock:
        database = _shared_databases.get(dsn)
        if database is None:
            database = PostgresDatabase(dsn)
            _shared_databases[dsn] = database
        return database


def close_shared_databases() -> None:
    """Close process-wide pools during application or interpreter shutdown."""
    with _shared_database_lock:
        databases = tuple(_shared_databases.values())
        _shared_databases.clear()
    for database in databases:
        database.close()


atexit.register(close_shared_databases)


class PostgresIdentityStore(IdentityStore):
    """PostgreSQL-backed identity indexes with no process-local state cache."""

    def __init__(self, database: PostgresDatabase) -> None:
        """Use the shared database connection manager for identity state."""
        self.database = database

    def transaction(self):
        """Share the database transaction with identity and read projections."""
        return self.database.transaction()

    def upsert(self, entity_id: str, entity_type: str) -> None:
        """Create an identity row or reject an existing type mismatch."""
        with self.database.connection() as connection:
            row = connection.execute(
                """INSERT INTO identity_entities(entity_id, entity_type)
                   VALUES (%s, %s) ON CONFLICT (entity_id) DO NOTHING
                   RETURNING entity_type""",
                (entity_id, entity_type),
            ).fetchone()
            if row is None:
                row = connection.execute(
                    "SELECT entity_type FROM identity_entities WHERE entity_id = %s",
                    (entity_id,),
                ).fetchone()
            if row is None or row[0] != entity_type:
                current_type = row[0] if row else None
                raise ValueError(
                    f"type conflict for {entity_id}: {current_type!r} vs {entity_type!r}"
                )

    def register_entities_batch(self, registrations: Iterable[Mapping[str, object]]) -> None:
        """Insert identity records and their indexes with set-based statements."""
        entities: dict[str, dict[str, object]] = {}
        for registration in registrations:
            entity_id = str(registration["entity_id"])
            entity_type = str(registration["entity_type"])
            entry = entities.setdefault(
                entity_id,
                {
                    "entity_type": entity_type,
                    "aliases": [],
                    "external_ids": [],
                    "source_records": [],
                },
            )
            if entry["entity_type"] != entity_type:
                raise ValueError(
                    f"type conflict for {entity_id}: {entry['entity_type']!r} vs {entity_type!r}"
                )
            entry["aliases"].extend(str(alias) for alias in registration.get("aliases") or ())
            entry["external_ids"].extend(registration.get("external_ids") or ())
            source_record = registration.get("source_record")
            if source_record is not None:
                entry["source_records"].append(tuple(source_record))

        entity_rows = [(entity_id, data["entity_type"]) for entity_id, data in entities.items()]
        source_records: dict[tuple[str, str], str] = {}
        alias_rows: set[tuple[str, str, str]] = set()
        external_rows: set[tuple[str, str, str]] = set()
        token_rows: set[tuple[str, str]] = set()
        for entity_id, data in entities.items():
            for alias in data["aliases"]:
                normalized = normalize_name(alias)
                if not normalized:
                    continue
                alias_rows.add((entity_id, normalized, alias))
                token_rows.update((token, normalized) for token in normalized.split())
            external_rows.update(
                (entity_id, str(namespace), str(external_id))
                for namespace, external_id in data["external_ids"]
            )
            for source_id, record_id in data["source_records"]:
                key = (source_id, record_id)
                prior_owner = source_records.setdefault(key, entity_id)
                if prior_owner != entity_id:
                    raise ValueError(
                        f"source record {source_id}::{record_id} appears more than once"
                    )

        with self.database.connection() as connection:
            inserted_entities = connection.execute(
                """INSERT INTO identity_entities(entity_id, entity_type)
                   SELECT entity_id, entity_type
                   FROM unnest(%s::text[], %s::text[]) AS input(entity_id, entity_type)
                   ON CONFLICT (entity_id) DO NOTHING
                   RETURNING entity_id""",
                (
                    [entity_id for entity_id, _ in entity_rows],
                    [entity_type for _, entity_type in entity_rows],
                ),
            ).fetchall()
            if len(inserted_entities) != len(entity_rows):
                existing = connection.execute(
                    """SELECT entity_id, entity_type FROM identity_entities
                       WHERE entity_id = ANY(%s)""",
                    ([entity_id for entity_id, _ in entity_rows],),
                ).fetchall()
                existing_types = dict(existing)
                for entity_id, entity_type in entity_rows:
                    if existing_types.get(entity_id) != entity_type:
                        raise ValueError(
                            f"type conflict for {entity_id}: "
                            f"{existing_types.get(entity_id)!r} vs {entity_type!r}"
                        )

            if alias_rows:
                entity_ids, normalized_aliases, surfaces = zip(*sorted(alias_rows), strict=True)
                connection.execute(
                    """INSERT INTO identity_aliases(entity_id, normalized_alias, surface)
                       SELECT entity_id, normalized_alias, surface
                       FROM unnest(%s::text[], %s::text[], %s::text[])
                         AS input(entity_id, normalized_alias, surface)
                       ON CONFLICT DO NOTHING""",
                    (list(entity_ids), list(normalized_aliases), list(surfaces)),
                )
                tokens, token_aliases = zip(*sorted(token_rows), strict=True)
                connection.execute(
                    """INSERT INTO identity_alias_tokens(token, normalized_alias)
                       SELECT token, normalized_alias
                       FROM unnest(%s::text[], %s::text[])
                         AS input(token, normalized_alias)
                       ON CONFLICT DO NOTHING""",
                    (list(tokens), list(token_aliases)),
                )

            if external_rows:
                entity_ids, namespaces, external_ids = zip(*sorted(external_rows), strict=True)
                connection.execute(
                    """INSERT INTO identity_external_ids(entity_id, namespace, external_id)
                       SELECT entity_id, namespace, external_id
                       FROM unnest(%s::text[], %s::text[], %s::text[])
                         AS input(entity_id, namespace, external_id)
                       ON CONFLICT DO NOTHING""",
                    (list(entity_ids), list(namespaces), list(external_ids)),
                )

            if source_records:
                keys = sorted(source_records)
                source_ids, record_ids = zip(*keys, strict=True)
                owners = [source_records[key] for key in keys]
                inserted_records = connection.execute(
                    """INSERT INTO identity_source_records(source_id, record_id, entity_id)
                       SELECT source_id, record_id, entity_id
                       FROM unnest(%s::text[], %s::text[], %s::text[])
                         AS input(source_id, record_id, entity_id)
                       ON CONFLICT (source_id, record_id) DO NOTHING
                       RETURNING source_id, record_id""",
                    (list(source_ids), list(record_ids), owners),
                ).fetchall()
                if len(inserted_records) != len(keys):
                    existing = connection.execute(
                        """SELECT source_id, record_id, entity_id
                           FROM identity_source_records
                           WHERE (source_id, record_id) IN (
                             SELECT source_id, record_id
                             FROM unnest(%s::text[], %s::text[])
                               AS input(source_id, record_id)
                           )""",
                        (list(source_ids), list(record_ids)),
                    ).fetchall()
                    existing_owners = {
                        (source, record): owner for source, record, owner in existing
                    }
                    for key, owner in source_records.items():
                        if existing_owners.get(key) != owner:
                            raise ValueError(
                                f"source record {key[0]}::{key[1]} is already assigned to "
                                f"{existing_owners.get(key, 'unknown')}"
                            )

    def get(self, entity_id: str) -> IdentityRecord | None:
        """Fetch one entity and its attached identifiers."""
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT entity_type FROM identity_entities WHERE entity_id = %s",
                (entity_id,),
            ).fetchone()
            if row is None:
                return None
            aliases = connection.execute(
                "SELECT surface FROM identity_aliases WHERE entity_id = %s ORDER BY surface",
                (entity_id,),
            ).fetchall()
            external = connection.execute(
                """SELECT namespace, external_id FROM identity_external_ids
                   WHERE entity_id = %s ORDER BY namespace, external_id""",
                (entity_id,),
            ).fetchall()
        external_ids: dict[str, set[str]] = {}
        for namespace, external_id in external:
            external_ids.setdefault(namespace, set()).add(external_id)
        return IdentityRecord(
            entity_type=row[0],
            aliases={surface for (surface,) in aliases},
            external_ids=external_ids,
        )

    def get_many(self, entity_ids: Iterable[str]) -> dict[str, IdentityRecord]:
        """Fetch identity records and their aliases with three bounded queries."""
        requested = set(entity_ids)
        if not requested:
            return {}
        with self.database.connection() as connection:
            entity_rows = connection.execute(
                "SELECT entity_id, entity_type FROM identity_entities WHERE entity_id = ANY(%s)",
                (list(requested),),
            ).fetchall()
            alias_rows = connection.execute(
                "SELECT entity_id, surface FROM identity_aliases "
                "WHERE entity_id = ANY(%s) ORDER BY entity_id, surface",
                (list(requested),),
            ).fetchall()
            external_rows = connection.execute(
                """SELECT entity_id, namespace, external_id FROM identity_external_ids
                   WHERE entity_id = ANY(%s) ORDER BY entity_id, namespace, external_id""",
                (list(requested),),
            ).fetchall()
        records = {
            entity_id: IdentityRecord(entity_type=entity_type)
            for entity_id, entity_type in entity_rows
        }
        for entity_id, surface in alias_rows:
            records[entity_id].aliases.add(surface)
        for entity_id, namespace, external_id in external_rows:
            records[entity_id].external_ids.setdefault(namespace, set()).add(external_id)
        return records

    def entity_ids(self) -> Iterable[str]:
        """List canonical and merged entity ids."""
        with self.database.connection() as connection:
            return [
                row[0]
                for row in connection.execute(
                    "SELECT entity_id FROM identity_entities ORDER BY entity_id"
                ).fetchall()
            ]

    def live_entity_count(self) -> int:
        """Count live identities in SQL without materializing their ids."""
        with self.database.connection() as connection:
            row = connection.execute(
                """SELECT count(*) FROM identity_entities e
                   WHERE NOT EXISTS (
                       SELECT 1 FROM identity_merges m WHERE m.duplicate_id = e.entity_id
                   )"""
            ).fetchone()
        return row[0]

    def bind_alias(self, entity_id: str, alias: str) -> None:
        """Add an alias and maintain its exact and token indexes."""
        normalized = normalize_name(alias)
        if not normalized:
            return
        with self.database.connection() as connection:
            connection.execute(
                """WITH alias_binding AS (
                       INSERT INTO identity_aliases(entity_id, normalized_alias, surface)
                       VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
                       RETURNING 1
                   )
                   INSERT INTO identity_alias_tokens(token, normalized_alias)
                   SELECT token, %s FROM unnest(%s::text[]) AS token
                   ON CONFLICT DO NOTHING""",
                (entity_id, normalized, alias, normalized, normalized.split()),
            )

    def unbind_alias(self, alias: str, entity_id: str) -> None:
        """Remove one alias binding and prune orphaned token rows."""
        normalized = normalize_name(alias)
        with self.database.connection() as connection:
            connection.execute(
                """DELETE FROM identity_aliases
                   WHERE entity_id = %s AND normalized_alias = %s AND surface = %s""",
                (entity_id, normalized, alias),
            )
            remaining = connection.execute(
                "SELECT 1 FROM identity_aliases WHERE normalized_alias = %s LIMIT 1",
                (normalized,),
            ).fetchone()
            if remaining is None:
                connection.execute(
                    "DELETE FROM identity_alias_tokens WHERE normalized_alias = %s", (normalized,)
                )

    def alias_owners(self, alias_norm: str) -> set[str]:
        """Return every canonical id bound to a normalized alias."""
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT entity_id FROM identity_aliases WHERE normalized_alias = %s",
                (alias_norm,),
            ).fetchall()
        return {row[0] for row in rows}

    def alias_owners_many(self, aliases: Iterable[str]) -> dict[str, set[str]]:
        """Fetch owner sets for a batch of normalized aliases in one query."""
        requested = set(aliases)
        if not requested:
            return {}
        with self.database.connection() as connection:
            rows = connection.execute(
                """SELECT normalized_alias, entity_id FROM identity_aliases
                   WHERE normalized_alias = ANY(%s)
                   GROUP BY normalized_alias, entity_id""",
                (list(requested),),
            ).fetchall()
        result = {alias: set() for alias in requested}
        for alias, entity_id in rows:
            result[alias].add(entity_id)
        return result

    def bind_external(self, entity_id: str, source: str, external_id: str) -> None:
        """Add a namespace-scoped external identifier binding."""
        with self.database.connection() as connection:
            connection.execute(
                """INSERT INTO identity_external_ids(entity_id, namespace, external_id)
                   VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""",
                (entity_id, source, external_id),
            )

    def unbind_external(self, source: str, external_id: str, entity_id: str) -> None:
        """Remove one namespace-scoped external identifier binding."""
        with self.database.connection() as connection:
            connection.execute(
                """DELETE FROM identity_external_ids
                   WHERE entity_id = %s AND namespace = %s AND external_id = %s""",
                (entity_id, source, external_id),
            )

    def external_owners(self, source: str, external_id: str) -> set[str]:
        """Return all entities claiming a possibly reused external id."""
        with self.database.connection() as connection:
            rows = connection.execute(
                """SELECT entity_id FROM identity_external_ids
                   WHERE namespace = %s AND external_id = %s""",
                (source, external_id),
            ).fetchall()
        return {row[0] for row in rows}

    def detach_bindings(
        self, entity_id: str
    ) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
        """Remove all aliases and external ids, returning the moved values."""
        record = self.get(entity_id)
        if record is None:
            raise ValueError(f"unknown canonical id {entity_id}")
        aliases = tuple(sorted(record.aliases))
        external = tuple(
            sorted(
                (source, value)
                for source, values in record.external_ids.items()
                for value in values
            )
        )
        with self.database.transaction():
            for alias in aliases:
                self.unbind_alias(alias, entity_id)
            for source, value in external:
                self.unbind_external(source, value, entity_id)
        return aliases, external

    def candidate_aliases(self, tokens: set[str]) -> dict[str, int]:
        """Return normalized aliases with shared-token counts."""
        if not tokens:
            return {}
        with self.database.connection() as connection:
            rows = connection.execute(
                """SELECT normalized_alias, count(DISTINCT token)::integer
                   FROM identity_alias_tokens WHERE token = ANY(%s)
                   GROUP BY normalized_alias""",
                (list(tokens),),
            ).fetchall()
        return dict(rows)

    def record_merge(self, duplicate_id: str, survivor_id: str) -> None:
        """Persist a duplicate-to-survivor redirect."""
        with self.database.connection() as connection:
            connection.execute(
                """INSERT INTO identity_merges(duplicate_id, survivor_id)
                   VALUES (%s, %s) ON CONFLICT (duplicate_id)
                   DO UPDATE SET survivor_id = EXCLUDED.survivor_id""",
                (duplicate_id, survivor_id),
            )

    def clear_merge(self, duplicate_id: str) -> None:
        """Remove a redirect when a merge is split."""
        with self.database.connection() as connection:
            connection.execute(
                "DELETE FROM identity_merges WHERE duplicate_id = %s", (duplicate_id,)
            )

    def merge_redirects(self) -> Mapping[str, str]:
        """Return all persisted merge redirects."""
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT duplicate_id, survivor_id FROM identity_merges ORDER BY duplicate_id"
            ).fetchall()
        return dict(rows)

    def merge_targets(self, entity_ids: Iterable[str]) -> dict[str, str]:
        """Fetch redirects for only the requested entity ids."""
        requested = set(entity_ids)
        if not requested:
            return {}
        with self.database.connection() as connection:
            rows = connection.execute(
                """SELECT duplicate_id, survivor_id FROM identity_merges
                   WHERE duplicate_id = ANY(%s)""",
                (list(requested),),
            ).fetchall()
        return dict(rows)

    def source_record_owner(self, source_record: SourceRecordIdentity) -> str | None:
        """Return the canonical owner of one source-local record key."""
        with self.database.connection() as connection:
            row = connection.execute(
                """SELECT entity_id FROM identity_source_records
                   WHERE source_id = %s AND record_id = %s""",
                (source_record.source_id, source_record.record_id),
            ).fetchone()
        return row[0] if row else None

    def bind_source_record(self, source_record: SourceRecordIdentity, entity_id: str) -> None:
        """Bind a source record once, rejecting any conflicting owner."""
        with self.database.connection() as connection:
            row = connection.execute(
                """INSERT INTO identity_source_records(source_id, record_id, entity_id)
                   VALUES (%s, %s, %s) ON CONFLICT (source_id, record_id) DO NOTHING
                   RETURNING entity_id""",
                (source_record.source_id, source_record.record_id, entity_id),
            ).fetchone()
            if row is None:
                row = connection.execute(
                    """SELECT entity_id FROM identity_source_records
                       WHERE source_id = %s AND record_id = %s""",
                    (source_record.source_id, source_record.record_id),
                ).fetchone()
            if row is None or row[0] != entity_id:
                owner = row[0] if row else "unknown"
                raise ValueError(
                    f"source record {source_record.source_id}::{source_record.record_id} "
                    f"is already assigned to {owner}"
                )

    def source_records(self) -> Mapping[SourceRecordIdentity, str]:
        """Return the source-record index for replay and audits."""
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT source_id, record_id, entity_id FROM identity_source_records"
            ).fetchall()
        return {SourceRecordIdentity(source, record): entity for source, record, entity in rows}

    def add_cannot_link(self, left_id: str, right_id: str, evidence: IdentityEvidence) -> None:
        """Persist one symmetric cannot-link pair and its evidence."""
        left, right = sorted((left_id, right_id))
        with self.database.connection() as connection:
            connection.execute(
                """INSERT INTO identity_cannot_links(left_id, right_id, evidence)
                   VALUES (%s, %s, %s::jsonb) ON CONFLICT DO NOTHING""",
                (left, right, json.dumps(evidence.to_dict())),
            )

    def cannot_links(self) -> Mapping[tuple[str, str], IdentityEvidence]:
        """Return all cannot-link constraints with parsed evidence."""
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT left_id, right_id, evidence FROM identity_cannot_links"
            ).fetchall()
        return {
            (left, right): IdentityEvidence.from_dict(evidence) for left, right, evidence in rows
        }

    def cannot_link_evidence(self, left_id: str, right_id: str) -> IdentityEvidence | None:
        """Fetch one indexed pair constraint and its evidence."""
        left, right = sorted((left_id, right_id))
        with self.database.connection() as connection:
            row = connection.execute(
                """SELECT evidence FROM identity_cannot_links
                   WHERE left_id = %s AND right_id = %s""",
                (left, right),
            ).fetchone()
        return IdentityEvidence.from_dict(row[0]) if row else None

    def cannot_link_between_components(
        self, left_id: str, right_id: str
    ) -> IdentityEvidence | None:
        """Find a cannot-link between merge components through indexed SQL."""
        sql = """WITH RECURSIVE
            left_component(entity_id) AS (
                SELECT %s::text
                UNION
                SELECT m.duplicate_id FROM identity_merges m
                JOIN left_component c ON m.survivor_id = c.entity_id
            ),
            right_component(entity_id) AS (
                SELECT %s::text
                UNION
                SELECT m.duplicate_id FROM identity_merges m
                JOIN right_component c ON m.survivor_id = c.entity_id
            )
            SELECT evidence FROM identity_cannot_links c
            WHERE (c.left_id IN (SELECT entity_id FROM left_component)
                   AND c.right_id IN (SELECT entity_id FROM right_component))
               OR (c.right_id IN (SELECT entity_id FROM left_component)
                   AND c.left_id IN (SELECT entity_id FROM right_component))
            LIMIT 1"""
        with self.database.connection() as connection:
            row = connection.execute(sql, (left_id, right_id)).fetchone()
        return IdentityEvidence.from_dict(row[0]) if row else None
