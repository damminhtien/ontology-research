import * as maplibregl from "maplibre-gl";
import { esc, formatCoords, get } from "../api.js";
import { addLocalOsmOverlay, createTacticalMap } from "./maplibre_engine.js";
import {
  featureKey,
  fitMapToBounds,
  filterGeospatialFeatures,
  LOCAL_OSM_MIN_ZOOM,
  prepareGeospatialFeatures,
} from "./map_data.js";

const PAGE_SIZE = 2000;
const LIST_PAGE_SIZE = 100;
const OBSERVATION_SOURCE = "ontology-observations";
const CLUSTER_LAYER = "ontology-observation-clusters";
const CLUSTER_COUNT_LAYER = "ontology-observation-cluster-count";
const POINT_LAYER = "ontology-observation-points";

let mapGeneration = 0;
let activeView = null;
let mapInstance = null;
let localOsmOverlay = null;
let selectedFeatureKey = null;
let currentFeatures = [];
let totalFeatures = null;
let nextOffset = 0;
let hasMoreFeatures = false;
let visibleListLimit = LIST_PAGE_SIZE;
let isLoading = false;
let lastLoadError = "";

export async function renderMap(view) {
  const generation = cleanupMap();
  activeView = view;
  view.classList.add("map-page-active");
  view.closest("#view")?.classList.add("map-page-active");
  view.innerHTML = renderMapShell();
  view._cleanup = cleanupMap;

  mapInstance = createTacticalMap(view.querySelector("#tactical-map"), {
    center: [0, 0],
    zoom: 1.5,
    minZoom: LOCAL_OSM_MIN_ZOOM,
    maxZoom: 18,
  });
  const mapReady = waitForMapLoad(mapInstance);

  localOsmOverlay = await addLocalOsmOverlay(mapInstance, {
    onStatus: (status) => {
      if (isCurrentView(generation)) {
        updateOsmStatus(view, status);
      }
    },
  });
  if (!isCurrentView(generation)) return;

  updateOsmAvailability(view, localOsmOverlay);
  await mapReady;
  setupObservationLayers(generation);
  if (!isCurrentView(generation)) return;

  setupEventListeners(view, generation);
  await loadGeospatialData(view, { fitToData: true }, generation);
}

function renderMapShell() {
  return [
    '<div class="map-view-container">',
    '  <header class="observation-map-header">',
    '    <div class="observation-map-heading">',
    '      <h1>Geospatial map</h1>',
    '      <p>Source-backed observations · <a style="color:var(--info)" href="#/case-studies?tab=map">Phát lại hồ sơ ↗</a></p>',
    '    </div>',
    '    <div class="observation-map-controls">',
    '      <span id="map-data-status" class="map-data-status" role="status">Loading observations from API…</span>',
    '      <span id="map-osm-status" class="map-osm-status" role="status">Checking local map service…</span>',
    '      <label class="map-osm-toggle"><input id="map-osm-toggle" type="checkbox" checked> Local OSM</label>',
    '      <input id="map-search" type="search" placeholder="Search observations" aria-label="Search observations">',
    '      <select id="map-type-filter" aria-label="Filter by entity type"><option value="">All entity types</option></select>',
    '      <button id="map-refresh" class="btn-subtle" type="button">Refresh</button>',
    '      <button id="map-export-geojson" class="btn-subtle" type="button">Export loaded GeoJSON</button>',
    '    </div>',
    '  </header>',
    '  <div class="map-workspace">',
    '    <aside class="map-observation-panel" aria-label="Geospatial observations">',
    '      <div class="map-observation-heading">',
    '        <div><h2>Observations</h2><p id="map-matching-count">Loading…</p></div>',
    '      </div>',
    '      <div id="map-selected-details" class="map-selected-details" hidden></div>',
    '      <div id="map-observation-list" class="map-observation-list" aria-live="polite">',
    '        <p class="map-empty">Loading observations…</p>',
    '      </div>',
    '      <footer class="map-observation-footer">',
    '        <span id="map-pagination-status"></span>',
    '        <button id="map-list-more" class="btn-subtle" type="button" hidden>Show more loaded observations</button>',
    '        <button id="map-load-more" class="btn-subtle" type="button" hidden>Load more from API</button>',
    '      </footer>',
    '    </aside>',
    '    <div class="map-stage">',
    '      <div id="tactical-map" class="maplibre-map-container" role="region" aria-label="Map of source-backed geospatial observations"></div>',
    '    </div>',
    '  </div>',
    '</div>',
  ].join("");
}

