"""Unit checks for pooled PostgreSQL connection lifecycle."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from types import SimpleNamespace

from foundry.postgres import PostgresDatabase


def test_database_opens_one_bounded_pool_and_reuses_nested_connection(monkeypatch):
    pools = []

    class FakePool:
        def __init__(self, *, conninfo, min_size, max_size, timeout, open):
            self.settings = (conninfo, min_size, max_size, timeout, open)
            self.open_calls = []
            self.connection_calls = 0
            self.closed = False
            pools.append(self)

        def open(self, *, wait):
            self.open_calls.append(wait)

        @contextmanager
        def connection(self, *, timeout):
            self.connection_calls += 1
            yield connection

        def close(self):
            self.closed = True

    connection = object()
    monkeypatch.setitem(sys.modules, "psycopg_pool", SimpleNamespace(ConnectionPool=FakePool))
    database = PostgresDatabase("dbname=example", max_connections=8)

    with database.connection() as first:
        assert first is connection
    with database.transaction() as transaction, database.connection() as nested:
        assert nested is transaction is connection

    assert len(pools) == 1
    assert pools[0].settings == ("dbname=example", 1, 8, 30.0, False)
    assert pools[0].open_calls == [False]
    assert pools[0].connection_calls == 2
    database.close()
    assert pools[0].closed
