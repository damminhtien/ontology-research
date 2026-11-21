# GeoServer map layer for OSM ontology data

The console map can render the complete imported OSM spatial projection through
GeoServer and PostGIS. GeoServer reads a view over `osm.ontology_features`; it
does not copy the 900M+ OSM primitives into another database. Leaflet requests
bounded WMS raster tiles and uses WMS feature-info to show a selected object's
ontology class, stable OSM IRI, source snapshot, version, and tags.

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

The setup creates `osm.geoserver_features`, a database view over the ontology
projection, plus a restricted `foundry_geoserver` role. That role can select
from this view and PostGIS metadata only. It has no table-write permissions;
PostgreSQL applies a 30-second statement timeout and an 8-connection limit.

## Map behavior

Open the console map and enable **Full OSM ontology**. GeoServer draws the
features at zoom level 9 and closer. Click the map to inspect a feature. The
layer uses the existing Leaflet map with GeoServer WMS, so no Mapbox token or
client-side transfer of the full dataset is needed. Mapbox GL or deck.gl can be
evaluated later if vector-tile interaction becomes necessary.

The local API proxy allows only the `foundry_osm:ontology_features` layer, the
`ontology_osm` style, PNG map output, Web Mercator requests with bounded image
and BBOX sizes, and up to five feature-info results. It rejects arbitrary CQL,
SQL, SLD, and other WMS parameters.

## Troubleshooting

- `make geoserver-status` reports whether the published layer appears in WMS
  capabilities.
- Review container output with `docker compose --project-name ontology-geoserver --file deploy/geoserver/compose.yaml logs --tail=100`.
- Confirm `FOUNDRY_DATABASE_URL` points to the database containing
  `osm.ontology_features` and the PostGIS extension.
- Large features are rendered per tile. The console limits the layer to zoom 9+
  to keep each spatial query bounded while covering ports, facilities, roads,
  and other detailed map features.
