/** Geospatial Operations Map: Next-level Leaflet 2D tactical GIS with multi-basemap switching,
 * marker clustering, thermal density heatmap, distance/bearing ruler, maritime range rings,
 * category filter pills, live telemetry polling, and entity provenance drawer.
 */
import { esc, get, badge, formatCoords, showToast } from "../api.js";

let mapInstance = null;
let playbackTimer = null;
let livePollTimer = null;
let currentFeatures = [];
let activeFilter = "all";
let clusterEnabled = true;
let heatmapEnabled = false;
let rulerMode = false;
let ringMode = false;
let rulerPoints = [];

let baseLayers = {};
let activeBaseKey = "dark";
let seamarkOverlay = null;
let heatLayer = null;

let layers = {
  cluster: null,
  raw: null,
  tracks: null,
  zones: null,
  tools: null,
};

const SECTOR_BOOKMARKS = [
  { id: "scs", label: "Full SCS", lat: 14.0, lon: 111.0, zoom: 6 },
  { id: "camranh", label: "Cam Ranh", lat: 11.998, lon: 109.219, zoom: 10 },
  { id: "danang", label: "Đà Nẵng", lat: 16.067, lon: 108.22, zoom: 10 },
  { id: "haiphong", label: "Hải Phòng", lat: 20.844, lon: 106.688, zoom: 10 },
  { id: "hoangsa", label: "Hoàng Sa", lat: 16.533, lon: 112.333, zoom: 8 },
  { id: "truongsa", label: "Trường Sa", lat: 8.644, lon: 111.918, zoom: 8 },
];

