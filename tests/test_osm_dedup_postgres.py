"""PostgreSQL integration tests for the OSM canonical-location projection."""

from __future__ import annotations

import gzip
import json
import os
from pathlib import Path

import psycopg
import pytest

from tools import dedup_osm_entities, export_osm_rdf


@pytest.fixture()
def dedup_database():
    """Provision a dedicated PostGIS database fixture when explicitly configured."""
    dsn = os.environ.get("FOUNDRY_TEST_OSM_DATABASE_URL")
    if not dsn:
        pytest.skip("set FOUNDRY_TEST_OSM_DATABASE_URL for OSM projection integration tests")
    with psycopg.connect(dsn, autocommit=True) as connection:
        name = connection.execute("SELECT current_database()").fetchone()[0]
        if not name.startswith("codex_osm_dedup_test_"):
            pytest.fail("OSM dedup tests require a dedicated codex_osm_dedup_test_* database")
        connection.execute("DROP SCHEMA IF EXISTS osm CASCADE")
        connection.execute("CREATE SCHEMA osm")
        connection.execute("CREATE EXTENSION IF NOT EXISTS postgis")
        connection.execute(
            "CREATE TABLE osm.dataset (dataset_id text PRIMARY KEY, status text NOT NULL)"
        )
        connection.execute(
            "INSERT INTO osm.dataset VALUES ('sample', 'complete'), ('other', 'complete')"
        )
        connection.execute(
            """
            CREATE TABLE osm.features (
                dataset_id text NOT NULL,
                feature_iri text NOT NULL,
                osm_type text NOT NULL,
                osm_id bigint NOT NULL,
                version integer NOT NULL,
                osm_timestamp timestamptz NOT NULL,
                tags jsonb NOT NULL,
                node_refs jsonb,
                members jsonb,
                geom geometry(Geometry, 4326)
            )
            """
        )
        rows = [
            (
                "sample",
                "N",
                1,
                "https://www.openstreetmap.org/node/1",
                {"name": "Example Port", "amenity": "harbour", "wikidata": "Q123"},
                "POINT(105.85 21.02)",
            ),
            (
                "sample",
                "W",
                2,
                "https://www.openstreetmap.org/way/2",
                {"name": "Example Port", "amenity": "harbour", "wikidata": "Q123"},
                "POINT(105.8501 21.0201)",
            ),
            (
                "sample",
                "N",
                3,
                "https://www.openstreetmap.org/node/3",
                {"name": "Example Port", "amenity": "harbour", "wikidata": "Q456"},
                "POINT(105.8502 21.0202)",
            ),
            (
                "other",
                "N",
                10,
                "https://www.openstreetmap.org/node/10",
                {"name": "Example Port", "amenity": "harbour", "wikidata": "Q123"},
                "POINT(105.85 21.02)",
            ),
        ]
        with connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO osm.features
                    (dataset_id, feature_iri, osm_type, osm_id, version, osm_timestamp,
                     tags, geom)
                VALUES (%s, %s, %s, %s, 1, '2026-12-08T00:00:00Z', %s,
                        ST_GeomFromText(%s, 4326))
                """,
                [
                    (dataset_id, feature_iri, osm_type, osm_id, json.dumps(tags), wkt)
                    for dataset_id, osm_type, osm_id, feature_iri, tags, wkt in rows
                ],
            )
        connection.execute(
            """
            CREATE VIEW osm.ontology_features AS
            SELECT f.osm_type, f.osm_id, f.feature_iri,
                   CASE f.osm_type
                     WHEN 'N' THEN 'https://damminhtien.github.io/ontology-research/ontology/domain/openstreetmap#Node'
                     WHEN 'W' THEN 'https://damminhtien.github.io/ontology-research/ontology/domain/openstreetmap#Way'
                     WHEN 'R' THEN 'https://damminhtien.github.io/ontology-research/ontology/domain/openstreetmap#Relation'
                   END AS class_iri,
                   f.version, f.osm_timestamp, f.tags, f.node_refs, f.members,
                   f.geom, 'urn:osm:source:' || f.dataset_id AS source_iri, f.dataset_id
              FROM osm.features f
            """
        )
    return dsn


def test_dedup_projection_is_idempotent_and_preserves_source_rows(dedup_database) -> None:
    with psycopg.connect(dedup_database) as connection:
        first = dedup_osm_entities.run_dedup(connection, "sample", apply=True)
        second = dedup_osm_entities.run_dedup(connection, "sample", apply=True)
        assert first["feature_count"] == 3
        assert first["canonical_entity_count"] == 1
        assert first["linked_feature_count"] == 2
        assert second["canonical_entity_count"] == first["canonical_entity_count"]
        assert second["linked_feature_count"] == first["linked_feature_count"]
        assert connection.execute("SELECT count(*) FROM osm.features").fetchone()[0] == 4
        assert connection.execute("SELECT count(*) FROM osm.geo_entity_links").fetchone()[0] == 2
        assert (
            connection.execute("SELECT count(*) FROM osm.geo_entity_candidates").fetchone()[0] == 2
        )


def test_rdf_export_includes_applied_geo_entity_links(dedup_database, tmp_path: Path) -> None:
    manifest = {
        "dataset_id": "sample",
        "created_at": "2026-12-08T00:00:00+00:00",
        "extracts": [],
        "merged_pbf": {"sha256": "abc123"},
    }
    output = tmp_path / "sample.nq.gz"
    with psycopg.connect(dedup_database) as connection:
        dedup_osm_entities.run_dedup(connection, "sample", apply=True)
        result = export_osm_rdf._serialize(connection, manifest, output)

    with gzip.open(output, "rt", encoding="utf-8") as handle:
        rendered = handle.read()
    assert result[3:] == (1, 2)
    assert "openstreetmap#represents" in rendered
    assert "urn:world:location:osm:" in rendered
    assert "representsScore" in rendered
