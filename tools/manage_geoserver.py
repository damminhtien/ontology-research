"""Provision and run the local, read-only GeoServer/PostGIS map service."""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql

REPO_ROOT = Path(__file__).resolve().parents[1]
if REPO_ROOT.as_posix() not in sys.path:
    sys.path.insert(0, REPO_ROOT.as_posix())
COMPOSE_FILE = REPO_ROOT / "deploy" / "geoserver" / "compose.yaml"
GEOSERVER_URL = "http://127.0.0.1:8760/geoserver"
GEOSERVER_ADMIN_USER = "foundry-admin"
DATABASE_USER = "foundry_geoserver"
WORKSPACE = "foundry_osm"
STORE = "osm_postgis"
LAYER = "ontology_features"
STYLE = "ontology_osm"
VIEW_SQL = (
    "SELECT feature_iri, class_iri, osm_type, osm_id, version, osm_timestamp, "
    "tags_json, node_refs_json, members_json, source_iri, dataset_id, geom "
    "FROM osm.geoserver_features"
)
DATASET_BOUNDS = {
    "min_x": 71.6150204,
    "min_y": -12.5284652,
    "max_x": 143.9999995,
    "max_y": 54.0115689,
}

STYLE_SLD = """<?xml version="1.0" encoding="UTF-8"?>
<sld:StyledLayerDescriptor version="1.0.0"
  xmlns:sld="http://www.opengis.net/sld"
  xmlns:ogc="http://www.opengis.net/ogc"
  xmlns:xlink="http://www.w3.org/1999/xlink"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <sld:NamedLayer>
    <sld:Name>ontology_osm</sld:Name>
    <sld:UserStyle>
      <sld:Name>ontology_osm</sld:Name>
      <sld:Title>OpenStreetMap ontology features</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule>
          <sld:Name>OSM ways as lines</sld:Name>
          <ogc:Filter>
            <ogc:PropertyIsEqualTo>
              <ogc:PropertyName>osm_type</ogc:PropertyName>
              <ogc:Literal>W</ogc:Literal>
            </ogc:PropertyIsEqualTo>
          </ogc:Filter>
          <sld:MaxScaleDenominator>4000000</sld:MaxScaleDenominator>
          <sld:LineSymbolizer>
            <sld:Stroke>
              <sld:CssParameter name="stroke">#38bdf8</sld:CssParameter>
              <sld:CssParameter name="stroke-width">1.1</sld:CssParameter>
              <sld:CssParameter name="stroke-opacity">0.72</sld:CssParameter>
            </sld:Stroke>
          </sld:LineSymbolizer>
        </sld:Rule>
        <sld:Rule>
          <sld:Name>OSM ways as polygons</sld:Name>
          <ogc:Filter>
            <ogc:PropertyIsEqualTo>
              <ogc:PropertyName>osm_type</ogc:PropertyName>
              <ogc:Literal>W</ogc:Literal>
            </ogc:PropertyIsEqualTo>
          </ogc:Filter>
          <sld:MaxScaleDenominator>4000000</sld:MaxScaleDenominator>
          <sld:PolygonSymbolizer>
            <sld:Fill>
              <sld:CssParameter name="fill">#0ea5e9</sld:CssParameter>
              <sld:CssParameter name="fill-opacity">0.10</sld:CssParameter>
            </sld:Fill>
            <sld:Stroke>
              <sld:CssParameter name="stroke">#38bdf8</sld:CssParameter>
              <sld:CssParameter name="stroke-width">0.7</sld:CssParameter>
              <sld:CssParameter name="stroke-opacity">0.60</sld:CssParameter>
            </sld:Stroke>
          </sld:PolygonSymbolizer>
        </sld:Rule>
        <sld:Rule>
          <sld:Name>OSM relations as lines</sld:Name>
          <ogc:Filter>
            <ogc:PropertyIsEqualTo>
              <ogc:PropertyName>osm_type</ogc:PropertyName>
              <ogc:Literal>R</ogc:Literal>
            </ogc:PropertyIsEqualTo>
          </ogc:Filter>
          <sld:MaxScaleDenominator>4000000</sld:MaxScaleDenominator>
          <sld:LineSymbolizer>
            <sld:Stroke>
              <sld:CssParameter name="stroke">#c084fc</sld:CssParameter>
              <sld:CssParameter name="stroke-width">1.2</sld:CssParameter>
              <sld:CssParameter name="stroke-opacity">0.78</sld:CssParameter>
              <sld:CssParameter name="stroke-dasharray">3 2</sld:CssParameter>
            </sld:Stroke>
          </sld:LineSymbolizer>
        </sld:Rule>
        <sld:Rule>
          <sld:Name>OSM relations as polygons</sld:Name>
          <ogc:Filter>
            <ogc:PropertyIsEqualTo>
              <ogc:PropertyName>osm_type</ogc:PropertyName>
              <ogc:Literal>R</ogc:Literal>
            </ogc:PropertyIsEqualTo>
          </ogc:Filter>
          <sld:MaxScaleDenominator>4000000</sld:MaxScaleDenominator>
          <sld:PolygonSymbolizer>
            <sld:Fill>
              <sld:CssParameter name="fill">#a855f7</sld:CssParameter>
              <sld:CssParameter name="fill-opacity">0.10</sld:CssParameter>
            </sld:Fill>
            <sld:Stroke>
              <sld:CssParameter name="stroke">#c084fc</sld:CssParameter>
              <sld:CssParameter name="stroke-width">0.9</sld:CssParameter>
              <sld:CssParameter name="stroke-opacity">0.72</sld:CssParameter>
            </sld:Stroke>
          </sld:PolygonSymbolizer>
        </sld:Rule>
        <sld:Rule>
          <sld:Name>OSM nodes</sld:Name>
          <ogc:Filter>
            <ogc:PropertyIsEqualTo>
              <ogc:PropertyName>osm_type</ogc:PropertyName>
              <ogc:Literal>N</ogc:Literal>
            </ogc:PropertyIsEqualTo>
          </ogc:Filter>
          <sld:MaxScaleDenominator>750000</sld:MaxScaleDenominator>
          <sld:PointSymbolizer>
            <sld:Graphic>
              <sld:Mark>
                <sld:WellKnownName>circle</sld:WellKnownName>
                <sld:Fill>
                  <sld:CssParameter name="fill">#fbbf24</sld:CssParameter>
                  <sld:CssParameter name="fill-opacity">0.85</sld:CssParameter>
                </sld:Fill>
                <sld:Stroke>
                  <sld:CssParameter name="stroke">#fff7ed</sld:CssParameter>
                  <sld:CssParameter name="stroke-width">0.5</sld:CssParameter>
                </sld:Stroke>
              </sld:Mark>
              <sld:Size>4</sld:Size>
            </sld:Graphic>
          </sld:PointSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
"""


