/** Map source-reported positions and the locally hosted OSM ontology layer. */
import { esc, get, post, badge, formatCoords, showToast } from "../api.js";

let mapInstance = null;
let currentFeatures = [];
let activeFeatures = [];
let latestObservedAt = null;
let currentTotal = 0;
const identityLookups = new Map();
const layers = { positions: null, ontologyOsm: null };
const OSM_OVERVIEW_LAYER = "foundry_osm:ontology_overview";
const OSM_DETAIL_LAYER = "foundry_osm:ontology_features";
const OSM_OVERVIEW_STYLE = "ontology_overview";
const OSM_DETAIL_STYLE = "ontology_osm";
const OSM_DETAIL_MIN_ZOOM = 12;
const POSITION_CLUSTER_MAX_ZOOM = 8;
const POSITION_CLUSTER_CELL_SIZE = 56;

export async function renderMap(view) {
  currentFeatures = [];
  activeFeatures = [];
  latestObservedAt = null;
  currentTotal = 0;
  if (mapInstance) {
    mapInstance.remove();
    mapInstance = null;
  }

  view.innerHTML = `
    <div class="map-view-container">
      <header class="map-hud-header">
        <div class="map-hud-title">
          <span class="badge info">PROJECT DATA ONLY</span>
          <strong>Vietnam & South China Sea · Position Map</strong>
          <span id="position-as-of" class="muted">Loading source timestamps…</span>
        </div>
        <div class="map-hud-filters">
          <input id="map-search" type="search" placeholder="Search entity, identifier, or source…" class="map-search-input">
          <div class="map-layer-toggles">
            <label><input type="checkbox" id="toggle-positions" checked> Source positions (<span id="count-positions">0</span>)</label>
            <label><input type="checkbox" id="toggle-ontology-osm" checked> OSM ontology <span id="geoserver-status">(overview z6–11 · full detail z12+)</span></label>
          </div>
          <button id="map-reset-view" class="btn-subtle" title="Reset map view">Reset View</button>
        </div>
      </header>

      <div class="map-body-wrapper">
        <div id="leaflet-map" class="leaflet-map-canvas"></div>
        <aside id="map-drawer" class="map-drawer closed">
          <div class="map-drawer-header">
            <h3 id="drawer-title">Source Observation</h3>
            <button id="drawer-close" class="btn-icon" aria-label="Close">&times;</button>
          </div>
          <div id="drawer-content" class="map-drawer-body">
            <p class="empty">Select a source-backed position or an OSM ontology feature.</p>
          </div>
        </aside>
      </div>
      <footer class="map-playback-hud">
        <span id="map-data-status">Only source-backed positions and locally hosted OSM features are shown; no external basemap tiles are loaded.</span>
      </footer>
    </div>`;

  view._cleanup = () => {
    if (mapInstance) {
      mapInstance.remove();
      mapInstance = null;
    }
  };

  const mapEl = view.querySelector("#leaflet-map");
  if (!mapEl) return;

  let localSessionReady = false;
  try {
    await post("/api/crawler/session", {});
    localSessionReady = true;
  } catch {
    // Source positions remain available when GeoServer's local session is absent.
  }

  mapInstance = L.map(mapEl, {
    center: [14.0, 111.0],
    zoom: 6,
    minZoom: 6,
    maxZoom: 18,
    zoomControl: false,
  });
  L.control.zoom({ position: "topright" }).addTo(mapInstance);

  layers.positions = L.layerGroup().addTo(mapInstance);
  layers.ontologyOsm = L.tileLayer.wms("/api/geoserver/wms", {
    layers: `${OSM_OVERVIEW_LAYER},${OSM_DETAIL_LAYER}`,
    styles: `${OSM_OVERVIEW_STYLE},${OSM_DETAIL_STYLE}`,
    format: "image/png",
    transparent: true,
    version: "1.1.1",
    srs: "EPSG:3857",
    minZoom: 6,
    maxZoom: 19,
    tileSize: 256,
    opacity: 0.82,
    updateWhenIdle: true,
    keepBuffer: 1,
  });
  const geoserverStatus = updateGeoServerStatus(localSessionReady);

  let positionLoadSequence = 0;
  const loadPositions = async () => {
    const requestSequence = ++positionLoadSequence;
    const bounds = mapInstance.getBounds();
    const wrapLongitude = (value) => ((value + 180) % 360 + 360) % 360 - 180;
    const longitudeSpan = bounds.getEast() - bounds.getWest();
    const west = longitudeSpan >= 360 ? -180 : wrapLongitude(bounds.getWest());
    const east = longitudeSpan >= 360 ? 180 : wrapLongitude(bounds.getEast());
    const params = new URLSearchParams({
      limit: "5000",
      west: String(west),
      south: String(Math.max(-90, bounds.getSouth())),
      east: String(east),
      north: String(Math.min(90, bounds.getNorth())),
    });
    try {
      const geoData = await get(`/api/admin/geospatial/features?${params}`);
      if (requestSequence !== positionLoadSequence) return;
      currentFeatures = geoData.features || [];
      currentTotal = geoData.total || 0;
      latestObservedAt = geoData.latest_observed_at;
      activeFeatures = filterPositionFeatures(currentFeatures);
      renderFeaturesOnMap(activeFeatures, latestObservedAt);
    } catch (error) {
      if (requestSequence !== positionLoadSequence) return;
      const status = view.querySelector("#map-data-status");
      if (status) status.textContent = `Could not load source-backed positions: ${error.message}`;
    }
  };
  await loadPositions();

  const geoserverAvailable = await geoserverStatus;
  if (geoserverAvailable && view.querySelector("#toggle-ontology-osm")?.checked) {
    layers.ontologyOsm.addTo(mapInstance);
  }
  const ontologyToggle = view.querySelector("#toggle-ontology-osm");
  if (ontologyToggle) ontologyToggle.disabled = !geoserverAvailable;
  setupEventListeners(view, geoserverAvailable, loadPositions);
}