export async function renderMap(view) {
  cleanupMap();

  view.innerHTML = `
    <div class="map-view-container">
      <!-- Map Top HUD Bar -->
      <header class="map-hud-header">
        <div class="map-hud-title">
          <span class="live-indicator"><span class="pulse-dot green"></span> TACTICAL GIS</span>
          <strong>Maritime & Spatial Operations Center</strong>
          <span class="badge info" id="map-total-badge">0 features</span>
        </div>
        <div class="map-hud-filters">
          <input id="map-search" type="search" placeholder="Search entity, URI, source, type…" class="map-search-input">
          <div class="map-basemap-select-wrap">
            <select id="map-basemap-select" class="input-select" title="Switch Basemap">
              <option value="dark">🌑 Tactical Dark</option>
              <option value="satellite">🛰️ Satellite Imagery</option>
              <option value="nautical">⚓ Nautical + Seamarks</option>
              <option value="terrain">🏔️ Topo / Terrain</option>
            </select>
          </div>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-cluster" checked> Cluster</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-heatmap"> Heatmap</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-live-poll"> Auto-Poll</label>
          <button id="map-export-geojson" class="btn-subtle" title="Export GeoJSON">⬇ GeoJSON</button>
        </div>
      </header>

      <!-- Category Filter & Sector Bookmark Ribbon -->
      <div class="map-sub-ribbon">
        <div class="map-filter-pills" id="map-filter-pills">
          <button class="filter-pill active" data-filter="all">All (<span id="cnt-all">0</span>)</button>
          <button class="filter-pill" data-filter="vessel">🚢 Vessels (<span id="cnt-vessel">0</span>)</button>
          <button class="filter-pill" data-filter="aircraft">✈️ Aircraft (<span id="cnt-aircraft">0</span>)</button>
          <button class="filter-pill" data-filter="facility">⚓ Ports & Bases (<span id="cnt-facility">0</span>)</button>
          <button class="filter-pill conflict" data-filter="conflict">⚠️ Conflicts (<span id="cnt-conflict">0</span>)</button>
        </div>
        <div class="map-sector-bookmarks">
          <span class="bookmark-label">Sectors:</span>
          ${SECTOR_BOOKMARKS.map(
            (b) => `<button class="bookmark-btn" data-lat="${b.lat}" data-lon="${b.lon}" data-zoom="${b.zoom}">${esc(b.label)}</button>`
          ).join("")}
        </div>
      </div>

      <!-- Main Map & Floating Inspector Drawer -->
      <div class="map-canvas-wrapper">
        <div id="leaflet-map" class="leaflet-map-el"></div>

        <!-- Floating Left Tactical Toolbelt -->
        <div class="map-toolbelt">
          <button id="tool-ruler" class="toolbelt-btn" title="Measure Distance (NM / km) & Bearing">📏 <span>Ruler</span></button>
          <button id="tool-rings" class="toolbelt-btn" title="Project Maritime Range Rings (12/24/200 NM)">🎯 <span>Range Rings</span></button>
          <button id="tool-clear" class="toolbelt-btn" title="Clear Tactical Overlays">🧹 <span>Clear</span></button>
        </div>

        <!-- Floating Tool Readout Chip -->
        <div id="map-tool-readout" class="map-tool-readout hidden"></div>

        <!-- Bottom-Left Live Cursor Telemetry HUD -->
        <div class="map-telemetry-hud" id="map-cursor-hud">
          <span>LAT <strong id="hud-lat">14.0000°</strong></span>
          <span>LON <strong id="hud-lon">111.0000°</strong></span>
          <span>ZOOM <strong id="hud-zoom">6</strong></span>
        </div>

        <!-- Slide-in Entity Telemetry Drawer -->
        <aside id="map-drawer" class="map-drawer closed">
          <div class="map-drawer-header">
            <h3 id="drawer-title">Entity Telemetry</h3>
            <button id="drawer-close" class="btn-icon" aria-label="Close">&times;</button>
          </div>
          <div id="drawer-content" class="map-drawer-body">
            <p class="empty">Click on any marker or observation to inspect telemetry and provenance.</p>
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
          ${new Date().toISOString().replace("T", " ").slice(0, 19)} UTC
        </div>
      </footer>
    </div>`;

  view._cleanup = cleanupMap;

  const mapEl = view.querySelector("#leaflet-map");
  if (!mapEl || typeof L === "undefined") {
    if (mapEl) mapEl.innerHTML = `<p class="error-text" style="padding:24px;">Leaflet library failed to load.</p>`;
    return;
  }

  // Initialize Leaflet Map
  mapInstance = L.map(mapEl, {
    center: [14.0, 111.0],
    zoom: 6,
    minZoom: 3,
    maxZoom: 18,
    zoomControl: false,
  });

  L.control.zoom({ position: "topright" }).addTo(mapInstance);
  L.control.scale({ position: "bottomright", imperial: false, metric: true }).addTo(mapInstance);

  // Basemaps
  baseLayers = {
    dark: L.tileLayer("https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png", {
      attribution: "&copy; CARTO &copy; OpenStreetMap",
      subdomains: "abcd",
      maxZoom: 19,
    }),
    satellite: L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
      { attribution: "Tiles &copy; Esri", maxZoom: 18 }
    ),
    nautical: L.tileLayer("https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png", {
      attribution: "&copy; CARTO &copy; OpenSeaMap",
      subdomains: "abcd",
      maxZoom: 19,
    }),
    terrain: L.tileLayer("https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenTopoMap",
      maxZoom: 17,
    }),
  };

  seamarkOverlay = L.tileLayer("https://tiles.openseamap.org/seamark/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenSeaMap contributors",
    maxZoom: 18,
  });

  baseLayers.dark.addTo(mapInstance);
  activeBaseKey = "dark";

  // Layer groups
  if (typeof L.markerClusterGroup === "function") {
    layers.cluster = L.markerClusterGroup({
      showCoverageOnHover: false,
      maxClusterRadius: 48,
      spiderfyOnMaxZoom: true,
    });
  } else {
    layers.cluster = L.layerGroup();
  }
  layers.raw = L.layerGroup();
  layers.tracks = L.layerGroup().addTo(mapInstance);
  layers.zones = L.layerGroup().addTo(mapInstance);
  layers.tools = L.layerGroup().addTo(mapInstance);

  mapInstance.addLayer(clusterEnabled ? layers.cluster : layers.raw);

  await loadGeospatialData(view);
  setupEventListeners(view);
}

