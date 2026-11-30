/** MapLibre setup and light SVG overlays for tactical annotations. */
import * as maplibregl from "maplibre-gl";
import workerUrl from "../../frontend/src/maplibreWorker.ts";
import { get, post } from "../api.js";

const OSM_LAYER = "foundry_osm:ontology_features";
const OSM_OVERVIEW_LAYER = "foundry_osm:ontology_overview";
const OSM_STYLE = "ontology_osm";
const OSM_OVERVIEW_STYLE = "ontology_overview";
const OSM_SOURCE_ID = "ontology-osm-source";
const OSM_LAYER_ID = "ontology-osm-layer";
const HEATMAP_SOURCE_ID = "geospatial-heatmap-source";
const HEATMAP_LAYER_ID = "geospatial-heatmap-layer";
const SVG_NS = "http://www.w3.org/2000/svg";
let clusterSequence = 0;

maplibregl.setWorkerUrl(workerUrl);

export function createTacticalMap(container, options = {}) {
  container.classList.add("maplibre-map-container");
  const map = new maplibregl.Map({
    container,
    style: {
      version: 8,
      name: "Semantic Foundry Tactical Dark",
      sources: {},
      layers: [{
        id: "tactical-background",
        type: "background",
        paint: { "background-color": "#080d14" },
      }],
    },
    center: options.center ?? [111, 14],
    zoom: options.zoom ?? 6,
    minZoom: options.minZoom ?? 3,
    maxZoom: options.maxZoom ?? 18,
    attributionControl: true,
    cooperativeGestures: true,
  });
  map.addControl(new maplibregl.NavigationControl({ showCompass: true }), "top-right");
  map.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
  return map;
}

export function setTacticalTheme(map, theme) {
  if (map.getLayer("tactical-background")) {
    map.setPaintProperty("tactical-background", "background-color", theme);
  }
}

export function updateHeatmap(map, points, visible) {
  const data = {
    type: "FeatureCollection",
    features: points.map(([lat, lon, intensity]) => ({
      type: "Feature",
      properties: { intensity },
      geometry: { type: "Point", coordinates: [lon, lat] },
    })),
  };
  const source = map.getSource(HEATMAP_SOURCE_ID);
  if (source) source.setData(data);
  else {
    map.addSource(HEATMAP_SOURCE_ID, {
      type: "geojson",
      data,
    });
    map.addLayer({
      id: HEATMAP_LAYER_ID,
      type: "heatmap",
      source: HEATMAP_SOURCE_ID,
      maxzoom: 12,
      paint: {
        "heatmap-weight": ["get", "intensity"],
        "heatmap-intensity": ["interpolate", ["linear"], ["zoom"], 3, 0.8, 12, 1.8],
        "heatmap-radius": ["interpolate", ["linear"], ["zoom"], 3, 18, 12, 34],
        "heatmap-opacity": 0.78,
        "heatmap-color": [
          "interpolate",
          ["linear"],
          ["heatmap-density"],
          0.05, "rgba(14,165,233,0)",
          0.25, "#0ea5e9",
          0.5, "#34d399",
          0.75, "#fbbf24",
          1, "#f43f5e",
        ],
      },
    });
  }
  map.setLayoutProperty(HEATMAP_LAYER_ID, "visibility", visible ? "visible" : "none");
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
        layers: `${OSM_OVERVIEW_LAYER},${OSM_LAYER}`,
        styles: `${OSM_OVERVIEW_STYLE},${OSM_STYLE}`,
        format: "image/png",
        transparent: "true",
        srs: "EPSG:3857",
        width: "256",
        height: "256",
      });
      map.addSource(OSM_SOURCE_ID, {
        type: "raster",
        tiles: [`/api/geoserver/wms?${query}&bbox={bbox-epsg-3857}`],
        tileSize: 256,
        minzoom: 6,
        maxzoom: 19,
      });
      map.addLayer({
        id: OSM_LAYER_ID,
        type: "raster",
        source: OSM_SOURCE_ID,
        minzoom: 6,
        maxzoom: 19,
        paint: { "raster-opacity": 0.86 },
      });
    }

    map.setLayoutProperty(OSM_LAYER_ID, "visibility", visible ? "visible" : "none");
    onStatus(`local OSM · overview z${status.overview_zoom} · full detail z${status.detail_zoom}+`);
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
      ? "local GeoServer offline"
      : "local GeoServer unavailable");
    return { available: false, setVisible() {} };
  }
}