function sourceColor(props) {
  return props.location_conflict ? "#f87171" : "#38bdf8";
}

function renderFeaturesOnMap(features, latestObservedAt = null) {
  layers.positions.clearLayers();
  const positioned = features.filter((feature) =>
    feature.geometry?.type === "Point" &&
    Array.isArray(feature.geometry.coordinates) &&
    Array.isArray(feature.properties?.source_ids) &&
    feature.properties.source_ids.length > 0
  );

  if (mapInstance.getZoom() <= POSITION_CLUSTER_MAX_ZOOM) {
    renderPositionClusters(positioned);
  } else {
    positioned.forEach(addPositionMarker);
  }

  const count = document.getElementById("count-positions");
  if (count) count.textContent = String(positioned.length);
  const asOf = document.getElementById("position-as-of");
  if (asOf) {
    asOf.textContent = latestObservedAt
      ? `Latest observation: ${latestObservedAt}`
      : "No source-backed position observations";
  }
  const status = document.getElementById("map-data-status");
  if (status) {
    status.textContent = positioned.length
      ? currentTotal > currentFeatures.length
        ? `Showing ${positioned.length} of ${currentTotal} source-backed positions in this viewport. Zoom in to narrow a dense area; these are last reported observations, not live telemetry.`
        : `Showing ${positioned.length} source-backed positions in this viewport. Nearby positions are grouped when zoomed out; these are last reported observations, not live telemetry.`
      : currentFeatures.length
        ? "No source observations match this search."
        : "No source-backed coordinate assertions are available; no sample positions are shown.";
  }
}

function renderPositionClusters(features) {
  const zoom = mapInstance.getZoom();
  const cells = new Map();

  features.forEach((feature) => {
    const [longitude, latitude] = feature.geometry.coordinates;
    const point = mapInstance.project([latitude, longitude], zoom);
    const cellX = Math.floor(point.x / POSITION_CLUSTER_CELL_SIZE);
    const cellY = Math.floor(point.y / POSITION_CLUSTER_CELL_SIZE);
    const key = `${cellX}:${cellY}`;
    let cell = cells.get(key);
    if (!cell) {
      cell = { features: [], x: 0, y: 0 };
      cells.set(key, cell);
    }
    cell.features.push(feature);
    cell.x += point.x;
    cell.y += point.y;
  });

  cells.forEach((cell) => {
    if (cell.features.length === 1) {
      addPositionMarker(cell.features[0]);
      return;
    }

    const count = cell.features.length;
    const center = mapInstance.unproject(
      L.point(cell.x / count, cell.y / count),
      zoom,
    );
    const size = count >= 100 ? 50 : count >= 10 ? 44 : 38;
    const cluster = L.marker(center, {
      icon: L.divIcon({
        className: "position-cluster-icon",
        html: `<span class="position-cluster" style="--cluster-size:${size}px" aria-label="${count} source-backed positions">${count}</span>`,
        iconSize: [size, size],
        iconAnchor: [size / 2, size / 2],
      }),
      keyboard: true,
      title: `${count} source-backed positions`,
    });
    cluster.bindTooltip(`${count} source-backed positions`, { direction: "top" });
    cluster.on("click", () => zoomToCluster(cell.features, center));
    layers.positions.addLayer(cluster);
  });
}