function cleanupMap() {
  if (playbackTimer) {
    clearInterval(playbackTimer);
    playbackTimer = null;
  }
  if (livePollTimer) {
    clearInterval(livePollTimer);
    livePollTimer = null;
  }
  rulerMode = false;
  ringMode = false;
  rulerPoints = [];
  heatLayer = null;
  if (mapInstance) {
    try {
      mapInstance.remove();
    } catch {
      // ignore
    }
    mapInstance = null;
  }
}

async function loadGeospatialData(view) {
  try {
    const geoData = await get("/api/admin/geospatial/features?limit=2000");
    currentFeatures = geoData.features || [];
    updateFilterCounts(currentFeatures);
    renderFeaturesOnMap(view);
    if (heatmapEnabled) {
      await refreshHeatmap();
    }
  } catch (err) {
    console.error("Failed to load geospatial features:", err);
    showToast(`Geospatial load error: ${err.message}`, "error");
  }
}

function classifyFeature(feature) {
  const props = feature.properties || {};
  const cat = (props.category || "").toLowerCase();
  const etype = (props.entity_type || "").toLowerCase();
  const name = (props.name || "").toLowerCase();

  if (cat === "vessel" || etype.includes("vessel") || etype.includes("ship") || name.includes("vessel") || name.includes("cutter") || name.includes("csb")) {
    return "vessel";
  }
  if (cat === "aircraft" || etype.includes("aircraft") || etype.includes("flight") || name.includes("aircraft")) {
    return "aircraft";
  }
  if (["base", "port", "island", "osm", "facility"].includes(cat) || etype.includes("facility") || etype.includes("port") || etype.includes("location") || etype.includes("osm")) {
    return "facility";
  }
  if (cat === "boundary" || cat === "corridor") {
    return "zone";
  }
  return "vessel";
}

function updateFilterCounts(features) {
  const counts = { all: 0, vessel: 0, aircraft: 0, facility: 0, conflict: 0 };
  features.forEach((f) => {
    counts.all++;
    const kind = classifyFeature(f);
    if (counts[kind] !== undefined) counts[kind]++;
    if (f.properties?.location_conflict) counts.conflict++;
  });
  Object.entries(counts).forEach(([k, v]) => {
    const el = document.getElementById(`cnt-${k}`);
    if (el) el.textContent = v;
  });
  const totalBadge = document.getElementById("map-total-badge");
  if (totalBadge) totalBadge.textContent = `${counts.all} features`;
}

