"""Stream the complete OSM PostgreSQL projection to compressed RDF N-Quads."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from import_osm_geofabrik import _atomic_json, _write_report
from rdflib import BNode, Graph
from rdflib.compare import to_canonical_graph

REPO_ROOT = Path(__file__).resolve().parents[1]
ONTOLOGY_FILES = {
    "core": REPO_ROOT / "ontology/core/core.ttl",
    "openstreetmap": REPO_ROOT / "ontology/domain/openstreetmap.ttl",
}
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
XSD = "http://www.w3.org/2001/XMLSchema#"
OSM = "https://damminhtien.github.io/ontology-research/ontology/domain/openstreetmap#"
CORE = "https://damminhtien.github.io/ontology-research/ontology/core#"
GEOSPARQL = "http://www.opengis.net/ont/geosparql#"
PROV = "http://www.w3.org/ns/prov#"
DCTERMS = "http://purl.org/dc/terms/"
CRS84 = "http://www.opengis.net/def/crs/OGC/1.3/CRS84"
OSM_TYPE_CLASSES = {"N": "Node", "W": "Way", "R": "Relation"}


def _has_geo_projection(connection: psycopg.Connection[Any]) -> bool:
    """Return whether the derived OSM geo-entity tables are installed."""
    row = connection.execute(
        "SELECT to_regclass('osm.geo_entities'), to_regclass('osm.geo_entity_links')"
    ).fetchone()
    return bool(row and row[0] and row[1])


def _iri(value: str) -> str:
    return f"<{value}>"


def _literal(value: str, datatype: str | None = None) -> str:
    lexical = json.dumps(value, ensure_ascii=False)
    return lexical if datatype is None else f"{lexical}^^<{datatype}>"


def _quad(subject: str, predicate: str, obj: str, graph: str) -> bytes:
    return f"{subject} {predicate} {obj} {graph} .\n".encode()


def _json_literal(value: Any) -> str:
    lexical = json.dumps(
        value if value is not None else {},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _literal(lexical, f"{RDF}JSON")


def _write_dataset_header(write_quad: Any, manifest: dict[str, Any]) -> int:
    dataset_id = manifest["dataset_id"]
    source_iri = f"urn:osm:source:{dataset_id}"
    snapshot_iri = f"urn:osm:snapshot:{manifest['merged_pbf']['sha256']}"
    count = 0
    for subject, predicate, obj in (
        (source_iri, f"{RDF}type", _iri(f"{OSM}GeofabrikSource")),
        (source_iri, f"{DCTERMS}identifier", _literal(dataset_id)),
        (source_iri, f"{DCTERMS}source", _iri("https://download.geofabrik.de/")),
        (source_iri, f"{PROV}wasDerivedFrom", _iri(snapshot_iri)),
        (snapshot_iri, f"{RDF}type", _iri(f"{PROV}Entity")),
        (snapshot_iri, f"{DCTERMS}identifier", _literal(manifest["merged_pbf"]["sha256"])),
        (snapshot_iri, f"{DCTERMS}created", _literal(manifest["created_at"], f"{XSD}dateTime")),
    ):
        write_quad(subject, predicate, obj)
        count += 1
    for extract in manifest["extracts"]:
        write_quad(source_iri, f"{DCTERMS}source", _iri(extract["url"]))
        count += 1
    return count


def _write_ontology_graphs(compressed: Any) -> int:
    """Add deterministic local TBox graphs needed to interpret the OSM ABox."""
    quad_count = 0
    for module, path in ONTOLOGY_FILES.items():
        graph = Graph()
        graph.parse(path, format="turtle")
        canonical = to_canonical_graph(graph)
        graph_iri = _iri(f"urn:graph:ontology:{module}")
        triples = sorted(canonical, key=lambda triple: tuple(term.n3() for term in triple))
        for subject, predicate, obj in triples:
            terms = []
            for term in (subject, predicate, obj):
                if isinstance(term, BNode):
                    terms.append(f"_:ontology_{module}_{term}")
                else:
                    terms.append(term.n3())
            compressed.write(f"{terms[0]} {terms[1]} {terms[2]} {graph_iri} .\n".encode())
            quad_count += 1
    return quad_count


def _write_geo_entities(
    connection: psycopg.Connection[Any], compressed: Any, graph: str, dataset_id: str
) -> tuple[int, int]:
    """Write canonical Location resources for one applied OSM dedup projection."""
    entity_count = 0
    quad_count = 0
    with connection.cursor(name="osm_rdf_geo_entities") as cursor:
        cursor.itersize = 1_000
        cursor.execute(
            """SELECT canonical_id, display_name, identity_scheme, identity_value
                 FROM osm.geo_entities
                WHERE dataset_id = %s
                ORDER BY canonical_id""",
            (dataset_id,),
        )
        while rows := cursor.fetchmany(1_000):
            for canonical_id, name, scheme, value in rows:
                entity = _iri(canonical_id)
                entity_count += 1
                for class_name in ("Entity", "Location"):
                    compressed.write(
                        _quad(entity, _iri(f"{RDF}type"), _iri(f"{CORE}{class_name}"), graph)
                    )
                    quad_count += 1
                compressed.write(
                    _quad(entity, _iri(f"{CORE}name"), _literal(name, f"{XSD}string"), graph)
                )
                quad_count += 1
                if scheme and value:
                    compressed.write(
                        _quad(
                            entity,
                            _iri(f"{DCTERMS}identifier"),
                            _literal(f"{scheme}:{value}"),
                            graph,
                        )
                    )
                    quad_count += 1
    return entity_count, quad_count


def _serialize(
    connection: psycopg.Connection[Any],
    manifest: dict[str, Any],
    output_path: Path,
) -> tuple[int, int, int, int, int]:
    dataset_id = manifest["dataset_id"]
    graph = _iri(f"urn:graph:osm:{dataset_id}")
    source = f"urn:osm:source:{dataset_id}"
    quad_count = 0
    feature_count = 0
    ontology_quad_count = 0
    geo_entity_count = 0
    geo_link_count = 0
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_suffix(output_path.suffix + ".part")
    try:
        with (
            temporary.open("wb") as raw_file,
            gzip.GzipFile(
                fileobj=raw_file, mode="wb", filename="", mtime=0, compresslevel=6
            ) as compressed,
        ):

            def write_quad(subject: str, predicate: str, obj: str) -> None:
                compressed.write(_quad(_iri(subject), _iri(predicate), obj, graph))

            quad_count += _write_dataset_header(write_quad, manifest)
            ontology_quad_count = _write_ontology_graphs(compressed)
            quad_count += ontology_quad_count
            has_geo_projection = _has_geo_projection(connection)
            if has_geo_projection:
                geo_entity_count, geo_entity_quad_count = _write_geo_entities(
                    connection, compressed, graph, dataset_id
                )
                quad_count += geo_entity_quad_count
            with connection.transaction(), connection.cursor(name="osm_rdf_export") as cursor:
                cursor.itersize = 1_000
                feature_query = """SELECT f.feature_iri, f.osm_type, f.osm_id, f.version,
                                         f.osm_timestamp, f.tags, f.node_refs, f.members,
                                         ST_AsText(f.geom), l.canonical_id, l.score,
                                         l.method, l.evidence_json
                                    FROM osm.ontology_features f
                                    LEFT JOIN osm.geo_entity_links l
                                      ON l.dataset_id = f.dataset_id
                                     AND l.osm_type = f.osm_type
                                     AND l.osm_id = abs(f.osm_id)
                                   WHERE f.dataset_id = %s
                                   ORDER BY f.osm_type, f.osm_id"""
                if not has_geo_projection:
                    feature_query = """SELECT feature_iri, osm_type, osm_id, version,
                                             osm_timestamp, tags, node_refs, members,
                                             ST_AsText(geom), NULL, NULL, NULL, NULL
                                        FROM osm.ontology_features
                                       ORDER BY osm_type, osm_id"""
                    cursor.execute(feature_query)
                else:
                    cursor.execute(feature_query, (dataset_id,))
                while rows := cursor.fetchmany(1_000):
                    for (
                        feature_iri,
                        osm_type,
                        osm_id,
                        version,
                        osm_timestamp,
                        tags,
                        node_refs,
                        members,
                        wkt,
                        canonical_id,
                        link_score,
                        link_method,
                        link_evidence,
                    ) in rows:
                        feature = _iri(feature_iri)
                        object_class = _iri(f"{OSM}{OSM_TYPE_CLASSES[osm_type]}")
                        compressed.write(
                            _quad(feature, _iri(f"{RDF}type"), _iri(f"{OSM}Feature"), graph)
                        )
                        compressed.write(_quad(feature, _iri(f"{RDF}type"), object_class, graph))
                        compressed.write(
                            _quad(
                                feature,
                                _iri(f"{OSM}osmId"),
                                _literal(str(abs(osm_id)), f"{XSD}positiveInteger"),
                                graph,
                            )
                        )
                        compressed.write(
                            _quad(
                                feature,
                                _iri(f"{OSM}osmVersion"),
                                _literal(str(version), f"{XSD}positiveInteger"),
                                graph,
                            )
                        )
                        compressed.write(
                            _quad(
                                feature,
                                _iri(f"{OSM}osmTimestamp"),
                                _literal(
                                    osm_timestamp.astimezone(UTC)
                                    .isoformat()
                                    .replace("+00:00", "Z"),
                                    f"{XSD}dateTime",
                                ),
                                graph,
                            )
                        )
                        compressed.write(
                            _quad(feature, _iri(f"{OSM}tagsJson"), _json_literal(tags), graph)
                        )
                        compressed.write(
                            _quad(feature, _iri(f"{OSM}derivedFrom"), _iri(source), graph)
                        )
                        quad_count += 7
                        if canonical_id:
                            compressed.write(
                                _quad(feature, _iri(f"{OSM}represents"), _iri(canonical_id), graph)
                            )
                            compressed.write(
                                _quad(
                                    feature,
                                    _iri(f"{OSM}representsScore"),
                                    _literal(str(link_score), f"{XSD}decimal"),
                                    graph,
                                )
                            )
                            compressed.write(
                                _quad(
                                    feature,
                                    _iri(f"{OSM}representsMethod"),
                                    _literal(link_method, f"{XSD}string"),
                                    graph,
                                )
                            )
                            compressed.write(
                                _quad(
                                    feature,
                                    _iri(f"{OSM}representsEvidenceJson"),
                                    _json_literal(link_evidence or {}),
                                    graph,
                                )
                            )
                            quad_count += 4
                            geo_link_count += 1
                        if osm_type == "W":
                            compressed.write(
                                _quad(
                                    feature,
                                    _iri(f"{OSM}nodeRefsJson"),
                                    _json_literal(node_refs or []),
                                    graph,
                                )
                            )
                            quad_count += 1
                        elif osm_type == "R":
                            compressed.write(
                                _quad(
                                    feature,
                                    _iri(f"{OSM}membersJson"),
                                    _json_literal(members or []),
                                    graph,
                                )
                            )
                            quad_count += 1
                        if wkt:
                            geometry_iri = _iri(f"urn:osm:geometry:{osm_type}:{abs(osm_id)}")
                            compressed.write(
                                _quad(feature, _iri(f"{OSM}geometry"), geometry_iri, graph)
                            )
                            compressed.write(
                                _quad(
                                    geometry_iri,
                                    _iri(f"{RDF}type"),
                                    _iri(f"{GEOSPARQL}Geometry"),
                                    graph,
                                )
                            )
                            compressed.write(
                                _quad(
                                    geometry_iri,
                                    _iri(f"{GEOSPARQL}asWKT"),
                                    _literal(f"<{CRS84}> {wkt}", f"{GEOSPARQL}wktLiteral"),
                                    graph,
                                )
                            )
                            quad_count += 3
                        feature_count += 1
        temporary.replace(output_path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return feature_count, quad_count, ontology_quad_count, geo_entity_count, geo_link_count


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--database-url", default=None)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    manifest_path = args.manifest.expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("database_import", {}).get("status") != "complete":
        raise SystemExit("The manifest does not describe a completed PostgreSQL import.")
    output = args.output or manifest_path.parent / "rdf" / f"{manifest['dataset_id']}.nq.gz"
    database_url = args.database_url or os.environ.get(
        "FOUNDRY_DATABASE_URL", "postgresql:///ontology_research"
    )
    started = time.perf_counter()
    with psycopg.connect(database_url) as connection:
        (
            feature_count,
            quad_count,
            ontology_quad_count,
            geo_entity_count,
            geo_link_count,
        ) = _serialize(connection, manifest, output)
    elapsed = round(time.perf_counter() - started, 3)
    manifest["rdf_export"] = {
        "path": str(output),
        "bytes": output.stat().st_size,
        "sha256": _sha256(output),
        "feature_count": feature_count,
        "quad_count": quad_count,
        "ontology_quad_count": ontology_quad_count,
        "ontology_modules": sorted(ONTOLOGY_FILES),
        "geo_entity_count": geo_entity_count,
        "geo_link_count": geo_link_count,
        "elapsed_seconds": elapsed,
        "format": "RDF 1.1 N-Quads gzip",
        "created_at": datetime.now(UTC).isoformat(),
        "status": "complete",
    }
    _atomic_json(manifest_path, manifest)
    report = _write_report(manifest, manifest_path)
    print(
        f"Exported {feature_count:,} features and {quad_count:,} quads to {output} "
        f"({output.stat().st_size:,} bytes, {elapsed:.1f}s).\nReport: {report}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