function zoomToCluster(features, center) {
  const locations = features.map((feature) => {
    const [longitude, latitude] = feature.geometry.coordinates;
    return L.latLng(latitude, longitude);
  });
  const uniqueLocations = new Set(
    locations.map((location) => `${location.lat}:${location.lng}`),
  );
  if (uniqueLocations.size === 1) {
    mapInstance.setView(center, Math.min(mapInstance.getZoom() + 2, 10));
    return;
  }
  mapInstance.fitBounds(L.latLngBounds(locations).pad(0.3), {
    maxZoom: 10,
    padding: [24, 24],
  });
}

function addPositionMarker(feature) {
  const props = feature.properties;
  const [longitude, latitude] = feature.geometry.coordinates;
  const marker = L.circleMarker([latitude, longitude], {
    radius: 6,
    color: sourceColor(props),
    weight: 2,
    fillColor: sourceColor(props),
    fillOpacity: 0.75,
  });
  marker.bindPopup(buildPositionPopup(feature));
  marker.on("popupopen", async () => {
    const identity = await lookupIdentity(props);
    marker.setPopupContent(buildPositionPopup(feature, identity, true));
  });
  marker.on("click", () => openDrawer(feature));
  layers.positions.addLayer(marker);
}

function openDrawer(feature) {
  const drawer = document.getElementById("map-drawer");
  const title = document.getElementById("drawer-title");
  const content = document.getElementById("drawer-content");
  if (!drawer || !content || !title) return;

  const props = feature.properties || {};
  const [longitude, latitude] = feature.geometry.coordinates;
  title.textContent = displayName(props) || "Source Observation";
  drawer.dataset.entityId = props.entity_id || "";
  renderDrawerContent(content, props, latitude, longitude);
  drawer.classList.remove("closed");
  void lookupIdentity(props).then((identity) => {
    if (drawer.dataset.entityId !== props.entity_id) return;
    title.textContent = displayName(props, identity) || "Source Observation";
    renderDrawerContent(content, props, latitude, longitude, identity, true);
  });
}

function renderDrawerContent(
  content,
  props,
  latitude,
  longitude,
  identity = null,
  lookupComplete = false,
) {
  const rows = [
    ["Canonical entity", props.entity_id],
    ["Entity type", props.entity_type],
    ["Coordinates", formatCoords(latitude, longitude)],
    ["Location IRI", props.location_uri],
    ["Observed at", props.observed_at],
    ["Recorded at", props.recorded_at],
    ["Sources", (props.source_ids || []).join(", ")],
    ["Assertions", (props.assertion_ids || []).join(", ")],
    ["Same-time location conflict", props.location_conflict ? "Yes" : "No"],
  ].filter(([, value]) => value != null && value !== "");
  content.innerHTML = `
    <div class="drawer-section">
      <div class="row section-heading"><h4>Source Position</h4>${badge(props.location_conflict ? "warn" : "info", "Historical observation")}</div>
      ${renderIdentityDetails(props, identity, lookupComplete)}
      <table class="data"><tbody>
        ${rows.map(([label, value]) => `<tr><td>${esc(label)}</td><td class="mono">${esc(value)}</td></tr>`).join("")}
      </tbody></table>
      <p class="muted">The position and any AIS or ADS-B fields above are tied to this observation. Registry lookups are current metadata and may differ from the identity at the historical time.</p>
    </div>
    <div class="drawer-actions">
      <a href="#/intelligence?q=${encodeURIComponent(props.name || "")}" class="btn-primary" style="display:inline-block;text-align:center;text-decoration:none;">Open Entity 360°</a>
    </div>`;
}

