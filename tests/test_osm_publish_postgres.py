"""OSM publication integration tests; require an explicitly dedicated database."""

from __future__ import annotations

import os
from types import SimpleNamespace

import psycopg
import pytest

from tools import import_osm_geofabrik as importer


@pytest.fixture()
def osm_database():
    dsn = os.environ.get("FOUNDRY_TEST_OSM_DATABASE_URL")
    if not dsn:
        pytest.skip(
            "set FOUNDRY_TEST_OSM_DATABASE_URL to a dedicated codex_osm_publish_test database"
        )
    with psycopg.connect(dsn, autocommit=True) as connection:
        name = connection.execute("SELECT current_database()").fetchone()[0]
        if not name.startswith("codex_osm_publish_test_"):
            pytest.fail("OSM test requires a dedicated codex_osm_publish_test_* database")
        for schema in (
            "osm",
            "osm_middle",
            "osm_stage_test",
            "osm_middle_stage_test",
            "osm_previous_test",
            "osm_middle_previous_test",
            "external_test",
        ):
            connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        connection.execute("CREATE SCHEMA osm")
        connection.execute("CREATE SCHEMA osm_middle")
        connection.execute("CREATE SCHEMA osm_stage_test")
        connection.execute("CREATE SCHEMA osm_middle_stage_test")
        for schema in ("osm", "osm_stage_test"):
            connection.execute(f"""CREATE TABLE {schema}.features (
                osm_type text, osm_id bigint, feature_iri text, class_iri text,
                version int, osm_timestamp timestamptz, tags jsonb, node_refs jsonb,
                members jsonb, geom text, source_iri text, dataset_id text)""")
            connection.execute(
                f"CREATE VIEW {schema}.ontology_features AS SELECT * FROM {schema}.features"
            )
        connection.execute("INSERT INTO osm.features (osm_id, tags) VALUES (1, '{}')")
        connection.execute("INSERT INTO osm_stage_test.features (osm_id, tags) VALUES (2, '{}')")
    return dsn


def test_publish_preserves_previous_snapshot_and_serving_view(osm_database):
    with psycopg.connect(osm_database) as connection:
        connection.execute(
            "CREATE VIEW osm.geoserver_features AS SELECT osm_id FROM osm.ontology_features"
        )
        connection.execute("GRANT USAGE ON SCHEMA osm TO PUBLIC")
        connection.execute("GRANT SELECT ON osm.geoserver_features TO PUBLIC")
    previous = importer._publish_staging(
        osm_database, "osm_stage_test", "osm_middle_stage_test", True
    )
    assert previous == ["osm_previous_test", "osm_middle_previous_test"]
    with psycopg.connect(osm_database) as connection:
        assert connection.execute("SELECT osm_id FROM osm.geoserver_features").fetchone() == (2,)
        assert connection.execute("SELECT osm_id FROM osm_previous_test.features").fetchone() == (
            1,
        )
        assert connection.execute(
            "SELECT has_table_privilege('public', 'osm.geoserver_features', 'SELECT')"
        ).fetchone()[0]


def test_external_view_blocks_publication_without_changing_active_snapshot(osm_database):
    with psycopg.connect(osm_database) as connection:
        connection.execute("CREATE SCHEMA external_test")
        connection.execute("CREATE VIEW external_test.dependent AS SELECT * FROM osm.features")
    with pytest.raises(RuntimeError, match="External views"):
        importer._publish_staging(osm_database, "osm_stage_test", "osm_middle_stage_test", True)
    with psycopg.connect(osm_database) as connection:
        assert connection.execute("SELECT osm_id FROM osm.features").fetchone() == (1,)
        assert connection.execute("SELECT osm_id FROM osm_stage_test.features").fetchone() == (2,)


def test_failed_import_keeps_active_snapshot(osm_database, tmp_path, monkeypatch):
    pbf = tmp_path / "source.pbf"
    pbf.write_bytes(b"input")
    manifest = {
        "merged_pbf": {"path": str(pbf), "sha256": importer._sha256(pbf)},
        "dataset_id": "test",
        "region": "test",
        "snapshot_date": "261206",
        "extracts": [],
    }
    monkeypatch.setattr(importer, "_ensure_tablespaces", lambda *_args: {})

    def run(command, **_kwargs):
        if "--version" in command:
            return SimpleNamespace(stdout="test", stderr="")
        raise RuntimeError("simulated failed import")

    monkeypatch.setattr(importer.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="simulated failed import"):
        importer._import_database(
            manifest, tmp_path / "manifest.json", osm_database, tmp_path, 512, True
        )
    with psycopg.connect(osm_database) as connection:
        assert connection.execute("SELECT osm_id FROM osm.features").fetchone() == (1,)