function cleanupMap() {
  mapGeneration += 1;
  activeView?.classList.remove("map-page-active");
  activeView?.closest("#view")?.classList.remove("map-page-active");
  activeView = null;
  selectedFeatureKey = null;
  currentFeatures = [];
  totalFeatures = null;
  nextOffset = 0;
  hasMoreFeatures = false;
  visibleListLimit = LIST_PAGE_SIZE;
  isLoading = false;
  lastLoadError = "";
  localOsmOverlay = null;

  if (mapInstance) {
    try {
      mapInstance.remove();
    } catch {
      // MapLibre may already have been removed during route teardown.
    }
    mapInstance = null;
  }

  return mapGeneration;
}

function isCurrentView(generation) {
  return generation === mapGeneration && activeView !== null;
}

function waitForMapLoad(map) {
  if (map.isStyleLoaded()) return Promise.resolve();

  return new Promise((resolve) => {
    const ready = () => {
      map.off("remove", ready);
      resolve();
    };
    map.once("load", ready);
    map.once("remove", ready);
  });
}

function setupObservationLayers(generation) {
  if (!isCurrentView(generation)) return;

  mapInstance.addSource(OBSERVATION_SOURCE, {
    type: "geojson",
    data: { type: "FeatureCollection", features: [] },
    cluster: true,
    clusterRadius: 42,
    clusterMaxZoom: 13,
  });

  mapInstance.addLayer({
    id: CLUSTER_LAYER,
    type: "circle",
    source: OBSERVATION_SOURCE,
    filter: ["has", "point_count"],
    paint: {
      "circle-color": "#1684a8",
      "circle-radius": ["step", ["get", "point_count"], 14, 10, 18, 50, 23],
      "circle-stroke-color": "#d8f2fa",
      "circle-stroke-width": 1.5,
    },
  });

  mapInstance.addLayer({
    id: CLUSTER_COUNT_LAYER,
    type: "symbol",
    source: OBSERVATION_SOURCE,
    filter: ["has", "point_count"],
    layout: {
      "text-field": ["get", "point_count_abbreviated"],
      "text-size": 11,
    },
    paint: { "text-color": "#ffffff" },
  });

  mapInstance.addLayer({
    id: POINT_LAYER,
    type: "circle",
    source: OBSERVATION_SOURCE,
    filter: ["!", ["has", "point_count"]],
    paint: {
      "circle-color": [
        "case",
        ["boolean", ["get", "location_conflict"], false],
        "#fb7185",
        "#38bdf8",
      ],
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 3, 4, 12, 7],
      "circle-opacity": 0.92,
      "circle-stroke-color": "#f1f5f9",
      "circle-stroke-width": 1.25,
    },
  });

  mapInstance.on("click", CLUSTER_LAYER, handleClusterClick);
  mapInstance.on("click", POINT_LAYER, (event) => {
    const renderedFeature = event.features?.[0];
    const key = renderedFeature ? featureKey(renderedFeature) : null;
    const feature = currentFeatures.find((item) => featureKey(item) === key);
    if (feature) selectObservation(feature, false);
  });
  mapInstance.on("mouseenter", CLUSTER_LAYER, setPointerCursor);
  mapInstance.on("mouseleave", CLUSTER_LAYER, clearPointerCursor);
  mapInstance.on("mouseenter", POINT_LAYER, setPointerCursor);
  mapInstance.on("mouseleave", POINT_LAYER, clearPointerCursor);
}

function handleClusterClick(event) {
  const cluster = event.features?.[0];
  if (!cluster || !mapInstance) return;

  const source = mapInstance.getSource(OBSERVATION_SOURCE);
  source?.getClusterExpansionZoom(cluster.properties.cluster_id, (error, zoom) => {
    if (!error && Number.isFinite(zoom)) {
      mapInstance.easeTo({ center: cluster.geometry.coordinates, zoom });
    }
  });
}

function setPointerCursor() {
  if (mapInstance) mapInstance.getCanvas().style.cursor = "pointer";
}