function buildPositionPopup(feature, identity = null, lookupComplete = false) {
  const props = feature.properties || {};
  const [longitude, latitude] = feature.geometry.coordinates;
  const currentName = displayName(props, identity) || props.name || "Source Observation";
  return `
    <div class="map-popup">
      <div class="map-popup-header"><strong>${esc(currentName)}</strong>${badge(props.location_conflict ? "warn" : "info", props.location_conflict ? "Conflicting reports" : "Source report")}</div>
      <div class="map-popup-meta">
        <div>Type: <strong>${esc(props.entity_type)}</strong></div>
        <div>Observed: <code>${esc(props.observed_at)}</code></div>
        <div>Recorded: <code>${esc(props.recorded_at || "—")}</code></div>
        <div>Coordinates: <span class="mono">${formatCoords(latitude, longitude)}</span></div>
        <div>Sources: <code>${esc((props.source_ids || []).join(", "))}</code></div>
        ${renderIdentityDetails(props, identity, lookupComplete)}
        ${props.location_conflict ? "<div>Other coordinates were reported at the same observation time; see the linked assertions.</div>" : ""}
      </div>
      <div class="map-popup-actions">
        <a href="#/intelligence?q=${encodeURIComponent(currentName)}" class="popup-btn">Open Entity 360°</a>
      </div>
    </div>`;
}

function renderIdentityDetails(props, identity = null, lookupComplete = false) {
  if (identity) {
    const rows = identity.kind === "aircraft"
      ? [
          ["Registration", identity.registration],
          ["Registered operator", identity.operator],
          ["Registered operator country", countryLabel(identity.country, identity.country_code)],
          ["Aircraft type", identity.aircraft_type || identity.icao_type],
          ["Identity source", "ADSBDB · current registry lookup"],
        ]
      : [
          ["Vessel name", identity.name],
          ["Flag country", countryLabel(identity.country, identity.country_code)],
          ["IMO", identity.imo],
          ["Call sign", identity.callsign],
          ["Identity source", "Open Waters AIS · last known state"],
        ];
    return `<div class="identity-details">${rows
      .filter(([, value]) => value != null && value !== "")
      .map(([label, value]) => `<div>${esc(label)}: <strong>${esc(value)}</strong></div>`)
      .join("")}</div>`;
  }

  const reports = Array.isArray(props.identity_reports) ? props.identity_reports : [];
  if (!reports.length) {
    const message = lookupComplete
      ? "No current registry metadata was returned; historical source reports remain authoritative for the observation time."
      : "Looking up registered name and country…";
    return `<div class="identity-details"><div class="muted">${esc(message)}</div></div>`;
  }
  return `<div class="identity-details">${reports.map((report) => {
    const values = [
      ["Reported name", report.reported_name],
      ["Registration", report.registration],
      ["Operator", report.operator],
      ["Country", countryLabel(report.country, report.country_code)],
      ["Call sign", report.callsign],
      ["Aircraft type", report.aircraft_type],
      ["Ship type", report.ship_type],
      ["IMO", report.imo],
    ].filter(([, value]) => value != null && value !== "");
    if (!values.length) return "";
    const source = sourceLabel(report.source_id);
    return `<div class="identity-report"><strong>${esc(source)}</strong>${values
      .map(([label, value]) => `<div>${esc(label)}: <strong>${esc(value)}</strong></div>`)
      .join("")}</div>`;
  }).join("")}</div>`;
}

function displayName(props, identity = null) {
  if (identity?.display_name) return identity.display_name;
  const reports = Array.isArray(props.identity_reports) ? props.identity_reports : [];
  const names = [...new Set(reports.map((report) => report.reported_name).filter(Boolean))];
  if (names.length === 1) return names[0];
  const registrations = [...new Set(reports.map((report) => report.registration).filter(Boolean))];
  if (registrations.length === 1) return registrations[0];
  return props.name;
}

function countryLabel(name, code) {
  if (name) return name;
  if (!code) return "";
  if (/^[A-Za-z]{2}$/.test(code) && typeof Intl.DisplayNames === "function") {
    const label = new Intl.DisplayNames(["en"], { type: "region" }).of(code.toUpperCase());
    if (label && label !== code.toUpperCase()) return `${label} (${code.toUpperCase()})`;
  }
  return code;
}