@dataclass(frozen=True)
class RuntimePaths:
    """Persistent GeoServer configuration and secret locations."""

    data_dir: Path
    secrets_dir: Path
    admin_user_file: Path
    admin_password_file: Path
    database_password_file: Path


def _database_url() -> str:
    """Resolve the operational PostgreSQL connection string."""
    return os.environ.get("FOUNDRY_DATABASE_URL", "postgresql:///ontology_research")


def runtime_paths(data_root: Path | None = None) -> RuntimePaths:
    """Return GeoServer paths under the configured external data root."""
    if data_root is None:
        from foundry.paths import data_root as configured_data_root

        data_root = configured_data_root()
    root = data_root.expanduser().resolve() / "geoserver"
    secrets_dir = root / "secrets"
    return RuntimePaths(
        data_dir=root / "data",
        secrets_dir=secrets_dir,
        admin_user_file=secrets_dir / "admin-user",
        admin_password_file=secrets_dir / "admin-password",
        database_password_file=secrets_dir / "postgres-password",
    )


def _ensure_secret(path: Path, value: str | None = None) -> str:
    """Create a private external secret file once, preserving its existing value."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    if not path.exists():
        contents = value or secrets.token_urlsafe(36)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(contents + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    path.chmod(0o600)
    secret = path.read_text(encoding="utf-8").strip()
    if not secret:
        raise RuntimeError(f"GeoServer secret file is empty: {path}")
    return secret


def _xml_bytes(element: ET.Element) -> bytes:
    """Serialize a GeoServer REST XML resource."""
    return ET.tostring(element, encoding="utf-8", xml_declaration=True)


def build_store_xml(database: str, database_password: str) -> bytes:
    """Build a least-privilege PostGIS data store configuration."""
    store = ET.Element("dataStore")
    ET.SubElement(store, "name").text = STORE
    ET.SubElement(store, "type").text = "PostGIS"
    ET.SubElement(store, "enabled").text = "true"
    parameters = ET.SubElement(store, "connectionParameters")
    values = {
        "dbtype": "postgis",
        "host": "host.docker.internal",
        "port": "5432",
        "database": database,
        "schema": "osm",
        "user": DATABASE_USER,
        "passwd": database_password,
        "Expose primary keys": "true",
        "Loose bbox": "false",
        "Estimated extends": "true",
        "fetch size": "1000",
        "Connection timeout": "10",
        "max connections": "8",
    }
    for key, value in values.items():
        ET.SubElement(parameters, "entry", {"key": key}).text = value
    return _xml_bytes(store)


def build_feature_type_xml() -> bytes:
    """Build a view-backed feature type with a known extent and stable feature ID."""
    feature_type = ET.Element("featureType")
    ET.SubElement(feature_type, "name").text = LAYER
    ET.SubElement(feature_type, "nativeName").text = LAYER
    ET.SubElement(feature_type, "title").text = "OpenStreetMap ontology features"
    ET.SubElement(
        feature_type, "abstract"
    ).text = "Read-only ontology projection over the complete imported OSM snapshot."
    ET.SubElement(feature_type, "srs").text = "EPSG:4326"
    ET.SubElement(feature_type, "enabled").text = "true"
    ET.SubElement(feature_type, "advertised").text = "true"

    for name in ("nativeBoundingBox", "latLonBoundingBox"):
        bounds = ET.SubElement(feature_type, name)
        for field, key in (
            ("minx", "min_x"),
            ("miny", "min_y"),
            ("maxx", "max_x"),
            ("maxy", "max_y"),
        ):
            ET.SubElement(bounds, field).text = str(DATASET_BOUNDS[key])
        ET.SubElement(bounds, "crs").text = "EPSG:4326"

    metadata = ET.SubElement(feature_type, "metadata")
    entry = ET.SubElement(metadata, "entry", {"key": "JDBC_VIRTUAL_TABLE"})
    virtual_table = ET.SubElement(entry, "virtualTable")
    ET.SubElement(virtual_table, "name").text = LAYER
    ET.SubElement(virtual_table, "sql").text = VIEW_SQL
    ET.SubElement(virtual_table, "escapeSql").text = "true"
    ET.SubElement(virtual_table, "keyColumn").text = "feature_iri"
    geometry = ET.SubElement(virtual_table, "geometry")
    ET.SubElement(geometry, "name").text = "geom"
    ET.SubElement(geometry, "type").text = "Geometry"
    ET.SubElement(geometry, "srid").text = "4326"
    return _xml_bytes(feature_type)


def _rest_request(
    path: str,
    *,
    username: str,
    password: str,
    method: str = "GET",
    body: bytes | None = None,
    content_type: str = "application/xml",
) -> tuple[int, bytes]:
    """Call the loopback GeoServer REST API without logging credentials or bodies."""
    credentials = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    request = urllib.request.Request(
        f"{GEOSERVER_URL}/rest/{path.lstrip('/')}",
        data=body,
        method=method,
        headers={"Authorization": f"Basic {credentials}", "Content-Type": content_type},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, response.read(1_000_000)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(1_000_000)
    except (TimeoutError, urllib.error.URLError, OSError) as exc:
        raise RuntimeError("GeoServer REST API is unavailable") from exc


def _ensure_workspace(username: str, password: str) -> None:
    """Create the workspace if needed."""
    status, _body = _rest_request(
        f"workspaces/{WORKSPACE}.json", username=username, password=password
    )
    if status == 200:
        return
    if status != 404:
        raise RuntimeError(f"Unable to inspect GeoServer workspace (HTTP {status})")
    workspace = ET.Element("workspace")
    ET.SubElement(workspace, "name").text = WORKSPACE
    status, _body = _rest_request(
        "workspaces",
        username=username,
        password=password,
        method="POST",
        body=_xml_bytes(workspace),
    )
    if status not in {200, 201, 409}:
        raise RuntimeError(f"Unable to create GeoServer workspace (HTTP {status})")


def _ensure_store(database: str, database_password: str, username: str, password: str) -> None:
    """Create or update the PostGIS connection."""
    store_xml = build_store_xml(database, database_password)
    path = f"workspaces/{WORKSPACE}/datastores/{STORE}.xml"
    status, _body = _rest_request(path, username=username, password=password)
    if status == 404:
        status, _body = _rest_request(
            f"workspaces/{WORKSPACE}/datastores",
            username=username,
            password=password,
            method="POST",
            body=store_xml,
        )
    else:
        status, _body = _rest_request(
            path,
            username=username,
            password=password,
            method="PUT",
            body=store_xml,
        )
    if status not in {200, 201}:
        raise RuntimeError(f"Unable to configure GeoServer PostGIS store (HTTP {status})")


def _ensure_style(username: str, password: str) -> None:
    """Install or replace the OSM geometry-type style."""
    path = f"workspaces/{WORKSPACE}/styles/{STYLE}"
    status, _body = _rest_request(path + ".sld", username=username, password=password)
    method = "PUT" if status == 200 else "POST"
    resource = path if method == "PUT" else f"workspaces/{WORKSPACE}/styles?name={STYLE}"
    status, _body = _rest_request(
        resource,
        username=username,
        password=password,
        method=method,
        body=STYLE_SLD.encode("utf-8"),
        content_type="application/vnd.ogc.sld+xml",
    )
    if status not in {200, 201}:
        raise RuntimeError(f"Unable to configure GeoServer style (HTTP {status})")


def _ensure_feature_type(username: str, password: str) -> None:
    """Publish the ontology view without asking GeoServer to scan its full extent."""
    path = f"workspaces/{WORKSPACE}/datastores/{STORE}/featuretypes/{LAYER}.xml"
    status, _body = _rest_request(path, username=username, password=password)
    if status == 404:
        method = "POST"
        path = f"workspaces/{WORKSPACE}/datastores/{STORE}/featuretypes"
    else:
        method = "PUT"
        path = f"workspaces/{WORKSPACE}/datastores/{STORE}/featuretypes/{LAYER}.xml?recalculate="
    status, _body = _rest_request(
        path,
        username=username,
        password=password,
        method=method,
        body=build_feature_type_xml(),
    )
    if status not in {200, 201}:
        raise RuntimeError(f"Unable to publish GeoServer feature type (HTTP {status})")


def _set_default_style(username: str, password: str) -> None:
    """Set the workspace style as the layer's default rendering."""
    layer = ET.Element("layer")
    ET.SubElement(layer, "enabled").text = "true"
    ET.SubElement(layer, "advertised").text = "true"
    default_style = ET.SubElement(layer, "defaultStyle")
    ET.SubElement(default_style, "name").text = STYLE
    workspace = ET.SubElement(default_style, "workspace")
    ET.SubElement(workspace, "name").text = WORKSPACE
    status, _body = _rest_request(
        f"layers/{WORKSPACE}:{LAYER}.xml",
        username=username,
        password=password,
        method="PUT",
        body=_xml_bytes(layer),
    )
    if status != 200:
        raise RuntimeError(f"Unable to set GeoServer layer style (HTTP {status})")