function createMarkerIcon(kind, props) {
  const isConflict = Boolean(props.location_conflict);
  if (kind === "vessel") {
    const heading = props.heading_deg || 0;
    const color = isConflict ? "#f43f5e" : "#38bdf8";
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

  let glyph = "📍";
  let borderColor = "#fbbf24";
  if (kind === "aircraft") {
    glyph = "✈️";
    borderColor = "#a78bfa";
  } else if (props.category === "base") {
    glyph = "🛡️";
    borderColor = "#f43f5e";
  } else if (kind === "facility") {
    glyph = "⚓";
    borderColor = "#34d399";
  }
  if (isConflict) borderColor = "#f43f5e";

  return L.divIcon({
    className: "custom-facility-marker",
    html: `<div class="facility-marker-pin ${isConflict ? "conflict-pulse" : ""}" style="border-color:${borderColor};"><span class="facility-icon">${glyph}</span></div>`,
    iconSize: [30, 30],
    iconAnchor: [15, 15],
    popupAnchor: [0, -15],
  });
}

function renderFeaturesOnMap(view) {
  layers.cluster.clearLayers();
  layers.raw.clearLayers();
  layers.tracks.clearLayers();
  layers.zones.clearLayers();

  const query = (view.querySelector("#map-search")?.value || "").trim().toLowerCase();
  const targetLayer = clusterEnabled ? layers.cluster : layers.raw;

  const filtered = currentFeatures.filter((f) => {
    const p = f.properties || {};
    const kind = classifyFeature(f);
    if (activeFilter === "conflict" && !p.location_conflict) return false;
    if (activeFilter !== "all" && activeFilter !== "conflict" && kind !== activeFilter) return false;
    if (query) {
      const hay = [
        p.name,
        p.entity_id,
        p.entity_type,
        p.location_uri,
        ...(p.source_ids || []),
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  filtered.forEach((feature) => {
    const props = feature.properties || {};
    const geom = feature.geometry || {};
    const kind = classifyFeature(feature);

    if (geom.type === "Point" && Array.isArray(geom.coordinates)) {
      const [lon, lat] = geom.coordinates;
      const marker = L.marker([lat, lon], { icon: createMarkerIcon(kind, props) });
      const sourcesText = (props.source_ids || []).join(", ") || "—";
      const statusBadge = props.location_conflict
        ? badge("error", "CONFLICT")
        : badge("ok", props.status || "VERIFIED");

      marker.bindPopup(`
        <div class="map-popup">
          <div class="map-popup-header">
            <strong>${esc(props.name || props.entity_id)}</strong>
            ${statusBadge}
          </div>
          <div class="map-popup-meta">
            <div>Type: <strong>${esc(props.entity_type || "Entity")}</strong></div>
            <div>Coords: <span class="mono">${formatCoords(lat, lon)}</span></div>
            <div>Sources: <span class="mono">${esc(sourcesText)}</span></div>
            ${props.observed_at ? `<div>Observed: <span class="mono">${esc(props.observed_at.slice(0, 19))}</span></div>` : ""}
          </div>
          <div class="map-popup-actions">
            <a href="#/intelligence?q=${encodeURIComponent(props.name || props.entity_id)}" class="popup-btn">Entity 360°</a>
            <button class="popup-btn" onclick="window.selectForMerge('${esc(props.entity_id || props.name)}')">Merge Studio</button>
          </div>
        </div>
      `);

      marker.on("click", () => {
        if (ringMode) {
          drawMaritimeRings(lat, lon, props.name || "Target");
        } else {
          openDrawer(feature);
        }
      });

      targetLayer.addLayer(marker);

      if (props.history && props.history.length > 1) {
        const latlngs = props.history.map((pt) => [pt[1], pt[0]]);
        layers.tracks.addLayer(
          L.polyline(latlngs, {
            color: "#38bdf8",
            weight: 2,
            opacity: 0.7,
            dashArray: "4, 6",
          })
        );
      }
    } else if (props.category === "boundary" && geom.coordinates) {
      const coords = geom.coordinates[0].map((pt) => [pt[1], pt[0]]);
      const polygon = L.polygon(coords, {
        color: props.stroke || "#0ea5e9",
        weight: 1.5,
        opacity: 0.8,
        fillColor: "#0ea5e9",
        fillOpacity: 0.05,
      });
      polygon.bindTooltip(props.name || "Zone", { sticky: true });
      layers.zones.addLayer(polygon);
    } else if (props.category === "corridor" && geom.coordinates) {
      const coords = geom.coordinates.map((pt) => [pt[1], pt[0]]);
      const line = L.polyline(coords, {
        color: props.stroke || "#f59e0b",
        weight: 3,
        opacity: 0.8,
        dashArray: "6, 8",
      });
      line.bindTooltip(props.name || "Corridor", { sticky: true });
      layers.zones.addLayer(line);
    }
  });

  if (filtered.length === 1 && filtered[0].geometry?.coordinates && query) {
    const c = filtered[0].geometry.coordinates;
    mapInstance.flyTo([c[1], c[0]], 10);
  }
}

async function refreshHeatmap() {
  if (heatLayer && mapInstance.hasLayer(heatLayer)) {
    mapInstance.removeLayer(heatLayer);
  }
  if (!heatmapEnabled || typeof L.heatLayer !== "function") return;
  try {
    const data = await get("/api/admin/geospatial/heatmap?limit=2000");
    if (data.points && data.points.length) {
      heatLayer = L.heatLayer(data.points, {
        radius: 28,
        blur: 20,
        maxZoom: 12,
        gradient: { 0.2: "#0ea5e9", 0.5: "#34d399", 0.75: "#fbbf24", 1.0: "#f43f5e" },
      }).addTo(mapInstance);
    } else {
      showToast("No geospatial points available for heatmap", "info");
    }
  } catch (err) {
    showToast(`Heatmap failed: ${err.message}`, "error");
  }
}

function haversineKm(lat1, lon1, lat2, lon2) {
  const R = 6371.0;
  const dLat = ((lat2 - lat1) * Math.PI) / 180;
  const dLon = ((lon2 - lon1) * Math.PI) / 180;
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos((lat1 * Math.PI) / 180) * Math.cos((lat2 * Math.PI) / 180) * Math.sin(dLon / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function bearingDeg(lat1, lon1, lat2, lon2) {
  const y = Math.sin(((lon2 - lon1) * Math.PI) / 180) * Math.cos((lat2 * Math.PI) / 180);
  const x =
    Math.cos((lat1 * Math.PI) / 180) * Math.sin((lat2 * Math.PI) / 180) -
    Math.sin((lat1 * Math.PI) / 180) *
      Math.cos((lat2 * Math.PI) / 180) *
      Math.cos(((lon2 - lon1) * Math.PI) / 180);
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

function drawMaritimeRings(lat, lon, label) {
  const rings = [
    { nm: 12, color: "#38bdf8", title: "12 NM Territorial" },
    { nm: 24, color: "#fbbf24", title: "24 NM Contiguous" },
    { nm: 200, color: "#f43f5e", title: "200 NM EEZ" },
  ];
  rings.forEach((r) => {
    const meters = r.nm * 1852;
    L.circle([lat, lon], {
      radius: meters,
      color: r.color,
      weight: 1.4,
      dashArray: "5, 5",
      fillOpacity: 0.03,
    })
      .bindTooltip(`${label}: ${r.title}`, { sticky: true })
      .addTo(layers.tools);
  });
  L.circleMarker([lat, lon], { radius: 5, color: "#fff", fillColor: "#38bdf8", fillOpacity: 1 }).addTo(
    layers.tools
  );
  const readout = document.getElementById("map-tool-readout");
  if (readout) {
    readout.classList.remove("hidden");
    readout.innerHTML = `🎯 Projected 12 / 24 / 200 NM rings at <strong>${esc(label)}</strong> (${formatCoords(lat, lon)})`;
  }
}

async function openDrawer(feature) {
  const drawer = document.getElementById("map-drawer");
  const title = document.getElementById("drawer-title");
  const content = document.getElementById("drawer-content");
  if (!drawer || !content) return;

  const props = feature.properties || {};
  const geom = feature.geometry || {};
  const coords = geom.coordinates;

  title.textContent = props.name || props.entity_id || "Entity Telemetry";

  let bodyHtml = `
    <div class="drawer-section">
      <div class="row section-heading">
        <h4>Observation Telemetry</h4>
        ${props.location_conflict ? badge("error", "Location Conflict") : badge("ok", "Verified")}
      </div>
      <table class="data">
        <tbody>
          <tr><td>Name</td><td><strong>${esc(props.name || "—")}</strong></td></tr>
          <tr><td>Entity ID</td><td class="mono" style="font-size:11px;">${esc(props.entity_id || "—")}</td></tr>
          <tr><td>Type</td><td class="mono">${esc(props.entity_type || "Entity")}</td></tr>
          ${coords ? `<tr><td>Coordinates</td><td class="mono">${formatCoords(coords[1], coords[0])}</td></tr>` : ""}
          ${props.location_uri ? `<tr><td>Location URI</td><td class="mono" style="font-size:11px;">${esc(props.location_uri)}</td></tr>` : ""}
          ${props.observed_at ? `<tr><td>Observed At</td><td class="mono">${esc(props.observed_at)}</td></tr>` : ""}
          <tr><td>Sources</td><td class="mono">${esc((props.source_ids || []).join(", ") || "—")}</td></tr>
          <tr><td>Assertions</td><td class="mono">${(props.assertion_ids || []).length}</td></tr>
        </tbody>
      </table>
    </div>
    <div id="drawer-identity-box" class="drawer-section"></div>
    <div class="drawer-actions">
      <a href="#/intelligence?q=${encodeURIComponent(props.name || props.entity_id)}" class="btn-primary" style="display:inline-block;text-align:center;text-decoration:none;">Open Entity 360°</a>
      <a href="#/admin" class="btn-subtle" style="display:inline-block;text-align:center;text-decoration:none;">Admin Studio</a>
    </div>`;

  content.innerHTML = bodyHtml;
  drawer.classList.remove("closed");

  if (props.entity_id) {
    try {
      const res = await get(`/api/admin/geospatial/identity?entity_id=${encodeURIComponent(props.entity_id)}`);
      const box = document.getElementById("drawer-identity-box");
      if (box && res.identity) {
        box.innerHTML = `
          <h4>External Identity Metadata</h4>
          <pre class="crawl-output" style="max-height:140px;font-size:11px;">${esc(JSON.stringify(res.identity, null, 2))}</pre>`;
      }
    } catch {
      // Optional identity metadata; ignore if unavailable
    }
  }
}

function setupEventListeners(view) {
  view.querySelector("#drawer-close")?.addEventListener("click", () => {
    document.getElementById("map-drawer")?.classList.add("closed");
  });

  // Basemap Switcher
  view.querySelector("#map-basemap-select")?.addEventListener("change", (e) => {
    const next = e.target.value;
    if (baseLayers[activeBaseKey]) mapInstance.removeLayer(baseLayers[activeBaseKey]);
    if (mapInstance.hasLayer(seamarkOverlay)) mapInstance.removeLayer(seamarkOverlay);
    if (baseLayers[next]) baseLayers[next].addTo(mapInstance);
    if (next === "nautical") seamarkOverlay.addTo(mapInstance);
    activeBaseKey = next;
  });

  // Cluster Toggle
  view.querySelector("#toggle-cluster")?.addEventListener("change", (e) => {
    clusterEnabled = e.target.checked;
    if (clusterEnabled) {
      mapInstance.removeLayer(layers.raw);
      mapInstance.addLayer(layers.cluster);
    } else {
      mapInstance.removeLayer(layers.cluster);
      mapInstance.addLayer(layers.raw);
    }
    renderFeaturesOnMap(view);
  });

  // Heatmap Toggle
  view.querySelector("#toggle-heatmap")?.addEventListener("change", async (e) => {
    heatmapEnabled = e.target.checked;
    await refreshHeatmap();
  });

  // Live Auto-Poll Toggle
  view.querySelector("#toggle-live-poll")?.addEventListener("change", (e) => {
    if (livePollTimer) {
      clearInterval(livePollTimer);
      livePollTimer = null;
    }
    if (e.target.checked) {
      showToast("Live telemetry polling enabled (15s)", "ok");
      livePollTimer = setInterval(() => loadGeospatialData(view), 15000);
    }
  });

  // GeoJSON Export
  view.querySelector("#map-export-geojson")?.addEventListener("click", async () => {
    try {
      const data = await get("/api/admin/entities/export?format=geojson&limit=2000");
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/geo+json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `ontology-geospatial-${new Date().toISOString().slice(0, 10)}.geojson`;
      a.click();
      URL.revokeObjectURL(url);
      showToast(`Exported ${data.total} GeoJSON features`, "ok");
    } catch (err) {
      showToast(`Export failed: ${err.message}`, "error");
    }
  });

  // Filter Pills
  view.querySelectorAll(".filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      view.querySelectorAll(".filter-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      activeFilter = pill.dataset.filter || "all";
      renderFeaturesOnMap(view);
    });
  });

  // Sector Bookmarks
  view.querySelectorAll(".bookmark-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      mapInstance.flyTo(
        [Number(btn.dataset.lat), Number(btn.dataset.lon)],
        Number(btn.dataset.zoom),
        { duration: 0.9 }
      );
    });
  });

  // Search Input
  view.querySelector("#map-search")?.addEventListener("input", () => renderFeaturesOnMap(view));

  // Tactical Toolbelt
  const rulerBtn = view.querySelector("#tool-ruler");
  const ringsBtn = view.querySelector("#tool-rings");
  const clearBtn = view.querySelector("#tool-clear");
  const readout = view.querySelector("#map-tool-readout");

  rulerBtn?.addEventListener("click", () => {
    rulerMode = !rulerMode;
    ringMode = false;
    rulerBtn.classList.toggle("active", rulerMode);
    ringsBtn?.classList.remove("active");
    if (rulerMode) {
      rulerPoints = [];
      readout.classList.remove("hidden");
      readout.textContent = "📏 Click 2+ points on the map to measure distance (NM / km) & bearing";
    }
  });

  ringsBtn?.addEventListener("click", () => {
    ringMode = !ringMode;
    rulerMode = false;
    ringsBtn.classList.toggle("active", ringMode);
    rulerBtn?.classList.remove("active");
    if (ringMode) {
      readout.classList.remove("hidden");
      readout.textContent = "🎯 Click any marker or map location to project 12 / 24 / 200 NM range rings";
    }
  });

  clearBtn?.addEventListener("click", () => {
    layers.tools.clearLayers();
    rulerPoints = [];
    rulerMode = false;
    ringMode = false;
    rulerBtn?.classList.remove("active");
    ringsBtn?.classList.remove("active");
    readout?.classList.add("hidden");
  });

  mapInstance.on("click", (e) => {
    const { lat, lng } = e.latlng;
    if (ringMode) {
      drawMaritimeRings(lat, lng, "Selected Point");
      return;
    }
    if (!rulerMode) return;
    rulerPoints.push([lat, lng]);
    L.circleMarker([lat, lng], { radius: 4, color: "#fbbf24", fillColor: "#fbbf24", fillOpacity: 1 }).addTo(
      layers.tools
    );
    if (rulerPoints.length >= 2) {
      L.polyline(rulerPoints, { color: "#fbbf24", weight: 2.5, dashArray: "6, 4" }).addTo(layers.tools);
      let totalKm = 0;
      for (let i = 1; i < rulerPoints.length; i++) {
        totalKm += haversineKm(rulerPoints[i - 1][0], rulerPoints[i - 1][1], rulerPoints[i][0], rulerPoints[i][1]);
      }
      const totalNm = totalKm / 1.852;
      const last = rulerPoints[rulerPoints.length - 1];
      const prev = rulerPoints[rulerPoints.length - 2];
      const brg = bearingDeg(prev[0], prev[1], last[0], last[1]);
      readout.classList.remove("hidden");
      readout.innerHTML = `📏 Total: <strong>${totalNm.toFixed(1)} NM</strong> (${totalKm.toFixed(1)} km) · Bearing: <strong>${brg.toFixed(1)}°</strong>`;
    }
  });

  // Live Cursor Telemetry HUD
  mapInstance.on("mousemove", (e) => {
    const latEl = document.getElementById("hud-lat");
    const lonEl = document.getElementById("hud-lon");
    if (latEl) latEl.textContent = `${e.latlng.lat.toFixed(4)}°`;
    if (lonEl) lonEl.textContent = `${e.latlng.lng.toFixed(4)}°`;
  });
  mapInstance.on("zoomend", () => {
    const zoomEl = document.getElementById("hud-zoom");
    if (zoomEl) zoomEl.textContent = mapInstance.getZoom();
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
    if (!rangeInput) return;
    rangeInput.value = value;
    const hoursAgo = (100 - value) * 0.06;
    const frameTime = new Date(Date.now() - hoursAgo * 3600 * 1000);
    if (timeDisplay) {
      timeDisplay.textContent = frameTime.toISOString().replace("T", " ").slice(0, 19) + " UTC";
    }
  }

  rangeInput?.addEventListener("input", (e) => updatePlayback(Number(e.target.value)));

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
      }, 120);
    } else {
      playBtn.textContent = "▶ Play Track";
      playBtn.classList.remove("btn-playing");
      clearInterval(playbackTimer);
      playbackTimer = null;
    }
  });

  window.selectForMerge = (entityId) => {
    sessionStorage.setItem("foundry.admin.prefill_duplicate", entityId);
    location.hash = "#/admin";
  };
}
