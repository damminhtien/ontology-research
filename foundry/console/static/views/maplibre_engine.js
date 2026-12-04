/** MapLibre setup and local GeoServer map tiles. */
import * as maplibregl from "maplibre-gl";
import workerUrl from "../../frontend/src/maplibreWorker.ts";
import { get, post } from "../api.js";
import { LOCAL_OSM_MIN_ZOOM } from "./map_data.js";

const OSM_LAYER = "foundry_osm:ontology_features";
const OSM_OVERVIEW_LAYER = "foundry_osm:ontology_overview";
const OSM_STYLE = "ontology_osm";
const OSM_OVERVIEW_STYLE = "ontology_overview";
const OSM_SOURCE_ID = "ontology-osm-source";
const OSM_LAYER_ID = "ontology-osm-layer";

maplibregl.setWorkerUrl(workerUrl);

export function createTacticalMap(container, options = {}) {
  container.classList.add("maplibre-map-container");
  const map = new maplibregl.Map({
    container,
    style: {
      version: 8,
      name: "Ontology Geospatial Map",
      sources: {},
      layers: [{
        id: "ontology-map-background",
        type: "background",
        paint: { "background-color": "#080d14" },
      }],
    },
    center: options.center ?? [111, 14],
    zoom: options.zoom ?? 6,
    minZoom: options.minZoom ?? LOCAL_OSM_MIN_ZOOM,
    maxZoom: options.maxZoom ?? 18,
    attributionControl: true,
    cooperativeGestures: true,
  });
  map.addControl(new maplibregl.NavigationControl({ showCompass: true }), "top-right");
  map.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
  return map;
}

export async function addLocalOsmOverlay(map, { token = "", visible = true, onStatus = () => {} } = {}) {
  try {
    await post("/api/crawler/session", {}, token);
    const status = await get("/api/geoserver/status", token);
    if (!status.available) {
      onStatus("OSM layers not published");
      return { available: false, setVisible() {} };
    }

    if (!map.isStyleLoaded()) {
      await new Promise((resolve) => map.once("load", resolve));
    }

    if (!map.getSource(OSM_SOURCE_ID)) {
      const query = new URLSearchParams({
        service: "WMS",
        request: "GetMap",
        version: "1.1.1",
        layers: OSM_OVERVIEW_LAYER + "," + OSM_LAYER,
        styles: OSM_OVERVIEW_STYLE + "," + OSM_STYLE,
        format: "image/png",
        transparent: "true",
        srs: "EPSG:3857",
        width: "256",
        height: "256",
      });
      map.addSource(OSM_SOURCE_ID, {
        type: "raster",
        tiles: ["/api/geoserver/wms?" + query + "&bbox={bbox-epsg-3857}"],
        tileSize: 256,
        minzoom: LOCAL_OSM_MIN_ZOOM,
        maxzoom: 19,
      });
      map.addLayer({
        id: OSM_LAYER_ID,
        type: "raster",
        source: OSM_SOURCE_ID,
        minzoom: LOCAL_OSM_MIN_ZOOM,
        maxzoom: 19,
        paint: { "raster-opacity": 0.86 },
      });
    }

    map.setLayoutProperty(OSM_LAYER_ID, "visibility", visible ? "visible" : "none");
    onStatus("Local OSM · overview z" + status.overview_zoom + " · full detail z" + status.detail_zoom + "+");
    return {
      available: true,
      setVisible(enabled) {
        if (map.getLayer(OSM_LAYER_ID)) {
          map.setLayoutProperty(OSM_LAYER_ID, "visibility", enabled ? "visible" : "none");
        }
      },
    };
  } catch (error) {
    onStatus(error instanceof Error && error.message.includes("Failed to fetch")
      ? "Local GeoServer offline"
      : "Local GeoServer unavailable");
    return { available: false, setVisible() {} };
  }
}
