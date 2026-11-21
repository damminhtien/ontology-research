/** Geospatial Operations Map: Interactive Leaflet 2D tactical map with real-time AIS tracks,
 * maritime facilities, EEZ boundaries, OSM features, and historical trajectory playback.
 */
import { esc, get, post, badge, formatCoords, showToast } from "../api.js";

let mapInstance = null;
let playbackTimer = null;
let currentFeatures = [];
let layers = {
  vessels: null,
  tracks: null,
  facilities: null,
  zones: null,
  osm: null,
  ontologyOsm: null,
};

export async function renderMap(view) {
  // Clear any existing map or timer
  if (playbackTimer) {
    clearInterval(playbackTimer);
    playbackTimer = null;
  }
  if (mapInstance) {
    try {
      mapInstance.remove();
    } catch {
      // ignore
    }
    mapInstance = null;
  }

  view.innerHTML = `
    <div class="map-view-container">
      <!-- Map Top HUD Bar -->
      <header class="map-hud-header">
        <div class="map-hud-title">
          <span class="live-indicator"><span class="pulse-dot green"></span> LIVE TELEMETRY</span>
          <strong>Vietnam & South China Sea Maritime Geospatial Platform</strong>
        </div>
        <div class="map-hud-filters">
          <input id="map-search" type="search" placeholder="Search vessel, port, MMSI, coordinate…" class="map-search-input">
          <div class="map-layer-toggles">
            <label><input type="checkbox" id="toggle-vessels" checked> Vessels (<span id="count-vessels">0</span>)</label>
            <label><input type="checkbox" id="toggle-facilities" checked> Ports & Bases (<span id="count-facilities">0</span>)</label>
            <label><input type="checkbox" id="toggle-tracks" checked> Trajectories</label>
            <label><input type="checkbox" id="toggle-zones" checked> EEZ / Zones</label>
            <label><input type="checkbox" id="toggle-osm" checked> OSM Layer</label>
            <label><input type="checkbox" id="toggle-ontology-osm" checked> Full OSM ontology <span id="geoserver-status">(zoom 9+)</span></label>
          </div>
          <button id="map-reset-view" class="btn-subtle" title="Reset Camera">Reset View</button>
        </div>
      </header>

      <!-- Map & Side Drawer Layout -->
      <div class="map-body-wrapper">
        <div id="leaflet-map" class="leaflet-map-canvas"></div>

        <!-- Entity Inspector Drawer -->
        <aside id="map-drawer" class="map-drawer closed">
          <div class="map-drawer-header">
            <h3 id="drawer-title">Entity Telemetry</h3>
            <button id="drawer-close" class="btn-icon" aria-label="Close">&times;</button>
          </div>
          <div id="drawer-content" class="map-drawer-body">
            <p class="empty">Click on any vessel, port, or zone to view telemetry details.</p>
          </div>
        </aside>
      </div>

      <!-- Trajectory Time Player HUD -->
      <footer class="map-playback-hud">
        <div class="playback-controls">
          <button id="playback-btn" class="btn-play">▶ Play Track</button>
          <span class="playback-speed-group">
            <button class="btn-speed active" data-speed="1">1x</button>
            <button class="btn-speed" data-speed="2">2x</button>
            <button class="btn-speed" data-speed="5">5x</button>
          </span>
        </div>
        <div class="playback-slider-wrap">
          <span class="playback-time-label">T-06h</span>
          <input type="range" id="playback-range" min="0" max="100" value="100" class="playback-slider">
          <span class="playback-time-label">Now (Live)</span>
        </div>
        <div class="playback-timestamp" id="playback-time-display">
          2026-11-21 12:45:00 UTC
        </div>
      </footer>
    </div>`;

  view._cleanup = () => {
    if (playbackTimer) {
      clearInterval(playbackTimer);
      playbackTimer = null;
    }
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
    // The other map layers remain useful when the local GeoServer session is unavailable.
  }

  // Initialize Leaflet Map
  mapInstance = L.map(mapEl, {
    center: [14.0, 111.0],
    zoom: 6,
    minZoom: 4,
    maxZoom: 18,
    zoomControl: false,
  });

  L.control.zoom({ position: "topright" }).addTo(mapInstance);

  // CartoDB Dark Matter tile layer
  L.tileLayer("https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png", {
    attribution: '&copy; <a href="https://carto.com/">CARTO</a> &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    subdomains: "abcd",
    maxZoom: 19,
  }).addTo(mapInstance);

  // Layer groups
  layers.vessels = L.layerGroup().addTo(mapInstance);
  layers.tracks = L.layerGroup().addTo(mapInstance);
  layers.facilities = L.layerGroup().addTo(mapInstance);
  layers.zones = L.layerGroup().addTo(mapInstance);
  layers.osm = L.layerGroup().addTo(mapInstance);
  layers.ontologyOsm = L.tileLayer.wms("/api/geoserver/wms", {
    layers: "foundry_osm:ontology_features",
    styles: "ontology_osm",
    format: "image/png",
    transparent: true,
    version: "1.1.1",
    srs: "EPSG:3857",
    minZoom: 9,
    maxZoom: 19,
    tileSize: 256,
    opacity: 0.82,
    updateWhenIdle: true,
    keepBuffer: 1,
  });
  if (localSessionReady && view.querySelector("#toggle-ontology-osm")?.checked) {
    layers.ontologyOsm.addTo(mapInstance);
  }
  updateGeoServerStatus(localSessionReady);

  // Fetch Features
  try {
    const geoData = await get("/api/admin/geospatial/features");
    currentFeatures = geoData.features || [];
    renderFeaturesOnMap(currentFeatures);
  } catch (err) {
    console.error("Failed to load geospatial features:", err);
  }

  const ontologyToggle = view.querySelector("#toggle-ontology-osm");
  if (ontologyToggle) ontologyToggle.disabled = !localSessionReady;
  setupEventListeners(view, localSessionReady);
}