class OverlayItem {
  constructor(type, coordinates, options = {}) {
    this.type = type;
    this.coordinates = coordinates;
    this.options = options;
    this.tooltip = "";
    this.clickHandler = null;
    this.parent = null;
  }

  bindTooltip(content) {
    this.tooltip = String(content ?? "");
    this.parent?.draw();
    return this;
  }

  on(event, handler) {
    if (event === "click") this.clickHandler = handler;
    this.parent?.draw();
    return this;
  }

  addTo(group) {
    group.addLayer(this);
    return this;
  }
}

class OverlayLayerGroup {
  constructor() {
    this.items = [];
    this.map = null;
    this.svg = null;
    this.render = () => this.draw();
  }

  addTo(map) {
    this.map = map;
    const container = map.getContainer();
    container.classList.add("maplibre-map-container");
    this.svg = document.createElementNS(SVG_NS, "svg");
    this.svg.classList.add("maplibre-overlay-layer");
    this.svg.setAttribute("aria-hidden", "true");
    container.appendChild(this.svg);
    map.on("move", this.render);
    map.on("resize", this.render);
    this.draw();
    return this;
  }

  addLayer(item) {
    if (item.parent) item.parent.removeLayer(item);
    item.parent = this;
    this.items.push(item);
    this.draw();
    return this;
  }

  removeLayer(item) {
    this.items = this.items.filter((current) => current !== item);
    item.parent = null;
    this.draw();
    return this;
  }

  clearLayers() {
    this.items.forEach((item) => { item.parent = null; });
    this.items = [];
    this.draw();
    return this;
  }

  dispose() {
    if (this.map && this.render) {
      this.map.off("move", this.render);
      this.map.off("resize", this.render);
    }
    this.svg?.remove();
    this.map = null;
    this.svg = null;
    this.items.forEach((item) => { item.parent = null; });
    this.items = [];
  }

  remove() {
    this.dispose();
    return this;
  }

  draw() {
    if (!this.svg || !this.map) return;
    const { width, height } = this.map.getContainer().getBoundingClientRect();
    this.svg.setAttribute("viewBox", `0 0 ${Math.max(width, 1)} ${Math.max(height, 1)}`);
    this.svg.replaceChildren();
    this.items.forEach((item) => this.drawItem(item));
  }

  drawItem(item) {
    if (item.type === "marker" || item.type === "circleMarker") {
      this.drawPoint(item);
      return;
    }
    const points = item.coordinates.map((coordinate) => this.project(coordinate));
    if (points.some((point) => !point)) return;
    const path = document.createElementNS(SVG_NS, "path");
    const close = item.type === "polygon" || item.type === "circle" || item.type === "rectangle";
    const pathData = points.map((point, index) => `${index === 0 ? "M" : "L"}${point.x},${point.y}`).join(" ");
    path.setAttribute("d", close ? `${pathData} Z` : pathData);
    this.applyStyle(path, item.options, close);
    this.addTooltip(path, item.tooltip);
    this.addClick(path, item);
    this.svg.appendChild(path);
  }

  drawPoint(item) {
    const point = this.project(item.coordinates);
    if (!point) return;
    if (item.type === "circleMarker") {
      const circle = document.createElementNS(SVG_NS, "circle");
      circle.setAttribute("cx", String(point.x));
      circle.setAttribute("cy", String(point.y));
      circle.setAttribute("r", String(item.options.radius ?? 5));
      this.applyStyle(circle, item.options, true);
      this.addTooltip(circle, item.tooltip);
      this.addClick(circle, item);
      this.svg.appendChild(circle);
      return;
    }

    const icon = item.options.icon;
    const size = icon?.iconSize ?? [26, 26];
    const anchor = icon?.iconAnchor ?? [size[0] / 2, size[1] / 2];
    const foreign = document.createElementNS(SVG_NS, "foreignObject");
    foreign.setAttribute("x", String(point.x - anchor[0]));
    foreign.setAttribute("y", String(point.y - anchor[1]));
    foreign.setAttribute("width", String(size[0]));
    foreign.setAttribute("height", String(size[1]));
    const element = document.createElement("div");
    element.setAttribute("xmlns", "http://www.w3.org/1999/xhtml");
    element.className = icon?.className ?? "";
    element.innerHTML = icon?.html ?? "";
    element.style.width = `${size[0]}px`;
    element.style.height = `${size[1]}px`;
    foreign.appendChild(element);
    this.addTooltip(foreign, item.tooltip);
    this.addClick(foreign, item);
    this.svg.appendChild(foreign);
  }

