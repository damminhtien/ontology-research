"""Query-count checks for batched PostgreSQL identity reads."""

from __future__ import annotations

from contextlib import contextmanager

from foundry.postgres import PostgresIdentityStore


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _Connection:
    def __init__(self):
        self.queries = []

    def execute(self, query, params):
        self.queries.append((query, params))
        if "FROM identity_entities" in query:
            return _Result([("entity:a", "Vessel"), ("entity:b", "Aircraft")])
        if "FROM identity_aliases" in query and "normalized_alias = ANY" in query:
            return _Result([("patrol vessel", "entity:a"), ("patrol vessel", "entity:b")])
        if "FROM identity_aliases" in query:
            return _Result([("entity:a", "Patrol Vessel")])
        if "FROM identity_external_ids" in query:
            return _Result([("entity:b", "icao24", "abc123")])
        if "FROM identity_merges" in query:
            return _Result([("entity:old", "entity:a")])
        raise AssertionError(f"unexpected query: {query}")


class _Database:
    def __init__(self):
        self.connection_value = _Connection()

    @contextmanager
    def connection(self):
        yield self.connection_value


def test_identity_batch_reads_use_bounded_queries_and_preserve_records():
    database = _Database()
    store = PostgresIdentityStore(database)

    records = store.get_many(["entity:a", "entity:b", "missing"])
    assert records["entity:a"].entity_type == "Vessel"
    assert records["entity:a"].aliases == {"Patrol Vessel"}
    assert records["entity:b"].external_ids == {"icao24": {"abc123"}}
    assert len(database.connection_value.queries) == 3

    owners = store.alias_owners_many(["patrol vessel", "no match"])
    assert owners == {
        "patrol vessel": {"entity:a", "entity:b"},
        "no match": set(),
    }
    assert len(database.connection_value.queries) == 4

    assert store.merge_targets(["entity:old", "entity:a"]) == {"entity:old": "entity:a"}
    assert len(database.connection_value.queries) == 5
    assert "WHERE duplicate_id = ANY(%s)" in database.connection_value.queries[-1][0]


def test_identity_batch_reads_skip_database_for_empty_inputs():
    database = _Database()
    store = PostgresIdentityStore(database)

    assert store.get_many([]) == {}
    assert store.alias_owners_many([]) == {}
    assert store.merge_targets([]) == {}
    assert database.connection_value.queries == []