function clearPointerCursor() {
  if (mapInstance) mapInstance.getCanvas().style.cursor = "";
}

function setupEventListeners(view, generation) {
  view.querySelector("#map-refresh")?.addEventListener("click", () => {
    void loadGeospatialData(view, { fitToData: false }, generation);
  });

  view.querySelector("#map-load-more")?.addEventListener("click", () => {
    void loadGeospatialData(view, { append: true }, generation);
  });

  view.querySelector("#map-list-more")?.addEventListener("click", () => {
    visibleListLimit += LIST_PAGE_SIZE;
    renderObservations(view);
  });

  view.querySelector("#map-search")?.addEventListener("input", () => {
    visibleListLimit = LIST_PAGE_SIZE;
    renderObservations(view);
  });

  view.querySelector("#map-type-filter")?.addEventListener("change", () => {
    visibleListLimit = LIST_PAGE_SIZE;
    renderObservations(view);
  });

  view.querySelector("#map-osm-toggle")?.addEventListener("change", (event) => {
    localOsmOverlay?.setVisible(event.currentTarget.checked);
  });

  view.querySelector("#map-export-geojson")?.addEventListener("click", exportLoadedGeoJSON);

  view.querySelector("#map-observation-list")?.addEventListener("click", (event) => {
    const row = event.target.closest("[data-observation-key]");
    if (!row) return;
    const key = row.getAttribute("data-observation-key");
    const feature = currentFeatures.find((item) => featureKey(item) === key);
    if (feature) selectObservation(feature, true);
  });

  view.querySelector("#map-selected-details")?.addEventListener("click", (event) => {
    if (event.target.closest("[data-action='clear-selection']")) {
      selectedFeatureKey = null;
      renderObservations(view);
    }
  });

  view.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && selectedFeatureKey) {
      selectedFeatureKey = null;
      renderObservations(view);
    }
  });

  if (!isCurrentView(generation)) return;
  requestAnimationFrame(() => mapInstance?.resize());
}

async function loadGeospatialData(view, { append = false, fitToData = false } = {}, generation) {
  if (!isCurrentView(generation) || isLoading) return;

  isLoading = true;
  lastLoadError = "";
  const loadMoreButton = view.querySelector("#map-load-more");
  if (loadMoreButton) loadMoreButton.disabled = true;
  setDataStatus(view, append ? "Loading more observations from API…" : "Loading observations from API…", "loading");

  const offset = append ? nextOffset : 0;
  const url = "/api/admin/geospatial/features?limit=" + PAGE_SIZE + "&offset=" + offset;

  try {
    const response = await get(url);
    if (!isCurrentView(generation)) return;

    const rawFeatures = Array.isArray(response.features) ? response.features : [];
    const validFeatures = prepareGeospatialFeatures(response);

    if (append) {
      const existingKeys = new Set(currentFeatures.map(featureKey));
      currentFeatures = currentFeatures.concat(validFeatures.filter((feature) => !existingKeys.has(featureKey(feature))));
    } else {
      currentFeatures = validFeatures;
      selectedFeatureKey = null;
    }

    totalFeatures = Number.isFinite(response.total) ? response.total : null;
    nextOffset = offset + rawFeatures.length;
    hasMoreFeatures = Boolean(response.has_more);
    renderEntityTypeOptions(view);
    renderObservations(view);
    setDataStatus(view, getLoadedStatus(), "success");

    if (fitToData) fitMapToFeatures(validFeatures);
  } catch (error) {
    if (!isCurrentView(generation)) return;
    lastLoadError = error instanceof Error ? error.message : String(error);
    setDataStatus(view, "Could not load observations: " + lastLoadError, "error");
    renderObservations(view);
  } finally {
    if (isCurrentView(generation)) {
      isLoading = false;
      if (loadMoreButton) loadMoreButton.disabled = false;
      renderPaginationStatus(view);
    }
  }
}

function getLoadedStatus() {
  const loaded = currentFeatures.length.toLocaleString();
  if (totalFeatures === null) return "Loaded " + loaded + " observations";
  return "Loaded " + loaded + " of " + totalFeatures.toLocaleString() + " observations";
}

function setDataStatus(view, message, state) {
  const status = view.querySelector("#map-data-status");
  if (!status) return;
  status.textContent = message;
  status.className = "map-data-status is-" + state;
}