def test_postgres_inventory_records_osm_import_count_and_reference_tables(
    osm_database, monkeypatch
):
    from foundry.catalog.collectors import PostgreSQLSourceCollector

    with psycopg.connect(osm_database) as connection:
        connection.execute(
            "CREATE TABLE osm.dataset (dataset_id text, object_counts jsonb, "
            "imported_at timestamptz, status text)"
        )
        connection.execute(
            "INSERT INTO osm.dataset VALUES ('sample', %s::jsonb, now(), 'complete')",
            ('{"nodes":822216861,"ways":108859604,"relations":772739}',),
        )
        for name in (
            "reference_concepts",
            "reference_entities",
            "reference_assertions",
            "read_entities",
            "read_assertions",
        ):
            connection.execute(f"CREATE TABLE IF NOT EXISTS public.{name} (id int)")
            connection.execute(f"TRUNCATE public.{name}")
            connection.execute(f"INSERT INTO public.{name} VALUES (1)")
    monkeypatch.setenv("FOUNDRY_DATABASE_URL", osm_database)
    result = PostgreSQLSourceCollector().collect("2026-12-06T00:00:00Z")
    osm, reference, canonical = result.assets
    assert osm.logical_record_count == 931_849_204
    assert osm.metadata["count_scope"] == "validated import metadata, not a live table scan"
    assert osm.physical_size_bytes is not None
    assert osm.metadata["storage_scope"] == "active, retained, and staging OSM schemas"
    with psycopg.connect(osm_database) as connection:
        expected_size = connection.execute(
            """SELECT sum(pg_total_relation_size(c.oid)) FROM pg_class c
                 JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE (n.nspname IN ('osm', 'osm_middle')
                    OR starts_with(n.nspname, 'osm_previous_')
                    OR starts_with(n.nspname, 'osm_middle_previous_')
                    OR starts_with(n.nspname, 'osm_stage_')
                    OR starts_with(n.nspname, 'osm_middle_stage_'))
                  AND c.relkind IN ('r', 'p', 'm')"""
        ).fetchone()[0]
    assert osm.physical_size_bytes == expected_size
    assert reference.logical_record_count == 3
    assert reference.metadata["table_counts"] == {
        "reference_concepts": 1,
        "reference_entities": 1,
        "reference_assertions": 1,
    }
    assert reference.metadata["index_bytes_included_in_total"] >= 0
    assert canonical.logical_record_count == 2
    assert canonical.metadata["table_counts"] == {"read_entities": 1, "read_assertions": 1}


def test_full_staged_import_validates_then_publishes(osm_database, tmp_path, monkeypatch):
    from psycopg import sql

    pbf = tmp_path / "input.pbf"
    pbf.write_bytes(b"input")
    manifest = {
        "merged_pbf": {"path": str(pbf), "sha256": importer._sha256(pbf)},
        "dataset_id": "small",
        "region": "test",
        "snapshot_date": "261206",
        "extracts": [],
        "merged_counts": {"nodes": 1, "ways": 0, "relations": 0},
    }
    monkeypatch.setattr(importer, "_ensure_tablespaces", lambda *_args: {})

    def run(command, **_kwargs):
        if "--version" in command:
            return SimpleNamespace(stdout="test", stderr="")
        stage = command[command.index("--schema") + 1]
        with psycopg.connect(osm_database) as connection:
            connection.execute(
                sql.SQL(
                    "CREATE TABLE {}.features (osm_type text, osm_id bigint, version int, "
                    "osm_timestamp timestamptz, tags jsonb, node_refs jsonb, members jsonb, "
                    "geom geometry(Geometry, 4326))"
                ).format(sql.Identifier(stage))
            )
            connection.execute(
                sql.SQL(
                    "INSERT INTO {}.features VALUES ('N', 7, 1, now(), '{{}}'::jsonb, "
                    "NULL, NULL, ST_SetSRID(ST_MakePoint(1,2),4326))"
                ).format(sql.Identifier(stage))
            )
        return SimpleNamespace(stdout="", stderr="")

    monkeypatch.setattr(importer.subprocess, "run", run)
    result = importer._import_database(
        manifest, tmp_path / "manifest.json", osm_database, tmp_path, 512, True
    )
    assert result["object_counts"] == {"nodes": 1, "ways": 0, "relations": 0}
    with psycopg.connect(osm_database) as connection:
        assert connection.execute("SELECT osm_id FROM osm.ontology_features").fetchone() == (7,)
        old = sql.Identifier(result["previous_schemas"][0])
        assert connection.execute(
            sql.SQL("SELECT osm_id FROM {}.features").format(old)
        ).fetchone() == (1,)


def test_external_foreign_key_blocks_swap_without_changing_active_snapshot(osm_database):
    with psycopg.connect(osm_database) as connection:
        connection.execute("CREATE UNIQUE INDEX features_id_test ON osm.features (osm_id)")
        connection.execute("CREATE SCHEMA external_test")
        connection.execute(
            "CREATE TABLE external_test.uses_feature (id bigint REFERENCES osm.features(osm_id))"
        )
    with pytest.raises(RuntimeError, match="External foreign keys"):
        importer._publish_staging(osm_database, "osm_stage_test", "osm_middle_stage_test", True)
    with psycopg.connect(osm_database) as connection:
        assert connection.execute("SELECT osm_id FROM osm.features").fetchone() == (1,)
        assert connection.execute("SELECT osm_id FROM osm_stage_test.features").fetchone() == (2,)