def _ensure_postgis_projection(database_url: str, database_password: str) -> str:
    """Create the text-safe, read-only GeoServer view and restricted database role."""
    with psycopg.connect(database_url, autocommit=True) as connection:
        database = connection.info.dbname
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM pg_extension WHERE extname = 'postgis'")
            if cursor.fetchone() is None:
                raise RuntimeError("PostGIS is not installed in the configured database")
            cursor.execute(
                "SELECT 1 FROM information_schema.views "
                "WHERE table_schema = 'osm' AND table_name = 'ontology_features'"
            )
            if cursor.fetchone() is None:
                raise RuntimeError("The complete osm.ontology_features view is not available")
            cursor.execute(
                """CREATE OR REPLACE VIEW osm.geoserver_features AS
                   SELECT osm_type, osm_id, feature_iri, class_iri, version, osm_timestamp,
                          tags::text AS tags_json,
                          node_refs::text AS node_refs_json,
                          members::text AS members_json,
                          geom, source_iri, dataset_id
                     FROM osm.ontology_features"""
            )
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (DATABASE_USER,))
            role_exists = cursor.fetchone() is not None
            if role_exists:
                cursor.execute(
                    sql.SQL(
                        "ALTER ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                        "NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 8 PASSWORD {}"
                    ).format(sql.Identifier(DATABASE_USER), sql.Literal(database_password))
                )
            else:
                cursor.execute(
                    sql.SQL(
                        "CREATE ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                        "NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 8 PASSWORD {}"
                    ).format(sql.Identifier(DATABASE_USER), sql.Literal(database_password))
                )
            cursor.execute(
                sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(
                    sql.Identifier(DATABASE_USER)
                )
            )
            cursor.execute(
                sql.SQL("ALTER ROLE {} SET statement_timeout = '30s'").format(
                    sql.Identifier(DATABASE_USER)
                )
            )
            cursor.execute(
                sql.SQL("ALTER ROLE {} SET lock_timeout = '5s'").format(
                    sql.Identifier(DATABASE_USER)
                )
            )
            for revoke in (
                sql.SQL("REVOKE ALL ON SCHEMA osm FROM {}").format(sql.Identifier(DATABASE_USER)),
                sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA osm FROM {}").format(
                    sql.Identifier(DATABASE_USER)
                ),
                sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA osm FROM {}").format(
                    sql.Identifier(DATABASE_USER)
                ),
            ):
                cursor.execute(revoke)
            for grant in (
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(database), sql.Identifier(DATABASE_USER)
                ),
                sql.SQL("GRANT USAGE ON SCHEMA osm TO {}").format(sql.Identifier(DATABASE_USER)),
                sql.SQL("GRANT SELECT ON osm.geoserver_features TO {}").format(
                    sql.Identifier(DATABASE_USER)
                ),
                sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(DATABASE_USER)),
                sql.SQL("GRANT SELECT ON public.spatial_ref_sys TO {}").format(
                    sql.Identifier(DATABASE_USER)
                ),
                sql.SQL("GRANT SELECT ON public.geometry_columns TO {}").format(
                    sql.Identifier(DATABASE_USER)
                ),
            ):
                cursor.execute(grant)
            cursor.execute(
                """SELECT 1 FROM geometry_columns
                    WHERE f_table_schema = 'osm'
                      AND f_table_name = 'geoserver_features'
                      AND f_geometry_column = 'geom'"""
            )
            if cursor.fetchone() is None:
                raise RuntimeError("PostGIS did not register the GeoServer view geometry")
    return database


