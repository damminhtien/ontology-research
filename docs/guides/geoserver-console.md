# GeoServer map layer for OSM ontology data

The console map renders the imported OSM spatial projection through GeoServer
and PostGIS. The full-detail layer reads `osm.ontology_features`; the overview
layer selects important tagged features through PostgreSQL's existing JSONB
GIN and geometry GiST indexes. Neither layer copies the 900M+ OSM primitives
into another database. Leaflet requests bounded WMS tiles and uses WMS
feature-info to show an object's ontology class, stable OSM IRI, source
snapshot, version, and tags.

This map layer covers spatial OSM features. Assertions and other non-spatial
ontology records remain available through their existing query and intelligence
views; they do not have map coordinates to render.

## Start the local service

Requirements are the existing local PostgreSQL database with PostGIS and a
running Docker Desktop engine.

```bash
make geoserver-up
make geoserver-status
make geoserver-down
```

The pinned GeoServer 3.0.2 container listens on `127.0.0.1:8760`. The console
uses the authenticated same-origin proxy at `/api/geoserver/wms`; run or restart
the console with `make console` to load the API route. GeoServer data, its
administrator credentials, and the dedicated PostGIS password are stored under
`$FOUNDRY_DATA_ROOT/geoserver/` (default `~/Data/ontology-research/geoserver/`)
and stay outside Git.

The setup creates `osm.geoserver_features` and `osm.geoserver_overview` views
over the ontology projection, plus a restricted `foundry_geoserver` role. That
role can select from those views and PostGIS metadata only. It has no
table-write permissions; PostgreSQL applies a 30-second statement timeout and
an 8-connection limit.

## Map behavior

Open the console map and enable **OSM ontology**. At zoom levels 6–11,
GeoServer draws actual OSM coastlines, administrative borders, major roads,
named rivers, railways, settlements, airports, and ports. At zoom 12 and closer, the
full OSM feature layer is drawn. These scale ranges avoid querying and
rendering every building and local feature in regional tiles while keeping all
features in PostGIS. At zoom levels 4–8, nearby source-backed positions are
grouped into numbered clusters; clicking a cluster zooms into its records.
From zoom 9, individual position markers are shown. Click an OSM feature to
inspect it. The map uses only the locally hosted OSM WMS layer; it does not
load external basemap tiles or transfer the full dataset to the browser.

The local API proxy allows only the two published OSM layers and their matching
styles, PNG map output, Web Mercator requests with bounded image and BBOX
sizes, and up to five feature-info results. It rejects arbitrary CQL, SQL,
SLD, and other WMS parameters.

## Troubleshooting

- `make geoserver-status` reports whether both published layers appear in WMS
  capabilities.
- Review container output with `docker compose --project-name ontology-geoserver --file deploy/geoserver/compose.yaml logs --tail=100`.
- Confirm `FOUNDRY_DATABASE_URL` points to the database containing
  `osm.ontology_features` and the PostGIS extension.
- The regional overview is available from zoom 6, and full OSM detail starts
  at zoom 12. If an older service only advertises `ontology_features`, run
  `make geoserver-up` to create the indexed overview view and publish both
  layers.