  project(coordinate) {
    const [lat, lon] = Array.isArray(coordinate) ? coordinate : [coordinate.lat, coordinate.lng];
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
    return this.map.project([lon, lat]);
  }

  applyStyle(element, options, fill) {
    element.setAttribute("fill", fill ? (options.fillColor ?? options.color ?? "none") : "none");
    element.setAttribute("fill-opacity", String(options.fillOpacity ?? 1));
    element.setAttribute("stroke", options.color ?? "#38bdf8");
    element.setAttribute("stroke-width", String(options.weight ?? 1));
    element.setAttribute("stroke-opacity", String(options.opacity ?? 1));
    element.setAttribute("vector-effect", "non-scaling-stroke");
    if (options.dashArray) element.setAttribute("stroke-dasharray", options.dashArray.replaceAll(",", " "));
    element.style.pointerEvents = options.interactive === false ? "none" : "auto";
  }

  addTooltip(element, content) {
    if (!content) return;
    const title = document.createElementNS(SVG_NS, "title");
    title.textContent = content.replace(/<[^>]*>/g, "");
    element.appendChild(title);
  }

  addClick(element, item) {
    if (item.options.interactive === false) {
      element.style.pointerEvents = "none";
      return;
    }
    element.style.pointerEvents = "auto";
    element.addEventListener("click", (event) => {
      if (!item.clickHandler) return;
      event.stopPropagation();
      const [lat, lng] = item.coordinates;
      item.clickHandler({ originalEvent: event, latlng: { lat, lng } });
    });
  }
}

class MarkerClusterGroup extends OverlayLayerGroup {
  constructor() {
    super();
    const id = ++clusterSequence;
    this.sourceId = `tactical-markers-${id}`;
    this.clusterLayerId = `tactical-markers-cluster-${id}`;
    this.clusterCountLayerId = `tactical-markers-count-${id}`;
    this.pointLayerId = `tactical-markers-point-${id}`;
    this.pointLabelLayerId = `tactical-markers-label-${id}`;
    this.clusterClick = (event) => {
      const feature = event.features?.[0];
      if (!feature) return;
      const source = this.map?.getSource(this.sourceId);
      source?.getClusterExpansionZoom(feature.properties.cluster_id, (error, zoom) => {
        if (!error && Number.isFinite(zoom)) {
          this.map.easeTo({ center: feature.geometry.coordinates, zoom });
        }
      });
    };
    this.pointClick = (event) => {
      const feature = event.features?.[0];
      const item = this.items[feature?.properties.index];
      if (item?.clickHandler) {
        item.clickHandler({
          originalEvent: event.originalEvent,
          latlng: { lat: event.lngLat.lat, lng: event.lngLat.lng },
        });
      }
    };
  }

  addTo(map) {
    this.map = map;
    if (map.isStyleLoaded()) this.draw();
    else map.once("load", this.render);
    return this;
  }

