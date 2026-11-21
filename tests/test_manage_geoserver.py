"""Offline GeoServer configuration contract tests."""

from __future__ import annotations

import stat
import xml.etree.ElementTree as ET

from tools import manage_geoserver


def test_runtime_paths_are_outside_repository_data_root(tmp_path) -> None:
    paths = manage_geoserver.runtime_paths(tmp_path)
    assert paths.data_dir == tmp_path / "geoserver" / "data"
    assert paths.secrets_dir == tmp_path / "geoserver" / "secrets"


def test_secret_is_private_and_stable(tmp_path) -> None:
    path = tmp_path / "secrets" / "password"
    first = manage_geoserver._ensure_secret(path)
    second = manage_geoserver._ensure_secret(path, "ignored-new-value")
    assert first == second
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_postgis_store_uses_host_and_readonly_role() -> None:
    root = ET.fromstring(manage_geoserver.build_store_xml("ontology_research", "db-secret"))
    entries = {entry.attrib["key"]: entry.text for entry in root.findall(".//entry")}
    assert entries["host"] == "host.docker.internal"
    assert entries["schema"] == "osm"
    assert entries["user"] == "foundry_geoserver"
    assert entries["passwd"] == "db-secret"
    assert entries["Loose bbox"] == "false"
    assert entries["fetch size"] == "1000"
    assert entries["max connections"] == "8"


def test_feature_type_uses_stable_key_explicit_extent_and_fixed_view() -> None:
    root = ET.fromstring(manage_geoserver.build_feature_type_xml())
    assert root.findtext("name") == "ontology_features"
    assert root.findtext("nativeBoundingBox/minx") == str(manage_geoserver.DATASET_BOUNDS["min_x"])
    assert root.findtext("metadata/entry/virtualTable/keyColumn") == "feature_iri"
    assert root.findtext("metadata/entry/virtualTable/geometry/srid") == "4326"
    query = root.findtext("metadata/entry/virtualTable/sql")
    assert query == manage_geoserver.VIEW_SQL
    assert "FROM osm.geoserver_features" in query
    assert ";" not in query