function sourceLabel(sourceId) {
  if (String(sourceId || "").includes("openwaters")) return "Open Waters AIS · reported at observation time";
  if (String(sourceId || "").includes("opensky")) return "OpenSky · country inferred from ICAO24";
  if (String(sourceId || "").includes("adsb")) return "ADS-B · reported at observation time";
  return sourceId || "Source report";
}

function lookupIdentity(props) {
  const entityId = props.entity_id;
  if (!entityId) return Promise.resolve(null);
  if (identityLookups.has(entityId)) return identityLookups.get(entityId);
  const promise = get(`/api/admin/geospatial/identity?entity_id=${encodeURIComponent(entityId)}`)
    .then((result) => result.identity || null)
    .catch(() => null);
  identityLookups.set(entityId, promise);
  return promise;
}

function closeDrawer() {
  document.getElementById("map-drawer")?.classList.add("closed");
}

function setupEventListeners(view, localSessionReady, loadPositions) {
  view.querySelector("#drawer-close")?.addEventListener("click", closeDrawer);
  view.querySelector("#toggle-positions")?.addEventListener("change", (event) => {
    if (event.target.checked) mapInstance.addLayer(layers.positions);
    else mapInstance.removeLayer(layers.positions);
  });
  view.querySelector("#toggle-ontology-osm")?.addEventListener("change", (event) => {
    if (event.target.checked && localSessionReady) mapInstance.addLayer(layers.ontologyOsm);
    else mapInstance.removeLayer(layers.ontologyOsm);
  });
  mapInstance.on("click", identifyOntologyFeature);
  mapInstance.on("zoomend", () => renderFeaturesOnMap(activeFeatures, latestObservedAt));
  let positionLoadTimer = null;
  mapInstance.on("moveend", () => {
    if (positionLoadTimer) clearTimeout(positionLoadTimer);
    positionLoadTimer = setTimeout(loadPositions, 250);
  });
  view._cleanup = (() => {
    const previousCleanup = view._cleanup;
    return () => {
      if (positionLoadTimer) clearTimeout(positionLoadTimer);
      previousCleanup?.();
    };
  })();
  view.querySelector("#map-reset-view")?.addEventListener("click", () => {
    mapInstance.setView([14.0, 111.0], 6);
  });

  const searchInput = view.querySelector("#map-search");
  searchInput?.addEventListener("input", () => {
    const filtered = filterPositionFeatures(currentFeatures, searchInput.value);
    activeFeatures = filtered;
    renderFeaturesOnMap(filtered, latestObservedAt);
    if (filtered.length === 1 && filtered[0].geometry?.coordinates) {
      const [longitude, latitude] = filtered[0].geometry.coordinates;
      mapInstance.flyTo([latitude, longitude], 10);
    }
  });
}

function filterPositionFeatures(features, rawQuery = document.getElementById("map-search")?.value || "") {
  const query = rawQuery.trim().toLowerCase();
  if (!query) return features;
  return features.filter((feature) => {
    const props = feature.properties || {};
    return [props.name, props.entity_id, ...(props.source_ids || [])]
      .some((value) => String(value || "").toLowerCase().includes(query));
  });
}

async function updateGeoServerStatus(sessionReady) {
  const status = document.getElementById("geoserver-status");
  if (!status) return false;
  if (!sessionReady) {
    status.textContent = "(local GeoServer session unavailable)";
    return false;
  }
  status.textContent = "(checking local OSM data…)";
  try {
    const result = await get("/api/geoserver/status");
    status.textContent = result.available
      ? `(local OSM · overview z${result.overview_zoom} · full detail z${result.detail_zoom}+)`
      : "(OSM layers not published)";
    return result.available;
  } catch {
    status.textContent = "(local GeoServer offline)";
    return false;
  }
}

