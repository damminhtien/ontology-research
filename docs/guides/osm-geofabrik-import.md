# OpenStreetMap Geofabrik import

The OSM import keeps the raw Geofabrik PBF extracts outside Git, loads every
node, way, relation, tag, way-node reference, relation member, and available
geometry into PostgreSQL/PostGIS, and writes a full RDF 1.1 N-Quads projection
using the `openstreetmap` ontology module.

OSM map features stay source records. The import does not bind features to
canonical entities based on names, tags, or proximity. A later identity link
must carry explicit evidence.

## Scope

The configured region uses three dated extracts: China, Taiwan, and Geofabrik's
South-East Asia extract. The latter includes Brunei, Cambodia, East Timor,
Indonesia, Laos, Malaysia, Myanmar, the Philippines, Singapore, Thailand, and
Vietnam. The importer verifies that all extracts use the same snapshot date
and replication header before merging them. Identical overlapping objects are
emitted once.

Geofabrik public extracts omit OSM contributor usernames, user IDs, and
changeset IDs. The import keeps the available object ID, version, tags,
geometry, way-node references, and relation members.

## Dependencies

This local import uses PostgreSQL 18, PostGIS, `osm2pgsql` flex output, and
`osmium-tool`. Install PostGIS into the database once if needed:

```sql
CREATE EXTENSION IF NOT EXISTS postgis;
```

## Full import

The default data root is `~/Data/ontology-research`; set
`FOUNDRY_DATA_ROOT` to move it. Source PBFs, the merged PBF, the report, and the
RDF snapshot remain under `data/osm/geofabrik/` outside the repository.

```bash
make osm-import
```

The importer resolves one dated source version, downloads and checks all three
PBFs against Geofabrik MD5 sidecars, records SHA-256 digests, merges identical
overlap objects, and creates the `osm` and `osm_middle` PostgreSQL schemas.
`osm.features` stores every OSM primitive, JSONB tags, ordered way node IDs,
relation members, object version and timestamp, and available geometry. Source
PBFs, merged PBF, flat-node index, and PostgreSQL data/index tablespaces are
under `FOUNDRY_DATA_ROOT` (default `~/Data/ontology-research`).
`osm.ontology_features` maps each record to a stable
`https://www.openstreetmap.org/{node|way|relation}/{id}` IRI, ontology class,
and source snapshot.

The importer builds a spatial GiST index, a unique primitive type/ID index,
JSON tag and name-search indexes. `osm2pgsql` progress is written to
`osm2pgsql.log` in the external snapshot directory so long imports do not
stream large progress output through the terminal.

With `--replace-existing`, the importer builds uniquely named staging schemas
and a separate flat-nodes file while the current snapshot remains available.
It checks the merged PBF SHA-256 before and after import, validates primitive
counts and rejects invalid geometries, builds indexes, then renames both schemas
in one PostgreSQL transaction. Previous schemas remain under
`osm_previous_*` and `osm_middle_previous_*`; their storage is not reclaimed
automatically. Provision enough disk for both snapshots. Failed staging schemas
also remain available for inspection and require explicit cleanup.

The importer recreates supported GeoServer views and copies existing privileges.
PostgreSQL views bind to objects by OID, so an external view depending on the
old OSM schema, an external foreign key, or an unsupported custom OSM view blocks
publication. Rework and verify those dependencies before retrying. A session advisory lock prevents two
imports from publishing concurrently. The event log and canonical read model
are independent of this source projection.

## RDF projection

Use the manifest path printed by `make osm-import`:

```bash
make osm-rdf-export OSM_MANIFEST="$HOME/Data/ontology-research/data/osm/geofabrik/YYMMDD/manifest.json"
```

The exporter streams the complete PostGIS view to a gzip-compressed N-Quads
file. Tag maps, way node-reference order, and relation member order are kept as
`rdf:JSON` literals. Available geometries are serialized as GeoSPARQL WKT with
CRS84 coordinates. The export also includes the local core and OSM TBox in
separate named graphs. Load the complete dataset into an on-disk Oxigraph store
with:

```bash
make osm-oxigraph-load OSM_MANIFEST="$HOME/Data/ontology-research/data/osm/geofabrik/YYMMDD/manifest.json"
```

Oxigraph builds in a temporary sibling directory, checks the loaded quad count,
and publishes the store only after the load succeeds. The report includes
object and geometry counts, database/store sizes, software versions,
import/export/load durations, input checksums, and output hashes. Before loading
a large snapshot, estimate the final store size from a representative sample
covering nodes, ways, relations, tags, references, and geometries. The compressed
N-Quads file size does not predict the indexed store size. Keep enough free space
for the existing data, RDF file, and staged Oxigraph directory; the report records
the capacity estimate and whether a full store was loaded.

## Queries

```sql
SELECT feature_iri, tags, ST_AsText(geom)
FROM osm.ontology_features
WHERE tags @> '{"amenity":"port"}'::jsonb
  AND ST_Intersects(geom, ST_MakeEnvelope(102, 5, 122, 25, 4326));
```

The schema is an independent source-data projection. It does not append every
OSM primitive as a canonical event-log event.

## Canonical geo-entity deduplication

The import keeps OSM primitives immutable. Exact overlap is removed during
`osmium merge` and enforced again by the `(osm_type, osm_id)` unique index.
Semantic deduplication is a separate, bounded projection over named features;
it never deletes or rewrites `osm.features`.

Run a dry-run for the active snapshot first:

```bash
make osm-dedup \
  OSM_MANIFEST="$HOME/Data/ontology-research/data/osm/YYMMDD/manifest.json"
```

Apply the accepted links only after inspecting the report:

```bash
make osm-dedup \
  OSM_MANIFEST="$HOME/Data/ontology-research/data/osm/YYMMDD/manifest.json" \
  OSM_DEDUP_ARGS="--apply"
```

The projection writes `osm.geo_entities`, `osm.geo_entity_links`, and
`osm.geo_entity_candidates`. It considers named node/way/relation features,
uses exact authoritative Wikidata identifiers or the deterministic weighted
score at threshold `0.95`, and records review/block decisions with their
evidence. Canonical IDs are stable `urn:world:location:osm:*` resources typed
as `core:Location`. OSM RDF export emits `osm:represents` links plus score,
method, and evidence properties.