def _compose_environment(paths: RuntimePaths) -> dict[str, str]:
    """Build Compose variables while keeping secret values out of the environment."""
    environment = os.environ.copy()
    environment.update(
        {
            "FOUNDRY_GEOSERVER_DATA_DIR": str(paths.data_dir),
            "FOUNDRY_GEOSERVER_ADMIN_USER_FILE": str(paths.admin_user_file),
            "FOUNDRY_GEOSERVER_ADMIN_PASSWORD_FILE": str(paths.admin_password_file),
            "FOUNDRY_GEOSERVER_UID": str(os.getuid()),
            "FOUNDRY_GEOSERVER_GID": str(os.getgid()),
        }
    )
    return environment


def _compose(
    paths: RuntimePaths, *arguments: str, check: bool = True
) -> subprocess.CompletedProcess:
    """Run the isolated GeoServer Compose project."""
    command = [
        "docker",
        "compose",
        "--project-name",
        "ontology-geoserver",
        "--file",
        str(COMPOSE_FILE),
        *arguments,
    ]
    try:
        return subprocess.run(
            command,
            cwd=REPO_ROOT,
            env=_compose_environment(paths),
            check=check,
            text=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("Docker Compose is required to run GeoServer") from exc


def _wait_for_server(timeout_seconds: int = 240) -> None:
    """Wait until the WMS endpoint responds."""
    url = f"{GEOSERVER_URL}/wms?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.1.1"
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=4) as response:
                if response.status == 200:
                    return
        except (TimeoutError, urllib.error.URLError, OSError):
            time.sleep(2)
    raise RuntimeError("GeoServer did not become ready; inspect docker compose logs")