function createVesselIcon(props) {
  const heading = props.heading_deg || 0;
  const isFlagship = props.name.includes("Flagship") || props.name.includes("CSB");
  const color = isFlagship ? "#38bdf8" : props.name.includes("KN") ? "#34d399" : "#60a5fa";

  const svg = `
    <svg width="34" height="34" viewBox="0 0 34 34" xmlns="http://www.w3.org/2000/svg">
      <circle cx="17" cy="17" r="14" fill="${color}" fill-opacity="0.18" stroke="${color}" stroke-width="1.5"/>
      <g transform="rotate(${heading} 17 17)">
        <polygon points="17,5 23,24 17,20 11,24" fill="${color}" stroke="#ffffff" stroke-width="1"/>
      </g>
    </svg>`;

  return L.divIcon({
    className: "custom-vessel-marker",
    html: svg,
    iconSize: [34, 34],
    iconAnchor: [17, 17],
    popupAnchor: [0, -16],
  });
}

function createFacilityIcon(category) {
  let iconGlyph = "⚓";
  let color = "#fbbf24";
  if (category === "base") {
    iconGlyph = "🛡️";
    color = "#f43f5e";
  } else if (category === "island") {
    iconGlyph = "🏝️";
    color = "#38bdf8";
  } else if (category === "osm") {
    iconGlyph = "📍";
    color = "#f87171";
  }

  const html = `
    <div class="facility-marker-pin" style="border-color:${color};">
      <span class="facility-icon">${iconGlyph}</span>
    </div>`;

  return L.divIcon({
    className: "custom-facility-marker",
    html: html,
    iconSize: [30, 30],
    iconAnchor: [15, 15],
    popupAnchor: [0, -15],
  });
}