async function identifyOntologyFeature(event) {
  if (!mapInstance || !layers.ontologyOsm || !mapInstance.hasLayer(layers.ontologyOsm)) return;
  if (event.originalEvent?.target?.closest?.(".leaflet-interactive, .leaflet-marker-icon, .leaflet-popup")) {
    return;
  }
  const detailZoom = mapInstance.getZoom() >= OSM_DETAIL_MIN_ZOOM;
  if (mapInstance.getZoom() < 6) {
    showToast("Zoom to level 6 or closer to inspect OSM ontology features.");
    return;
  }

  const layerName = detailZoom ? OSM_DETAIL_LAYER : OSM_OVERVIEW_LAYER;
  const styleName = detailZoom ? OSM_DETAIL_STYLE : OSM_OVERVIEW_STYLE;

  const point = mapInstance.options.crs.project(event.latlng);
  const tileSpan = 40_075_016.68557849 / 2 ** mapInstance.getZoom();
  const halfTile = tileSpan / 2;
  const params = new URLSearchParams({
    service: "WMS",
    request: "GetFeatureInfo",
    version: "1.1.1",
    layers: layerName,
    query_layers: layerName,
    styles: styleName,
    format: "image/png",
    info_format: "application/json",
    srs: "EPSG:3857",
    bbox: [point.x - halfTile, point.y - halfTile, point.x + halfTile, point.y + halfTile].join(","),
    width: "256",
    height: "256",
    x: "128",
    y: "128",
    feature_count: "5",
    buffer: "4",
  });

  try {
    const response = await fetch(`/api/geoserver/wms?${params}`, {
      headers: { Accept: "application/json" },
    });
    if (!response.ok) throw new Error("GeoServer identify request failed");
    const result = await response.json();
    const feature = result.features?.[0];
    if (!feature) {
      showToast("No OSM ontology feature at this location.");
      return;
    }
    openOntologyFeature(feature.properties || {}, feature.geometry || null);
  } catch (error) {
    showToast(error.message || "Could not inspect the OSM feature.", "warn");
  }
}

function openOntologyFeature(properties, geometry) {
  const drawer = document.getElementById("map-drawer");
  const title = document.getElementById("drawer-title");
  const content = document.getElementById("drawer-content");
  if (!drawer || !content || !title) return;

  const tags = decodeGeoServerJson(properties.tags_json) || {};
  const nodeRefs = decodeGeoServerJson(properties.node_refs_json) || [];
  const members = decodeGeoServerJson(properties.members_json) || [];
  const osmId = `${properties.osm_type || "OSM"}/${properties.osm_id || "unknown"}`;
  title.textContent = tags.name || osmId;
  const rows = [
    ["Canonical IRI", properties.feature_iri],
    ["Ontology class", properties.class_iri],
    ["OSM object", osmId],
    ["Version", properties.version],
    ["Updated", properties.osm_timestamp],
    ["Geometry", geometry?.type],
    ["Source", properties.source_iri],
    ["Dataset", properties.dataset_id],
  ].filter(([, value]) => value != null && value !== "");
  const tagRows = Object.entries(tags).slice(0, 40).map(([key, value]) => [
    `tag: ${key}`,
    typeof value === "string" ? value : JSON.stringify(value),
  ]);
  content.innerHTML = `
    <div class="drawer-section">
      <div class="row section-heading"><h4>OSM Ontology Feature</h4>${badge("info", "GeoServer WMS")}</div>
      <table class="data"><tbody>
        ${rows.map(([key, value]) => `<tr><td>${esc(key)}</td><td class="mono">${esc(value)}</td></tr>`).join("")}
        ${tagRows.map(([key, value]) => `<tr><td><code>${esc(key)}</code></td><td>${esc(value)}</td></tr>`).join("")}
      </tbody></table>
      ${renderReferenceList("Way node references", nodeRefs)}
      ${renderReferenceList("Relation members", members)}
      ${Object.keys(tags).length > tagRows.length ? `<p class="muted">Showing ${tagRows.length} of ${Object.keys(tags).length} tags.</p>` : ""}
    </div>`;
  drawer.classList.remove("closed");
}

function decodeGeoServerJson(value) {
  if (typeof value !== "string") return value;
  try {
    return JSON.parse(value);
  } catch {
    return null;
  }
}

function renderReferenceList(label, values) {
  if (!Array.isArray(values) || values.length === 0) return "";
  const preview = values.slice(0, 40);
  const entries = preview.map((value) => {
    const text = typeof value === "string" ? value : JSON.stringify(value);
    return `<li><code>${esc(text)}</code></li>`;
  }).join("");
  const remainder = values.length > preview.length
    ? `<p class="muted">Showing ${preview.length} of ${values.length} records.</p>`
    : "";
  return `<details><summary>${esc(label)} (${values.length})</summary><ol>${entries}</ol>${remainder}</details>`;
}