def _configure_geoserver(
    database: str, database_password: str, username: str, password: str
) -> None:
    """Idempotently publish the full OSM ontology view to GeoServer."""
    _ensure_workspace(username, password)
    _ensure_store(database, database_password, username, password)
    _ensure_style(username, password)
    _ensure_feature_type(username, password)
    _set_default_style(username, password)

    capabilities_url = f"{GEOSERVER_URL}/wms?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.1.1"
    with urllib.request.urlopen(capabilities_url, timeout=20) as response:
        capabilities = response.read(5_000_000)
    qualified_layer = f"{WORKSPACE}:{LAYER}".encode("ascii")
    if qualified_layer not in capabilities:
        raise RuntimeError("GeoServer started but did not advertise the OSM ontology layer")


def start() -> None:
    """Provision database access and start the loopback GeoServer service."""
    paths = runtime_paths()
    paths.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.secrets_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.data_dir.chmod(0o700)
    admin_user = _ensure_secret(paths.admin_user_file, GEOSERVER_ADMIN_USER)
    admin_password = _ensure_secret(paths.admin_password_file)
    database_password = _ensure_secret(paths.database_password_file)
    database = _ensure_postgis_projection(_database_url(), database_password)

    _compose(paths, "up", "-d")
    _wait_for_server()
    _configure_geoserver(database, database_password, admin_user, admin_password)
    print("GeoServer is ready at http://127.0.0.1:8760/geoserver/web/")
    print("The frontend uses the authenticated same-origin endpoint /api/geoserver/wms.")
    print(f"GeoServer data and credentials are stored outside Git under {paths.data_dir.parent}.")


def stop() -> None:
    """Stop only the GeoServer container, retaining its data and credentials."""
    paths = runtime_paths()
    _compose(paths, "down")


def status() -> None:
    """Show the Compose status and whether the OSM ontology layer answers WMS."""
    paths = runtime_paths()
    _compose(paths, "ps", check=False)
    url = f"{GEOSERVER_URL}/wms?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.1.1"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            body = response.read(5_000_000)
        available = f"{WORKSPACE}:{LAYER}".encode("ascii") in body
    except (TimeoutError, urllib.error.URLError, OSError):
        available = False
    print(json.dumps({"available": available, "layer": f"{WORKSPACE}:{LAYER}"}, indent=2))


def main() -> int:
    """Run GeoServer lifecycle commands."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("up", "down", "status"))
    args = parser.parse_args()
    try:
        {"up": start, "down": stop, "status": status}[args.command]()
    except (psycopg.Error, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"GeoServer operation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