function renderFeaturesOnMap(features) {
  layers.vessels.clearLayers();
  layers.tracks.clearLayers();
  layers.facilities.clearLayers();
  layers.zones.clearLayers();
  layers.osm.clearLayers();

  let vesselCount = 0;
  let facilityCount = 0;

  features.forEach((feature) => {
    const props = feature.properties || {};
    const geom = feature.geometry || {};

    if (props.category === "vessel" && geom.coordinates) {
      vesselCount++;
      const [lon, lat] = geom.coordinates;
      const marker = L.marker([lat, lon], { icon: createVesselIcon(props) });

      marker.bindPopup(`
        <div class="map-popup">
          <div class="map-popup-header">
            <strong>${esc(props.name)}</strong>
            ${badge("ok", props.status || "Active")}
          </div>
          <div class="map-popup-meta">
            <div>MMSI: <code>${esc(props.mmsi || "—")}</code> · Callsign: <code>${esc(props.callsign || "—")}</code></div>
            <div>Speed: <strong>${props.speed_knots} kts</strong> · Course: <strong>${props.heading_deg}°</strong></div>
            <div>Location: <span class="mono">${formatCoords(lat, lon)}</span></div>
            <div>Destination: <strong>${esc(props.destination || "Underway")}</strong></div>
          </div>
          <div class="map-popup-actions">
            <a href="#/intelligence?q=${encodeURIComponent(props.name)}" class="popup-btn">Open Entity 360°</a>
            <button class="popup-btn" onclick="window.selectForMerge('${esc(props.name)}')">Select for Merge</button>
          </div>
        </div>
      `);

      marker.on("click", () => openDrawer(feature));
      layers.vessels.addLayer(marker);

      // Trajectory track
      if (props.history && props.history.length > 1) {
        const latlngs = props.history.map((pt) => [pt[1], pt[0]]);
        const polyline = L.polyline(latlngs, {
          color: props.name.includes("Flagship") ? "#38bdf8" : "#60a5fa",
          weight: 2.5,
          opacity: 0.7,
          dashArray: "4, 6",
        });
        layers.tracks.addLayer(polyline);
      }
    } else if (["base", "port", "island", "osm"].includes(props.category) && geom.coordinates) {
      facilityCount++;
      const [lon, lat] = geom.coordinates;
      const marker = L.marker([lat, lon], { icon: createFacilityIcon(props.category) });

      marker.bindPopup(`
        <div class="map-popup">
          <div class="map-popup-header">
            <strong>${esc(props.name)}</strong>
            ${badge(props.category === "base" ? "error" : "info", props.category.toUpperCase())}
          </div>
          <div class="map-popup-meta">
            <div>Type: <strong>${esc(props.entity_type)}</strong></div>
            <div>Status: <strong>${esc(props.status || "Operational")}</strong></div>
            <div>Coordinates: <span class="mono">${formatCoords(lat, lon)}</span></div>
            ${props.coverage_radius_km ? `<div>Radar Coverage: <strong>${props.coverage_radius_km} km</strong></div>` : ""}
          </div>
          <div class="map-popup-actions">
            <a href="#/intelligence?q=${encodeURIComponent(props.name)}" class="popup-btn">Open Entity 360°</a>
          </div>
        </div>
      `);

      marker.on("click", () => openDrawer(feature));

      if (props.category === "osm") {
        layers.osm.addLayer(marker);
      } else {
        layers.facilities.addLayer(marker);
      }

      // Coverage circle
      if (props.coverage_radius_km) {
        const circle = L.circle([lat, lon], {
          radius: props.coverage_radius_km * 1000,
          color: props.category === "base" ? "#f43f5e" : "#fbbf24",
          weight: 1,
          opacity: 0.4,
          fillColor: props.category === "base" ? "#f43f5e" : "#fbbf24",
          fillOpacity: 0.05,
        });
        layers.facilities.addLayer(circle);
      }
    } else if (props.category === "boundary" && geom.coordinates) {
      const coords = geom.coordinates[0].map((pt) => [pt[1], pt[0]]);
      const polygon = L.polygon(coords, {
        color: props.stroke || "#0ea5e9",
        weight: 1.5,
        opacity: 0.8,
        fillColor: "#0ea5e9",
        fillOpacity: 0.04,
      });
      polygon.bindTooltip(props.name, { sticky: true });
      polygon.on("click", () => openDrawer(feature));
      layers.zones.addLayer(polygon);
    } else if (props.category === "corridor" && geom.coordinates) {
      const coords = geom.coordinates.map((pt) => [pt[1], pt[0]]);
      const line = L.polyline(coords, {
        color: props.stroke || "#f59e0b",
        weight: 3,
        opacity: 0.8,
        dashArray: "6, 8",
      });
      line.bindTooltip(props.name, { sticky: true });
      line.on("click", () => openDrawer(feature));
      layers.zones.addLayer(line);
    }
  });

  const vEl = document.getElementById("count-vessels");
  const fEl = document.getElementById("count-facilities");
  if (vEl) vEl.textContent = vesselCount;
  if (fEl) fEl.textContent = facilityCount;
}