  draw() {
    if (!this.map?.isStyleLoaded()) return;
    const data = {
      type: "FeatureCollection",
      features: this.items.map((item, index) => {
        const [lat, lon] = item.coordinates;
        const html = item.options.icon?.html ?? "";
        return {
          type: "Feature",
          id: index,
          properties: {
            index,
            label: item.tooltip.replace(/<[^>]*>/g, ""),
            color: html.match(/#[\da-f]{3,8}\b/i)?.[0] ?? "#38bdf8",
          },
          geometry: { type: "Point", coordinates: [lon, lat] },
        };
      }),
    };
    const source = this.map.getSource(this.sourceId);
    if (source) {
      source.setData(data);
      return;
    }

    this.map.addSource(this.sourceId, {
      type: "geojson",
      data,
      cluster: true,
      clusterRadius: 42,
      clusterMaxZoom: 13,
    });
    this.map.addLayer({
      id: this.clusterLayerId,
      type: "circle",
      source: this.sourceId,
      filter: ["has", "point_count"],
      paint: {
        "circle-color": "#0ea5e9",
        "circle-opacity": 0.9,
        "circle-radius": ["step", ["get", "point_count"], 15, 10, 19, 50, 24],
        "circle-stroke-color": "#e0f2fe",
        "circle-stroke-width": 1.5,
      },
    });
    this.map.addLayer({
      id: this.clusterCountLayerId,
      type: "symbol",
      source: this.sourceId,
      filter: ["has", "point_count"],
      layout: { "text-field": ["get", "point_count_abbreviated"], "text-size": 11 },
      paint: { "text-color": "#ffffff" },
    });
    this.map.addLayer({
      id: this.pointLayerId,
      type: "circle",
      source: this.sourceId,
      filter: ["!", ["has", "point_count"]],
      paint: {
        "circle-color": ["get", "color"],
        "circle-radius": 8,
        "circle-opacity": 0.94,
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 1.5,
      },
    });
    this.map.addLayer({
      id: this.pointLabelLayerId,
      type: "symbol",
      source: this.sourceId,
      filter: ["!", ["has", "point_count"]],
      minzoom: 8,
      layout: {
        "text-field": ["get", "label"],
        "text-size": 10,
        "text-offset": [0, 1.7],
        "text-anchor": "top",
        "text-allow-overlap": false,
      },
      paint: {
        "text-color": "#e2e8f0",
        "text-halo-color": "#080d14",
        "text-halo-width": 1,
      },
    });
    this.map.on("click", this.clusterLayerId, this.clusterClick);
    this.map.on("click", this.pointLayerId, this.pointClick);
    this.map.on("mouseenter", this.clusterLayerId, this.setPointerCursor);
    this.map.on("mouseleave", this.clusterLayerId, this.clearPointerCursor);
    this.map.on("mouseenter", this.pointLayerId, this.setPointerCursor);
    this.map.on("mouseleave", this.pointLayerId, this.clearPointerCursor);
  }

  setPointerCursor = () => {
    if (this.map) this.map.getCanvas().style.cursor = "pointer";
  };

  clearPointerCursor = () => {
    if (this.map) this.map.getCanvas().style.cursor = "";
  };

  dispose() {
    const map = this.map;
    if (map) {
      map.off("load", this.render);
      if (map.getLayer(this.clusterLayerId)) {
        map.off("click", this.clusterLayerId, this.clusterClick);
        map.off("click", this.pointLayerId, this.pointClick);
        map.off("mouseenter", this.clusterLayerId, this.setPointerCursor);
        map.off("mouseleave", this.clusterLayerId, this.clearPointerCursor);
        map.off("mouseenter", this.pointLayerId, this.setPointerCursor);
        map.off("mouseleave", this.pointLayerId, this.clearPointerCursor);
        map.removeLayer(this.pointLabelLayerId);
        map.removeLayer(this.pointLayerId);
        map.removeLayer(this.clusterCountLayerId);
        map.removeLayer(this.clusterLayerId);
      }
      if (map.getSource(this.sourceId)) map.removeSource(this.sourceId);
    }
    this.map = null;
    this.items.forEach((item) => { item.parent = null; });
    this.items = [];
  }
}

function latLngsToItem(type, coordinates, options) {
  return new OverlayItem(type, coordinates, options);
}

function circleCoordinates([lat, lon], radiusMeters) {
  const latitudeOffset = radiusMeters / 111_320;
  const longitudeOffset = radiusMeters / Math.max(1, 111_320 * Math.cos((lat * Math.PI) / 180));
  return Array.from({ length: 49 }, (_, index) => {
    const angle = (index / 48) * Math.PI * 2;
    return [lat + Math.sin(angle) * latitudeOffset, lon + Math.cos(angle) * longitudeOffset];
  });
}

export const MGL = {
  layerGroup: () => new OverlayLayerGroup(),
  markerClusterGroup: () => new MarkerClusterGroup(),
  divIcon: (options) => options,
  marker: (coordinate, options = {}) => new OverlayItem("marker", coordinate, options),
  circleMarker: (coordinate, options = {}) => new OverlayItem("circleMarker", coordinate, options),
  polyline: (coordinates, options = {}) => latLngsToItem("polyline", coordinates, options),
  polygon: (coordinates, options = {}) => latLngsToItem("polygon", coordinates, options),
  rectangle: ([[south, west], [north, east]], options = {}) => latLngsToItem(
    "rectangle",
    [[south, west], [south, east], [north, east], [north, west]],
    options,
  ),
  circle: (coordinate, options = {}) => latLngsToItem(
    "circle",
    circleCoordinates(coordinate, options.radius ?? 0),
    options,
  ),
};
