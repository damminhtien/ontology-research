"""Catalog preview filters are applied inside bounded read-model pages."""

from __future__ import annotations

from foundry.postgres_readmodel import _catalog_filter_clause


def test_postgres_catalog_filter_keeps_user_value_parameterized():
    value = "x' OR 1=1 --"

    clause = _catalog_filter_clause("name", value, "eq")

    assert clause is not None
    sql, params = clause
    assert value not in sql
    assert params == (value,)
    assert _catalog_filter_clause("latitude", "not-a-number", "gt", "number") is None