function openDrawer(feature) {
  const drawer = document.getElementById("map-drawer");
  const title = document.getElementById("drawer-title");
  const content = document.getElementById("drawer-content");
  if (!drawer || !content) return;

  const props = feature.properties || {};
  const geom = feature.geometry || {};
  const coords = geom.coordinates;

  title.textContent = props.name || "Entity Telemetry";

  let bodyHtml = `
    <div class="drawer-section">
      <div class="row section-heading">
        <h4>General Information</h4>
        ${badge("ok", props.status || "Operational")}
      </div>
      <table class="data">
        <tbody>
          <tr><td>Name</td><td><strong>${esc(props.name)}</strong></td></tr>
          <tr><td>Type</td><td class="mono">${esc(props.entity_type || "Entity")}</td></tr>
          <tr><td>Category</td><td>${esc(props.category || "—")}</td></tr>
          ${coords ? `<tr><td>Coordinates</td><td class="mono">${formatCoords(coords[1], coords[0])}</td></tr>` : ""}
          ${props.mmsi ? `<tr><td>MMSI</td><td class="mono">${esc(props.mmsi)}</td></tr>` : ""}
          ${props.imo ? `<tr><td>IMO</td><td class="mono">${esc(props.imo)}</td></tr>` : ""}
          ${props.callsign ? `<tr><td>Callsign</td><td class="mono">${esc(props.callsign)}</td></tr>` : ""}
          ${props.speed_knots != null ? `<tr><td>Speed</td><td>${props.speed_knots} knots</td></tr>` : ""}
          ${props.heading_deg != null ? `<tr><td>Heading</td><td>${props.heading_deg}°</td></tr>` : ""}
          ${props.destination ? `<tr><td>Destination</td><td>${esc(props.destination)}</td></tr>` : ""}
          ${props.as_of ? `<tr><td>Last As-Of</td><td class="mono">${esc(props.as_of)}</td></tr>` : ""}
        </tbody>
      </table>
    </div>`;

  if (props.history && props.history.length) {
    bodyHtml += `
      <div class="drawer-section">
        <h4>Waypoint History (Trajectory)</h4>
        <div class="table-wrap">
          <table class="data">
            <thead><tr><th>Time</th><th>Lat, Lon</th><th>Speed</th></tr></thead>
            <tbody>
              ${props.history.map((pt) => `
                <tr>
                  <td class="mono">${esc(pt[2] ? pt[2].slice(11, 19) : "—")}</td>
                  <td class="mono">${formatCoords(pt[1], pt[0])}</td>
                  <td>${pt[3] != null ? `${pt[3]} kts` : "—"}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </div>`;
  }

  bodyHtml += `
    <div class="drawer-actions">
      <a href="#/intelligence?q=${encodeURIComponent(props.name)}" class="btn-primary" style="display:inline-block;text-align:center;text-decoration:none;">Open in Entity 360°</a>
      <a href="#/admin" class="btn-subtle" style="display:inline-block;text-align:center;text-decoration:none;">Go to Admin Portal</a>
    </div>`;

  content.innerHTML = bodyHtml;
  drawer.classList.remove("closed");
}

function closeDrawer() {
  const drawer = document.getElementById("map-drawer");
  if (drawer) drawer.classList.add("closed");
}

function setupEventListeners(view, localSessionReady) {
  // Drawer close button
  view.querySelector("#drawer-close")?.addEventListener("click", closeDrawer);

  // Layer toggles
  view.querySelector("#toggle-vessels")?.addEventListener("change", (e) => {
    if (e.target.checked) mapInstance.addLayer(layers.vessels);
    else mapInstance.removeLayer(layers.vessels);
  });

  view.querySelector("#toggle-facilities")?.addEventListener("change", (e) => {
    if (e.target.checked) mapInstance.addLayer(layers.facilities);
    else mapInstance.removeLayer(layers.facilities);
  });

  view.querySelector("#toggle-tracks")?.addEventListener("change", (e) => {
    if (e.target.checked) mapInstance.addLayer(layers.tracks);
    else mapInstance.removeLayer(layers.tracks);
  });

  view.querySelector("#toggle-zones")?.addEventListener("change", (e) => {
    if (e.target.checked) mapInstance.addLayer(layers.zones);
    else mapInstance.removeLayer(layers.zones);
  });

  view.querySelector("#toggle-osm")?.addEventListener("change", (e) => {
    if (e.target.checked) mapInstance.addLayer(layers.osm);
    else mapInstance.removeLayer(layers.osm);
  });

  view.querySelector("#toggle-ontology-osm")?.addEventListener("change", (e) => {
    if (e.target.checked && localSessionReady) mapInstance.addLayer(layers.ontologyOsm);
    else mapInstance.removeLayer(layers.ontologyOsm);
  });

  mapInstance.on("click", identifyOntologyFeature);

  // Reset View
  view.querySelector("#map-reset-view")?.addEventListener("click", () => {
    mapInstance.setView([14.0, 111.0], 6);
  });

  // Search input
  const searchInput = view.querySelector("#map-search");
  searchInput?.addEventListener("input", () => {
    const query = searchInput.value.trim().toLowerCase();
    if (!query) {
      renderFeaturesOnMap(currentFeatures);
      return;
    }
    const filtered = currentFeatures.filter((f) => {
      const p = f.properties || {};
      return (
        (p.name && p.name.toLowerCase().includes(query)) ||
        (p.mmsi && p.mmsi.toLowerCase().includes(query)) ||
        (p.category && p.category.toLowerCase().includes(query)) ||
        (p.status && p.status.toLowerCase().includes(query))
      );
    });
    renderFeaturesOnMap(filtered);
    if (filtered.length === 1 && filtered[0].geometry?.coordinates) {
      const c = filtered[0].geometry.coordinates;
      mapInstance.flyTo([c[1], c[0]], 10);
    }
  });

  // Trajectory Playback Controls
  const playBtn = view.querySelector("#playback-btn");
  const rangeInput = view.querySelector("#playback-range");
  const timeDisplay = view.querySelector("#playback-time-display");
  let speed = 1;
  let isPlaying = false;

  view.querySelectorAll(".btn-speed").forEach((btn) => {
    btn.addEventListener("click", () => {
      view.querySelectorAll(".btn-speed").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      speed = Number(btn.dataset.speed) || 1;
    });
  });

  function updatePlayback(value) {
    rangeInput.value = value;
    const hoursAgo = (100 - value) * 0.06; // 0 to 6 hours ago
    const now = new Date("2026-11-21T12:45:00Z");
    const frameTime = new Date(now.getTime() - hoursAgo * 3600 * 1000);
    timeDisplay.textContent = frameTime.toISOString().replace("T", " ").slice(0, 19) + " UTC";

    // Interpolate vessel positions based on range slider
    const ratio = value / 100;
    currentFeatures.forEach((f) => {
      if (f.properties?.category === "vessel" && f.properties.history) {
        const hist = f.properties.history;
        const indexFloat = ratio * (hist.length - 1);
        const idx = Math.min(Math.floor(indexFloat), hist.length - 2);
        const fraction = indexFloat - idx;
        const p1 = hist[idx];
        const p2 = hist[idx + 1] || p1;
        const lon = p1[0] + (p2[0] - p1[0]) * fraction;
        const lat = p1[1] + (p2[1] - p1[1]) * fraction;
        f.geometry.coordinates = [lon, lat];
      }
    });
    renderFeaturesOnMap(currentFeatures);
  }

  rangeInput?.addEventListener("input", (e) => {
    updatePlayback(Number(e.target.value));
  });

  playBtn?.addEventListener("click", () => {
    isPlaying = !isPlaying;
    if (isPlaying) {
      playBtn.textContent = "⏸ Pause";
      playBtn.classList.add("btn-playing");
      if (Number(rangeInput.value) >= 100) rangeInput.value = 0;
      playbackTimer = setInterval(() => {
        let val = Number(rangeInput.value) + speed;
        if (val >= 100) {
          val = 100;
          isPlaying = false;
          playBtn.textContent = "▶ Play Track";
          playBtn.classList.remove("btn-playing");
          clearInterval(playbackTimer);
          playbackTimer = null;
        }
        updatePlayback(val);
      }, 100);
    } else {
      playBtn.textContent = "▶ Play Track";
      playBtn.classList.remove("btn-playing");
      clearInterval(playbackTimer);
      playbackTimer = null;
    }
  });

  window.selectForMerge = (entityName) => {
    sessionStorage.setItem("foundry.admin.prefill_duplicate", entityName);
    location.hash = "#/admin";
  };
}

async function updateGeoServerStatus(sessionReady) {
  const status = document.getElementById("geoserver-status");
  if (!status) return;
  if (!sessionReady) {
    status.textContent = "(local session unavailable)";
    return;
  }
  status.textContent = "(checking GeoServer…)";
  try {
    const result = await get("/api/geoserver/status");
    status.textContent = result.available ? "(GeoServer online · zoom 9+)" : "(layer not published)";
  } catch {
    status.textContent = "(GeoServer offline · zoom 9+)";
  }
}

async function identifyOntologyFeature(event) {
  if (!mapInstance || !layers.ontologyOsm || !mapInstance.hasLayer(layers.ontologyOsm)) return;
  if (event.originalEvent?.target?.closest?.(".leaflet-interactive, .leaflet-marker-icon, .leaflet-popup")) {
    return;
  }
  if (mapInstance.getZoom() < 9) {
    showToast("Zoom to level 9 or closer to inspect OSM ontology features.");
    return;
  }

  const point = mapInstance.options.crs.project(event.latlng);
  const tileSpan = 40_075_016.68557849 / 2 ** mapInstance.getZoom();
  const halfTile = tileSpan / 2;
  const params = new URLSearchParams({
    service: "WMS",
    request: "GetFeatureInfo",
    version: "1.1.1",
    layers: "foundry_osm:ontology_features",
    query_layers: "foundry_osm:ontology_features",
    styles: "ontology_osm",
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