function updateOsmStatus(view, message) {
  const status = view.querySelector("#map-osm-status");
  if (!status) return;
  status.textContent = message;
  status.classList.toggle("is-error", /offline|unavailable|not published/i.test(message));
}

function updateOsmAvailability(view, overlay) {
  const toggle = view.querySelector("#map-osm-toggle");
  if (!toggle) return;
  toggle.disabled = !overlay?.available;
  toggle.checked = Boolean(overlay?.available);
}

function renderEntityTypeOptions(view) {
  const select = view.querySelector("#map-type-filter");
  if (!select) return;

  const previousValue = select.value;
  const entityTypes = Array.from(new Set(
    currentFeatures
      .map((feature) => feature.properties?.entity_type)
      .filter((value) => typeof value === "string" && value.trim())
  )).sort((left, right) => left.localeCompare(right));

  select.innerHTML = '<option value="">All entity types</option>' + entityTypes
    .map((value) => '<option value="' + esc(value) + '">' + esc(value) + "</option>")
    .join("");

  if (entityTypes.includes(previousValue)) select.value = previousValue;
}

function renderObservations(view) {
  const query = view.querySelector("#map-search")?.value ?? "";
  const entityType = view.querySelector("#map-type-filter")?.value ?? "";
  const filteredFeatures = filterGeospatialFeatures(currentFeatures, { query, entityType });

  if (selectedFeatureKey && !filteredFeatures.some((feature) => featureKey(feature) === selectedFeatureKey)) {
    selectedFeatureKey = null;
  }

  const matchingCount = view.querySelector("#map-matching-count");
  if (matchingCount) {
    matchingCount.textContent = filteredFeatures.length.toLocaleString() + " matching loaded observations";
  }

  updateObservationSource(filteredFeatures);
  renderObservationList(view, filteredFeatures);
  renderSelectedDetails(view, filteredFeatures);
  renderPaginationStatus(view);
}

function updateObservationSource(features) {
  const source = mapInstance?.getSource(OBSERVATION_SOURCE);
  if (source) {
    source.setData({ type: "FeatureCollection", features });
  }
}

function renderObservationList(view, features) {
  const list = view.querySelector("#map-observation-list");
  if (!list) return;

  if (!features.length) {
    let message = "No source-backed observations were returned by the API.";
    if (lastLoadError && !currentFeatures.length) message = "Could not load observations. " + lastLoadError;
    else if (currentFeatures.length) message = "No loaded observations match this search.";
    list.innerHTML = '<p class="map-empty">' + esc(message) + "</p>";
    return;
  }

  const visibleFeatures = features.slice(0, visibleListLimit);
  list.innerHTML = visibleFeatures.map(renderObservationRow).join("");
  const showMoreButton = view.querySelector("#map-list-more");
  if (showMoreButton) showMoreButton.hidden = visibleFeatures.length >= features.length;
}

function renderObservationRow(feature) {
  const properties = feature.properties ?? {};
  const key = featureKey(feature);
  const coordinates = feature.geometry.coordinates;
  const [longitude, latitude] = coordinates;
  const label = properties.name || properties.entity_id || "Unnamed observation";
  const entityType = properties.entity_type || "Entity type not recorded";
  const observedAt = properties.observed_at || "Observation time not recorded";
  const sourceIds = Array.isArray(properties.source_ids) ? properties.source_ids : [];
  const sourceLabel = sourceIds.length
    ? '<span class="map-observation-source-count">' + sourceIds.length + " source" + (sourceIds.length === 1 ? "" : "s") + "</span>"
    : "";

  return [
    '<button class="map-observation-row' + (key === selectedFeatureKey ? " is-selected" : "") + '" type="button" data-observation-key="' + esc(key) + '">',
    '  <span class="map-observation-row-title">' + esc(label) + "</span>",
    '  <span class="map-observation-row-meta">' + esc(entityType) + "</span>",
    '  <span class="map-observation-row-meta">' + esc(formatCoords(latitude, longitude)) + "</span>",
    '  <span class="map-observation-row-footer">' + esc(observedAt) + sourceLabel + "</span>",
    "</button>",
  ].join("");
}

