"""Query-count checks for batched operational entity reads."""

from __future__ import annotations

from contextlib import contextmanager

from foundry.postgres_readmodel import PostgresReadModelStore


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
        if "FROM read_entities" in query and "merged_into IS NULL" in query:
            return _Result(
                [
                    (
                        "entity:live",
                        "Organization",
                        "Live Operator",
                        "2026-01-01T00:00:00Z",
                        "2026-01-02T00:00:00Z",
                    )
                ]
            )
        if "FROM read_entities" in query:
            return _Result([("entity:old", "entity:live")])
        raise AssertionError(f"unexpected query: {query}")


class _Database:
    def __init__(self):
        self.connection_value = _Connection()

    @contextmanager
    def connection(self):
        yield self.connection_value


def test_batched_entity_and_merge_reads_use_one_query_each():
    database = _Database()
    model = PostgresReadModelStore(database)

    entities = model.get_entities(["entity:live", "missing"])
    assert entities["entity:live"].name == "Live Operator"
    assert len(database.connection_value.queries) == 1

    redirects = model.merged_into_many(["entity:old", "entity:live"])
    assert redirects == {"entity:old": "entity:live"}
    assert len(database.connection_value.queries) == 2


def test_batched_entity_reads_skip_database_for_empty_inputs():
    database = _Database()
    model = PostgresReadModelStore(database)

    assert model.get_entities([]) == {}
    assert model.merged_into_many([]) == {}
    assert database.connection_value.queries == []