function renderSelectedDetails(view, filteredFeatures) {
  const details = view.querySelector("#map-selected-details");
  if (!details) return;

  const feature = filteredFeatures.find((item) => featureKey(item) === selectedFeatureKey);
  if (!feature) {
    details.hidden = true;
    details.innerHTML = "";
    return;
  }

  const properties = feature.properties ?? {};
  const [longitude, latitude] = feature.geometry.coordinates;
  const label = properties.name || properties.entity_id || "Unnamed observation";
  const rows = [
    detailRow("Entity ID", properties.entity_id),
    detailRow("Entity type", properties.entity_type),
    detailRow("Category", properties.category),
    detailRow("Coordinates", formatCoords(latitude, longitude)),
    detailRow("Location URI", properties.location_uri),
    detailRow("Observed at", properties.observed_at),
    detailRow("Recorded at", properties.recorded_at),
    detailRow("Source IDs", properties.source_ids),
    detailRow("Assertion IDs", properties.assertion_ids),
    detailRow("Identity reports", properties.identity_reports),
    detailRow(
      "Location conflict",
      typeof properties.location_conflict === "boolean"
        ? (properties.location_conflict ? "Reported" : "Not reported")
        : null
    ),
  ].filter(Boolean).join("");

  details.hidden = false;
  details.innerHTML = [
    '<div class="map-selected-details-heading">',
    '  <div><span>Selected observation</span><h3>' + esc(label) + "</h3></div>",
    '  <button class="map-clear-selection" type="button" data-action="clear-selection" aria-label="Clear selected observation">&times;</button>',
    "</div>",
    rows ? '<dl class="map-detail-list">' + rows + "</dl>" : '<p class="map-empty">No additional attributes were returned for this observation.</p>',
  ].join("");
}

function detailRow(label, value) {
  if (value === null || value === undefined || value === "") return "";

  let displayValue;
  if (Array.isArray(value)) {
    displayValue = value.some((item) => item !== null && typeof item === "object")
      ? JSON.stringify(value)
      : value.map((item) => String(item)).join(", ");
  } else if (typeof value === "object") {
    displayValue = JSON.stringify(value);
  } else {
    displayValue = String(value);
  }
  if (!displayValue) return "";

  return '<div class="map-detail-row"><dt>' + esc(label) + '</dt><dd>' + esc(displayValue) + "</dd></div>";
}

function renderPaginationStatus(view) {
  const status = view.querySelector("#map-pagination-status");
  const loadMoreButton = view.querySelector("#map-load-more");
  if (status) {
    const loaded = currentFeatures.length.toLocaleString();
    status.textContent = totalFeatures === null
      ? loaded + " observations loaded"
      : loaded + " of " + totalFeatures.toLocaleString() + " observations loaded";
  }
  if (loadMoreButton) {
    loadMoreButton.hidden = !hasMoreFeatures;
    loadMoreButton.disabled = isLoading;
  }
}

function fitMapToFeatures(features) {
  if (!mapInstance || !features.length) return;

  const coordinates = features.map((feature) => feature.geometry.coordinates);
  const longitudes = coordinates.map((coordinate) => coordinate[0]);
  const latitudes = coordinates.map((coordinate) => coordinate[1]);
  const west = Math.min(...longitudes);
  const east = Math.max(...longitudes);
  const south = Math.min(...latitudes);
  const north = Math.max(...latitudes);

  if (east - west < 0.1 && north - south < 0.1) {
    mapInstance.jumpTo({ center: [longitudes[0], latitudes[0]], zoom: 9 });
    return;
  }

  fitMapToBounds(mapInstance, [[west, south], [east, north]]);
}

function selectObservation(feature, moveToFeature) {
  selectedFeatureKey = featureKey(feature);
  if (moveToFeature && mapInstance) {
    mapInstance.easeTo({
      center: feature.geometry.coordinates,
      zoom: Math.max(14, mapInstance.getZoom()),
      duration: 500,
    });
  }
  if (activeView) renderObservations(activeView);
}

function exportLoadedGeoJSON() {
  if (!currentFeatures.length) return;

  const collection = { type: "FeatureCollection", features: currentFeatures };
  const blob = new Blob([JSON.stringify(collection, null, 2)], { type: "application/geo+json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "geospatial-observations.geojson";
  anchor.click();
  URL.revokeObjectURL(url);
}
