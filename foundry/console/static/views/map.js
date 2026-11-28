/** Geospatial Operations Map v4: C4I Maritime & Spatial Command Center.
 * Integrates 10 Must-Have C4I Capabilities:
 * 1. COP & Command Posture / DEFCON Level Selector
 * 2. Tactical Annotation & Operational Graphics Drawing (Mission Sketching)
 * 3. Geofencing & Watchbox Intrusion Alert Engine
 * 4. CPA (Closest Point of Approach) & Intercept / ETA Calculator
 * 5. Multi-INT Fusion Feed (AIS / Radar / Geo-Fusion / IFF Alerts)
 * 6. IFF Threat Classification (Friendly / Neutral / Suspect / Hostile)
 * 7. C2 Tasking & Dispatch Orders (Intercept / Shadow / Recon / RTB)
 * 8. Radar Horizon / Line-of-Sight Coverage Gap Analyzer
 * 9. After-Action Review (AAR) & COP Briefing Export
 * 10. Link-16 Tactical Data Link Health & Watchdog Bar
 */
import { esc, get, badge, formatCoords, showToast } from "../api.js";
import {
  IFF_META,
  WATCHBOX_ZONES,
  loadIffMap,
  saveIffStatus,
  getEntityIff,
  loadC2Orders,
  createC2Order,
  updateC2OrderStatus,
  loadTacticalDrawings,
  saveTacticalDrawing,
  clearTacticalDrawings,
  haversineKm,
  bearingDeg,
  computeCpaAndIntercept,
  evaluateRadarHorizon,
  evaluateGeofencesAndInt,
  buildC4iBriefingMarkdown,
  renderAlertsHtml,
} from "./c4i_tools.js";

let mapInstance = null;
let playbackTimer = null;
let livePollTimer = null;
let clockTimer = null;
let simTimer = null;

let currentFeatures = [];
let iffMap = loadIffMap();
let activePosture = "ELEVATED";
let activeFilter = "all";
let activeIffFilter = "ALL";
let activeSitrepTab = "targets";

let clusterEnabled = true;
let heatmapEnabled = false;
let labelsEnabled = true;
let radarSweepEnabled = true;
let theaterEnabled = true;
let geofencesEnabled = true;
let graticuleEnabled = true;
let simEnabled = false;

let activeTool = null; // null | "ruler" | "rings" | "cpa" | "los" | "draw"
let rulerPoints = [];
let cpaTargets = [];
let drawPoints = [];

let baseLayers = {};
let activeBaseKey = "dark";
let seamarkOverlay = null;
let heatLayer = null;

let layers = {
  cluster: null,
  raw: null,
  vectors: null,
  theater: null,
  geofences: null,
  drawings: null,
  graticule: null,
  tools: null,
  reticle: null,
};

const SECTOR_BOOKMARKS = [
  { id: "scs", label: "Full SCS", lat: 14.0, lon: 111.0, zoom: 6 },
  { id: "camranh", label: "Cam Ranh", lat: 11.998, lon: 109.219, zoom: 10 },
  { id: "danang", label: "Đà Nẵng", lat: 16.067, lon: 108.22, zoom: 10 },
  { id: "haiphong", label: "Hải Phòng", lat: 20.844, lon: 106.688, zoom: 10 },
  { id: "hoangsa", label: "Hoàng Sa", lat: 16.533, lon: 112.333, zoom: 8 },
  { id: "truongsa", label: "Trường Sa", lat: 8.644, lon: 111.918, zoom: 8 },
];

const RADAR_STATIONS = [
  { name: "Radar Hải Phòng (North)", lat: 20.844, lon: 106.688, rangeKm: 240 },
  { name: "Radar Sơn Trà (Đà Nẵng)", lat: 16.115, lon: 108.277, rangeKm: 280 },
  { name: "Radar Cam Ranh (Central)", lat: 11.998, lon: 109.219, rangeKm: 320 },
  { name: "Radar Côn Đảo (South)", lat: 8.685, lon: 106.608, rangeKm: 240 },
  { name: "Radar Trường Sa Lớn", lat: 8.644, lon: 111.918, rangeKm: 260 },
];

const SHIPPING_LANES = [
  {
    name: "Main SCS SLOC (Singapore – Strait of Taiwan)",
    color: "#38bdf8",
    coords: [
      [1.3, 104.4],
      [4.5, 106.8],
      [8.5, 109.2],
      [12.5, 111.8],
      [17.0, 114.5],
      [21.8, 117.5],
      [24.2, 119.5],
    ],
  },
  {
    name: "Patrol Corridor: Cam Ranh ↔ Trường Sa",
    color: "#34d399",
    coords: [
      [11.998, 109.219],
      [10.4, 110.5],
      [8.644, 111.918],
    ],
  },
  {
    name: "Patrol Corridor: Đà Nẵng ↔ Hoàng Sa",
    color: "#a78bfa",
    coords: [
      [16.067, 108.22],
      [16.35, 110.3],
      [16.533, 112.333],
    ],
  },
  {
    name: "Tonkin Gulf Maritime Route",
    color: "#fbbf24",
    coords: [
      [20.844, 106.688],
      [19.5, 107.6],
      [17.5, 108.2],
      [16.067, 108.22],
    ],
  },
];

const EEZ_REFERENCE_POLYGONS = [
  {
    name: "Vietnam Continental Shelf & EEZ Reference Envelope",
    color: "#0ea5e9",
    coords: [
      [21.4, 107.9],
      [20.2, 108.2],
      [18.2, 108.6],
      [16.8, 111.8],
      [15.8, 113.2],
      [12.0, 114.5],
      [8.2, 113.8],
      [6.8, 109.5],
      [7.4, 105.0],
      [9.5, 103.2],
    ],
  },
];

export async function renderMap(view) {
  cleanupMap();

  view.innerHTML = `
    <div class="map-view-container theme-cyan posture-elevated" id="map-root">
      <!-- Map Top HUD Bar (C4I COP + Posture + Clock + Export) -->
      <header class="map-hud-header">
        <div class="map-hud-title">
          <span class="live-indicator"><span class="pulse-dot green"></span> C4I COP</span>
          <select id="c4i-posture-select" class="posture-select" title="Command Readiness Posture">
            <option value="PEACE">🟢 POSTURE: PEACE</option>
            <option value="ELEVATED" selected>🟡 POSTURE: ELEVATED</option>
            <option value="ALERT">🟠 POSTURE: HIGH ALERT</option>
            <option value="DEFCON-2">🔴 POSTURE: DEFCON-2</option>
          </select>
          <span class="badge info" id="map-total-badge">0 targets</span>
        </div>
        <div class="map-hud-filters">
          <div class="hud-clock" id="hud-clock">UTC --:--:-- | ICT --:--:--</div>
          <input id="map-search" type="search" placeholder="Search target, IFF, URI…" class="map-search-input">
          <select id="map-basemap-select" class="input-select" title="Switch Basemap">
            <option value="dark">🌑 Tactical Dark</option>
            <option value="satellite">🛰️ Satellite</option>
            <option value="nautical">⚓ Nautical + Seamarks</option>
            <option value="terrain">🏔️ Terrain</option>
          </select>
          <select id="map-theme-select" class="input-select" title="HUD Theme">
            <option value="theme-cyan">💠 Cyber Cyan</option>
            <option value="theme-emerald">🟢 Sonar Emerald</option>
            <option value="theme-amber">🟠 Amber Alert</option>
          </select>
          <button id="c4i-aar-export" class="btn-primary" title="Download C4I AAR & COP Briefing">📋 AAR Brief</button>
          <button id="map-export-geojson" class="btn-subtle" title="Export GeoJSON">⬇ GeoJSON</button>
        </div>
      </header>

      <!-- Category, IFF & Layer Ribbon -->
      <div class="map-sub-ribbon">
        <div class="map-filter-pills" id="map-filter-pills">
          <button class="filter-pill active" data-filter="all">All (<span id="cnt-all">0</span>)</button>
          <button class="filter-pill" data-filter="vessel">🚢 Vessels (<span id="cnt-vessel">0</span>)</button>
          <button class="filter-pill" data-filter="aircraft">✈️ Air (<span id="cnt-aircraft">0</span>)</button>
          <button class="filter-pill" data-filter="facility">⚓ Bases (<span id="cnt-facility">0</span>)</button>
          <button class="filter-pill conflict" data-filter="conflict">⚠️ Conflicts (<span id="cnt-conflict">0</span>)</button>
          <select id="c4i-iff-filter" class="input-select" style="padding:3px 8px;font-size:11px;" title="Filter by IFF">
            <option value="ALL">IFF: ALL</option>
            <option value="FRIENDLY">🔵 FRIENDLY</option>
            <option value="NEUTRAL">🟢 NEUTRAL</option>
            <option value="SUSPECT">🟡 SUSPECT</option>
            <option value="HOSTILE">🔴 HOSTILE</option>
          </select>
        </div>
        <div class="map-layer-pills">
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-theater" checked> Theater</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-geofences" checked> Geofences</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-radar" checked> Radar Sweep</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-graticule" checked> Grid</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-cluster" checked> Cluster</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-heatmap"> Heatmap</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-sim"> Live Motion</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-live-poll"> Auto-Poll</label>
        </div>
        <div class="map-sector-bookmarks">
          ${SECTOR_BOOKMARKS.map(
            (b) => `<button class="bookmark-btn" data-lat="${b.lat}" data-lon="${b.lon}" data-zoom="${b.zoom}">${esc(b.label)}</button>`
          ).join("")}
        </div>
      </div>

      <!-- Main Map & Floating C4I HUDs -->
      <div class="map-canvas-wrapper">
        <div id="leaflet-map" class="leaflet-map-el"></div>

        <!-- Animated Radar Sweep Overlay -->
        <div id="map-radar-overlay" class="map-radar-overlay">
          <div class="radar-ring r1"></div>
          <div class="radar-ring r2"></div>
          <div class="radar-ring r3"></div>
          <div class="radar-sweep-beam"></div>
        </div>

        <!-- Collapsible Left C4I SITREP / Multi-INT / C2 Orders Panel -->
        <aside id="map-sitrep-panel" class="map-sitrep-panel">
          <div class="sitrep-header">
            <span>📡 C4I COMMAND FEED</span>
            <button id="sitrep-toggle-btn" class="btn-icon" title="Collapse/Expand">◂</button>
          </div>
          <div class="sitrep-stats-bar">
            <div class="sitrep-stat"><small>ASSETS</small><strong id="sitrep-assets">0</strong></div>
            <div class="sitrep-stat"><small>ALERTS</small><strong id="sitrep-alerts" style="color:#fbbf24;">0</strong></div>
            <div class="sitrep-stat"><small>ORDERS</small><strong id="sitrep-orders" style="color:#34d399;">0</strong></div>
          </div>
          <div class="sitrep-tabs">
            <button class="sitrep-tab active" data-stab="targets">Targets</button>
            <button class="sitrep-tab" data-stab="alerts">Multi-INT</button>
            <button class="sitrep-tab" data-stab="orders">C2 Orders</button>
          </div>
          <div id="sitrep-list" class="sitrep-list">
            <p class="empty" style="padding:12px;">Loading targets…</p>
          </div>
        </aside>

        <!-- Floating C4I Tactical Toolbelt -->
        <div class="map-toolbelt" id="map-toolbelt">
          <button id="tool-ruler" class="toolbelt-btn" data-tool="ruler" title="Measure Distance (NM / km) & Bearing">📏 <span>Ruler</span></button>
          <button id="tool-rings" class="toolbelt-btn" data-tool="rings" title="Project Maritime Range Rings (12/24/200 NM)">🎯 <span>Rings</span></button>
          <button id="tool-cpa" class="toolbelt-btn" data-tool="cpa" title="CPA & Intercept Calculator (Click 2 targets)">📐 <span>CPA</span></button>
          <button id="tool-los" class="toolbelt-btn" data-tool="los" title="Radar Horizon / Coverage Gap Check">📡 <span>LOS</span></button>
          <button id="tool-draw" class="toolbelt-btn" data-tool="draw" title="Tactical Mission Sketch (Click points, double-click/Finish)">✏️ <span>Sketch</span></button>
          <button id="tool-clear" class="toolbelt-btn" title="Clear Tactical Overlays & Sketches">🧹 <span>Clear</span></button>
        </div>

        <!-- Floating Tool Readout Chip -->
        <div id="map-tool-readout" class="map-tool-readout hidden"></div>

        <!-- Bottom-Left Live Cursor + Link-16 Data Link Watchdog HUD -->
        <div class="map-telemetry-hud" id="map-cursor-hud">
          <span>LAT <strong id="hud-lat">14.0000°</strong></span>
          <span>LON <strong id="hud-lon">111.0000°</strong></span>
          <span>Z <strong id="hud-zoom">6</strong></span>
          <span class="datalink-pill" id="datalink-ping" title="Click to ping C4I Data Links">
            <span class="pulse-dot green"></span> LINK-16 <strong id="datalink-ms">14ms</strong>
          </span>
        </div>

        <!-- Slide-in Entity Telemetry + IFF + C2 Order Drawer -->
        <aside id="map-drawer" class="map-drawer closed">
          <div class="map-drawer-header">
            <h3 id="drawer-title">Target Telemetry</h3>
            <button id="drawer-close" class="btn-icon" aria-label="Close">&times;</button>
          </div>
          <div id="drawer-content" class="map-drawer-body">
            <p class="empty">Click on any target to lock reticle, classify IFF, or dispatch C2 orders.</p>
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
  startDualClock();

  const mapEl = view.querySelector("#leaflet-map");
  if (!mapEl || typeof L === "undefined") {
    if (mapEl) mapEl.innerHTML = `<p class="error-text" style="padding:24px;">Leaflet library failed to load.</p>`;
    return;
  }

  mapInstance = L.map(mapEl, {
    center: [14.0, 111.0],
    zoom: 6,
    minZoom: 3,
    maxZoom: 18,
    zoomControl: false,
  });

  L.control.zoom({ position: "topright" }).addTo(mapInstance);
  L.control.scale({ position: "bottomright", imperial: false, metric: true }).addTo(mapInstance);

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

  layers.cluster =
    typeof L.markerClusterGroup === "function"
      ? L.markerClusterGroup({
          showCoverageOnHover: false,
          maxClusterRadius: 45,
          spiderfyOnMaxZoom: true,
        })
      : L.layerGroup();
  layers.raw = L.layerGroup();
  layers.vectors = L.layerGroup().addTo(mapInstance);
  layers.theater = L.layerGroup().addTo(mapInstance);
  layers.geofences = L.layerGroup().addTo(mapInstance);
  layers.drawings = L.layerGroup().addTo(mapInstance);
  layers.graticule = L.layerGroup().addTo(mapInstance);
  layers.tools = L.layerGroup().addTo(mapInstance);
  layers.reticle = L.layerGroup().addTo(mapInstance);

  mapInstance.addLayer(clusterEnabled ? layers.cluster : layers.raw);

  renderStrategicTheater();
  renderGeofences();
  renderSavedDrawings();
  renderGraticule();

  await loadGeospatialData(view);
  setupEventListeners(view);
}

function startDualClock() {
  const update = () => {
    const el = document.getElementById("hud-clock");
    if (!el) return;
    const now = new Date();
    const utc = now.toISOString().slice(11, 19);
    const ict = new Date(now.getTime() + 7 * 3600 * 1000).toISOString().slice(11, 19);
    el.textContent = `UTC ${utc} | ICT ${ict}`;
  };
  update();
  clockTimer = setInterval(update, 1000);
}

function cleanupMap() {
  [playbackTimer, livePollTimer, clockTimer, simTimer].forEach((t) => {
    if (t) clearInterval(t);
  });
  playbackTimer = null;
  livePollTimer = null;
  clockTimer = null;
  simTimer = null;
  activeTool = null;
  simEnabled = false;
  rulerPoints = [];
  cpaTargets = [];
  drawPoints = [];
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

function renderStrategicTheater() {
  layers.theater.clearLayers();
  if (!theaterEnabled) return;

  EEZ_REFERENCE_POLYGONS.forEach((zone) => {
    L.polygon(zone.coords, {
      color: zone.color,
      weight: 1.4,
      opacity: 0.6,
      dashArray: "8, 6",
      fillColor: zone.color,
      fillOpacity: 0.03,
    })
      .bindTooltip(zone.name, { sticky: true })
      .addTo(layers.theater);
  });

  SHIPPING_LANES.forEach((lane) => {
    L.polyline(lane.coords, {
      color: lane.color,
      weight: 2,
      opacity: 0.6,
      dashArray: "6, 8",
    })
      .bindTooltip(lane.name, { sticky: true })
      .addTo(layers.theater);
  });

  RADAR_STATIONS.forEach((st) => {
    L.circle([st.lat, st.lon], {
      radius: st.rangeKm * 1000,
      color: "#34d399",
      weight: 1,
      opacity: 0.28,
      dashArray: "3, 5",
      fillColor: "#34d399",
      fillOpacity: 0.03,
      interactive: false,
    }).addTo(layers.theater);

    const icon = L.divIcon({
      className: "radar-station-marker",
      html: `<div class="radar-beacon"><span></span></div>`,
      iconSize: [18, 18],
      iconAnchor: [9, 9],
    });
    L.marker([st.lat, st.lon], { icon })
      .bindTooltip(`${st.name} · ${st.rangeKm} km coverage`)
      .addTo(layers.theater);
  });
}

function renderGeofences() {
  layers.geofences.clearLayers();
  if (!geofencesEnabled) return;
  WATCHBOX_ZONES.forEach((wb) => {
    const color = wb.severity === "CRITICAL" ? "#f43f5e" : wb.severity === "WARNING" ? "#fbbf24" : "#38bdf8";
    L.rectangle(wb.bounds, {
      color,
      weight: 1.5,
      dashArray: "5, 5",
      fillColor: color,
      fillOpacity: 0.05,
    })
      .bindTooltip(`🛡️ ${wb.name} [${wb.severity}]`, { sticky: true })
      .addTo(layers.geofences);
  });
}

function renderSavedDrawings() {
  layers.drawings.clearLayers();
  const list = loadTacticalDrawings();
  list.forEach((d) => {
    if (d.points && d.points.length >= 2) {
      L.polyline(d.points, { color: "#f472b6", weight: 2.5, dashArray: "4, 4" })
        .bindTooltip(`✏️ ${d.label || "Tactical Route"}`, { sticky: true })
        .addTo(layers.drawings);
      d.points.forEach((pt, idx) => {
        L.circleMarker(pt, { radius: 4, color: "#f472b6", fillColor: "#f472b6", fillOpacity: 1 })
          .bindTooltip(`WP-${idx + 1}`)
          .addTo(layers.drawings);
      });
    }
  });
}

function renderGraticule() {
  layers.graticule.clearLayers();
  if (!graticuleEnabled || !mapInstance) return;

  const zoom = mapInstance.getZoom();
  const step = zoom >= 9 ? 1 : zoom >= 7 ? 2 : 5;
  const bounds = mapInstance.getBounds();
  const south = Math.max(-85, Math.floor(bounds.getSouth() / step) * step - step);
  const north = Math.min(85, Math.ceil(bounds.getNorth() / step) * step + step);
  const west = Math.max(-180, Math.floor(bounds.getWest() / step) * step - step);
  const east = Math.min(180, Math.ceil(bounds.getEast() / step) * step + step);

  for (let lat = south; lat <= north; lat += step) {
    L.polyline([[lat, west], [lat, east]], { color: "#38bdf8", weight: 0.6, opacity: 0.14, interactive: false }).addTo(layers.graticule);
  }
  for (let lon = west; lon <= east; lon += step) {
    L.polyline([[south, lon], [north, lon]], { color: "#38bdf8", weight: 0.6, opacity: 0.14, interactive: false }).addTo(layers.graticule);
  }
}

async function loadGeospatialData(view) {
  try {
    const geoData = await get("/api/admin/geospatial/features?limit=2000");
    currentFeatures = (geoData.features || []).map((f, idx) => {
      const props = f.properties || {};
      if (props._heading === undefined) props._heading = props.heading_deg ?? ((idx * 47 + 25) % 360);
      if (props._speed === undefined) props._speed = props.speed_knots ?? (10 + (idx % 12));
      return f;
    });
    updateFilterCounts(currentFeatures);
    renderFeaturesOnMap(view);
    if (heatmapEnabled) await refreshHeatmap();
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

  if (
    cat === "vessel" ||
    etype.includes("vessel") ||
    etype.includes("ship") ||
    name.includes("vessel") ||
    name.includes("cutter") ||
    name.includes("csb")
  ) {
    return "vessel";
  }
  if (cat === "aircraft" || etype.includes("aircraft") || etype.includes("flight") || name.includes("aircraft")) {
    return "aircraft";
  }
  if (
    ["base", "port", "island", "osm", "facility"].includes(cat) ||
    etype.includes("facility") ||
    etype.includes("port") ||
    etype.includes("location") ||
    etype.includes("osm")
  ) {
    return "facility";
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
  if (totalBadge) totalBadge.textContent = `${counts.all} targets`;

  const alerts = evaluateGeofencesAndInt(features, iffMap);
  const orders = loadC2Orders();
  const aEl = document.getElementById("sitrep-assets");
  const alEl = document.getElementById("sitrep-alerts");
  const oEl = document.getElementById("sitrep-orders");
  if (aEl) aEl.textContent = counts.all;
  if (alEl) alEl.textContent = alerts.length;
  if (oEl) oEl.textContent = orders.length;
}

function createMarkerIcon(kind, props, iff) {
  const isConflict = Boolean(props.location_conflict);
  const heading = props._heading ?? 0;
  const iffColor = IFF_META[iff]?.color || "#38bdf8";

  if (kind === "vessel") {
    const svg = `
      <svg width="36" height="36" viewBox="0 0 36 36" xmlns="http://www.w3.org/2000/svg">
        <circle cx="18" cy="18" r="14" fill="${iffColor}" fill-opacity="0.16" stroke="${iffColor}" stroke-width="1.4" stroke-dasharray="3 2"/>
        <g transform="rotate(${heading} 18 18)">
          <polygon points="18,4 24,25 18,21 12,25" fill="${iffColor}" stroke="#ffffff" stroke-width="1.1"/>
        </g>
      </svg>`;
    return L.divIcon({
      className: `custom-vessel-marker ${isConflict || iff === "HOSTILE" ? "conflict-pulse" : ""}`,
      html: svg,
      iconSize: [36, 36],
      iconAnchor: [18, 18],
      popupAnchor: [0, -16],
    });
  }

  if (kind === "aircraft") {
    const svg = `
      <svg width="36" height="36" viewBox="0 0 36 36" xmlns="http://www.w3.org/2000/svg">
        <circle cx="18" cy="18" r="14" fill="${iffColor}" fill-opacity="0.14" stroke="${iffColor}" stroke-width="1.2"/>
        <g transform="rotate(${heading} 18 18)">
          <path d="M18 5 L20.5 14 L29 19 L29 21.5 L20.5 19 L20.5 26 L23.5 28.5 L23.5 30 L18 28.5 L12.5 30 L12.5 28.5 L15.5 26 L15.5 19 L7 21.5 L7 19 L15.5 14 Z" fill="${iffColor}" stroke="#fff" stroke-width="0.8"/>
        </g>
      </svg>`;
    return L.divIcon({
      className: `custom-vessel-marker ${iff === "HOSTILE" ? "conflict-pulse" : ""}`,
      html: svg,
      iconSize: [36, 36],
      iconAnchor: [18, 18],
      popupAnchor: [0, -16],
    });
  }

  const glyph = props.category === "base" ? "🛡️" : "⚓";
  return L.divIcon({
    className: "custom-facility-marker",
    html: `<div class="facility-marker-pin ${isConflict ? "conflict-pulse" : ""}" style="border-color:${iffColor};"><span class="facility-icon">${glyph}</span></div>`,
    iconSize: [30, 30],
    iconAnchor: [15, 15],
    popupAnchor: [0, -15],
  });
}

function lockTargetReticle(lat, lon) {
  layers.reticle.clearLayers();
  const reticleIcon = L.divIcon({
    className: "target-lock-reticle",
    html: `<div class="reticle-box"><span></span><span></span><span></span><span></span></div>`,
    iconSize: [52, 52],
    iconAnchor: [26, 26],
  });
  L.marker([lat, lon], { icon: reticleIcon, interactive: false }).addTo(layers.reticle);
}

function renderSitrepSidebar(filtered) {
  const sitrepList = document.getElementById("sitrep-list");
  if (!sitrepList) return;

  if (activeSitrepTab === "alerts") {
    const alerts = evaluateGeofencesAndInt(currentFeatures, iffMap);
    sitrepList.innerHTML = renderAlertsHtml(alerts);
    sitrepList.querySelectorAll(".c4i-alert-row").forEach((row) => {
      row.addEventListener("click", () => {
        const lat = Number(row.dataset.lat);
        const lon = Number(row.dataset.lon);
        if (!Number.isNaN(lat) && !Number.isNaN(lon)) {
          mapInstance.flyTo([lat, lon], 9, { duration: 0.7 });
          lockTargetReticle(lat, lon);
        }
      });
    });
    return;
  }

  if (activeSitrepTab === "orders") {
    const orders = loadC2Orders();
    if (!orders.length) {
      sitrepList.innerHTML = `<p class="empty" style="padding:12px;">No C2 orders issued yet. Select a target on the map to dispatch an order.</p>`;
      return;
    }
    sitrepList.innerHTML = orders
      .map(
        (o) => `
      <div class="c4i-order-card">
        <div class="c4i-alert-top">
          <strong class="mono">${esc(o.id)}</strong>
          <span class="badge ${o.status === "COMPLETED" ? "ok" : o.status === "EN ROUTE" ? "warn" : "info"}">${esc(o.status)}</span>
        </div>
        <div style="font-size:12px;margin:4px 0;"><strong>${esc(o.orderType)}</strong> → ${esc(o.targetName)}</div>
        <div style="font-size:10px;color:var(--muted);margin-bottom:6px;">Priority: ${esc(o.priority)} · ${esc(o.issuedAt.slice(11, 19))}Z</div>
        <div class="row" style="gap:4px;">
          <button class="btn-subtle c2-step-btn" data-id="${esc(o.id)}" data-status="EN ROUTE" style="padding:2px 6px;font-size:10px;">En Route</button>
          <button class="btn-subtle c2-step-btn" data-id="${esc(o.id)}" data-status="COMPLETED" style="padding:2px 6px;font-size:10px;">Complete</button>
        </div>
      </div>`
      )
      .join("");
    sitrepList.querySelectorAll(".c2-step-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        updateC2OrderStatus(btn.dataset.id, btn.dataset.status);
        renderSitrepSidebar(filtered);
        showToast(`Order ${btn.dataset.id} → ${btn.dataset.status}`, "ok");
      });
    });
    return;
  }

  // Targets tab
  if (!filtered.length) {
    sitrepList.innerHTML = `<p class="empty" style="padding:12px;">No targets match filter.</p>`;
    return;
  }
  sitrepList.innerHTML = filtered
    .slice(0, 80)
    .map((f, idx) => {
      const p = f.properties || {};
      const coords = f.geometry?.coordinates || [0, 0];
      const kind = classifyFeature(f);
      const iff = getEntityIff(f, iffMap);
      const icon = kind === "aircraft" ? "✈️" : kind === "facility" ? "⚓" : "🚢";
      return `
        <div class="sitrep-item ${p.location_conflict || iff === "HOSTILE" ? "is-conflict" : ""}" data-idx="${idx}">
          <div class="sitrep-item-top">
            <span>${icon} <strong>${esc(p.name || p.entity_id)}</strong></span>
            <span class="iff-pill iff-${iff.toLowerCase()}">${IFF_META[iff].code}</span>
          </div>
          <div class="sitrep-item-meta">
            <span>${formatCoords(coords[1], coords[0])}</span>
            <span>HDG ${Math.round(p._heading ?? 0)}° · ${p._speed ?? 12} kt</span>
          </div>
        </div>`;
    })
    .join("");

  sitrepList.querySelectorAll(".sitrep-item").forEach((el) => {
    el.addEventListener("click", () => {
      const feat = filtered[Number(el.dataset.idx)];
      if (!feat?.geometry?.coordinates) return;
      const [lon, lat] = feat.geometry.coordinates;
      mapInstance.flyTo([lat, lon], Math.max(mapInstance.getZoom(), 9), { duration: 0.8 });
      lockTargetReticle(lat, lon);
      openDrawer(feat);
    });
  });
}

function renderFeaturesOnMap(view) {
  layers.cluster.clearLayers();
  layers.raw.clearLayers();
  layers.vectors.clearLayers();

  const query = (view.querySelector("#map-search")?.value || "").trim().toLowerCase();
  const targetLayer = clusterEnabled ? layers.cluster : layers.raw;

  const filtered = currentFeatures.filter((f) => {
    const p = f.properties || {};
    const kind = classifyFeature(f);
    const iff = getEntityIff(f, iffMap);
    if (activeFilter === "conflict" && !p.location_conflict) return false;
    if (activeFilter !== "all" && activeFilter !== "conflict" && kind !== activeFilter) return false;
    if (activeIffFilter !== "ALL" && iff !== activeIffFilter) return false;
    if (query) {
      const hay = [p.name, p.entity_id, p.entity_type, p.location_uri, iff, ...(p.source_ids || [])]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  renderSitrepSidebar(filtered);

  filtered.forEach((feature) => {
    const props = feature.properties || {};
    const geom = feature.geometry || {};
    const kind = classifyFeature(feature);
    const iff = getEntityIff(feature, iffMap);
    if (geom.type !== "Point" || !Array.isArray(geom.coordinates)) return;

    const [lon, lat] = geom.coordinates;
    const marker = L.marker([lat, lon], { icon: createMarkerIcon(kind, props, iff) });
    if (labelsEnabled) {
      marker.bindTooltip(`[${IFF_META[iff].code}] ${esc(props.name || props.entity_id)}`, {
        permanent: false,
        direction: "top",
        offset: [0, -14],
        className: "tactical-tooltip",
      });
    }

    marker.on("click", () => {
      if (activeTool === "rings") {
        drawMaritimeRings(lat, lon, props.name || "Target");
      } else if (activeTool === "los") {
        showRadarHorizonReadout(lat, lon, props.name || "Target");
      } else if (activeTool === "cpa") {
        handleCpaSelection(feature);
      } else {
        lockTargetReticle(lat, lon);
        openDrawer(feature, view);
      }
    });

    targetLayer.addLayer(marker);

    if (kind === "vessel" || kind === "aircraft") {
      const hdgRad = ((props._heading ?? 0) * Math.PI) / 180;
      const vecLen = kind === "aircraft" ? 0.55 : 0.28;
      const tipLat = lat + vecLen * Math.cos(hdgRad);
      const tipLon = lon + vecLen * Math.sin(hdgRad);
      L.polyline([[lat, lon], [tipLat, tipLon]], {
        color: IFF_META[iff].color,
        weight: 1.6,
        opacity: 0.75,
        dashArray: "3, 4",
        interactive: false,
      }).addTo(layers.vectors);
    }
  });
}

function handleCpaSelection(feature) {
  cpaTargets.push(feature);
  const readout = document.getElementById("map-tool-readout");
  if (cpaTargets.length === 1) {
    if (readout) {
      readout.classList.remove("hidden");
      readout.innerHTML = `📐 Target 1 locked: <strong>${esc(feature.properties?.name || "Target 1")}</strong>. Click Target 2 to compute CPA & Intercept.`;
    }
    return;
  }
  const [f1, f2] = cpaTargets.slice(-2);
  cpaTargets = [];
  const res = computeCpaAndIntercept(f1, f2);
  const [lon1, lat1] = f1.geometry.coordinates;
  const [lon2, lat2] = f2.geometry.coordinates;
  L.polyline([[lat1, lon1], [lat2, lon2]], { color: "#fbbf24", weight: 2.5, dashArray: "6, 4" }).addTo(layers.tools);
  if (readout) {
    readout.classList.remove("hidden");
    readout.innerHTML = `📐 <strong>${esc(res.name1)} → ${esc(res.name2)}</strong>: Dist <strong>${res.distNm.toFixed(1)} NM</strong> · Brg <strong>${res.bearing.toFixed(0)}°</strong> · CPA <strong>${res.cpaNm.toFixed(1)} NM</strong> in <strong>${res.tcpaMin.toFixed(0)}m</strong> · Intercept ETA <strong>${res.interceptEtaHrs.toFixed(1)}h</strong>`;
  }
}

function showRadarHorizonReadout(lat, lon, label) {
  const res = evaluateRadarHorizon(lat, lon, RADAR_STATIONS);
  L.circleMarker([lat, lon], {
    radius: 7,
    color: res.covered ? "#34d399" : "#f43f5e",
    fillColor: res.covered ? "#34d399" : "#f43f5e",
    fillOpacity: 0.5,
  }).addTo(layers.tools);
  const readout = document.getElementById("map-tool-readout");
  if (readout) {
    readout.classList.remove("hidden");
    readout.innerHTML = res.covered
      ? `📡 <strong>${esc(label)}</strong>: <span style="color:#34d399;">IN RADAR COVERAGE</span> (${res.covering.length} station(s), nearest ${esc(res.nearestName)} at ${res.nearestKm.toFixed(0)} km)`
      : `📡 <strong>${esc(label)}</strong>: <span style="color:#f43f5e;">RADAR BLIND SPOT</span> (nearest ${esc(res.nearestName)} is ${res.nearestKm.toFixed(0)} km away)`;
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
        radius: 30,
        blur: 22,
        maxZoom: 12,
        gradient: { 0.2: "#0ea5e9", 0.5: "#34d399", 0.75: "#fbbf24", 1.0: "#f43f5e" },
      }).addTo(mapInstance);
    }
  } catch (err) {
    showToast(`Heatmap failed: ${err.message}`, "error");
  }
}

function drawMaritimeRings(lat, lon, label) {
  const rings = [
    { nm: 12, color: "#38bdf8", title: "12 NM Territorial" },
    { nm: 24, color: "#fbbf24", title: "24 NM Contiguous" },
    { nm: 200, color: "#f43f5e", title: "200 NM EEZ" },
  ];
  rings.forEach((r) => {
    L.circle([lat, lon], { radius: r.nm * 1852, color: r.color, weight: 1.5, dashArray: "5, 5", fillOpacity: 0.03 })
      .bindTooltip(`${label}: ${r.title}`, { sticky: true })
      .addTo(layers.tools);
  });
  const readout = document.getElementById("map-tool-readout");
  if (readout) {
    readout.classList.remove("hidden");
    readout.innerHTML = `🎯 Projected 12 / 24 / 200 NM rings at <strong>${esc(label)}</strong> (${formatCoords(lat, lon)})`;
  }
}

async function openDrawer(feature, view) {
  const drawer = document.getElementById("map-drawer");
  const title = document.getElementById("drawer-title");
  const content = document.getElementById("drawer-content");
  if (!drawer || !content) return;

  const props = feature.properties || {};
  const coords = feature.geometry?.coordinates;
  const entityKey = props.entity_id || props.name;
  const currentIff = getEntityIff(feature, iffMap);
  title.textContent = props.name || entityKey || "Target Telemetry";

  const los = coords ? evaluateRadarHorizon(coords[1], coords[0], RADAR_STATIONS) : null;

  content.innerHTML = `
    <div class="drawer-section">
      <div class="row section-heading">
        <h4>IFF &amp; Radar Status</h4>
        <span class="iff-pill iff-${currentIff.toLowerCase()}">${currentIff}</span>
      </div>
      <div class="iff-selector-row">
        ${Object.keys(IFF_META)
          .map(
            (k) => `<button class="iff-btn ${currentIff === k ? "active" : ""}" data-iff="${k}">${IFF_META[k].code}</button>`
          )
          .join("")}
      </div>
      ${
        los
          ? `<div style="margin-top:8px;font-size:11px;">Radar LOS: ${
              los.covered
                ? `<span class="badge ok">COVERED (${esc(los.nearestName)})</span>`
                : `<span class="badge error">BLIND SPOT (${los.nearestKm.toFixed(0)} km)</span>`
            }</div>`
          : ""
      }
    </div>

    <div class="drawer-section">
      <h4>Target Telemetry</h4>
      <table class="data">
        <tbody>
          <tr><td>Name</td><td><strong>${esc(props.name || "—")}</strong></td></tr>
          <tr><td>Type</td><td class="mono">${esc(props.entity_type || "Entity")}</td></tr>
          ${coords ? `<tr><td>Coords</td><td class="mono">${formatCoords(coords[1], coords[0])}</td></tr>` : ""}
          <tr><td>Course/Spd</td><td class="mono">${Math.round(props._heading ?? 0)}° · ${props._speed ?? 12} kts</td></tr>
          <tr><td>Sources</td><td class="mono">${esc((props.source_ids || []).join(", ") || "—")}</td></tr>
        </tbody>
      </table>
    </div>

    <div class="drawer-section">
      <h4>Dispatch C2 Tasking Order</h4>
      <div class="c2-order-form">
        <select id="c2-order-type" class="input-select" style="width:100%;margin-bottom:6px;">
          <option value="INTERCEPT">⚡ INTERCEPT TARGET</option>
          <option value="SHADOW / ESCORT">👁️ SHADOW / ESCORT</option>
          <option value="RECONNAISSANCE">📡 RECONNAISSANCE</option>
          <option value="RETURN TO BASE">⚓ RETURN TO BASE (RTB)</option>
        </select>
        <select id="c2-order-priority" class="input-select" style="width:100%;margin-bottom:6px;">
          <option value="FLASH">🔴 FLASH</option>
          <option value="IMMEDIATE">🟠 IMMEDIATE</option>
          <option value="ROUTINE">🔵 ROUTINE</option>
        </select>
        <button id="c2-dispatch-btn" class="btn-primary" style="width:100%;">Dispatch C2 Order</button>
      </div>
    </div>

    <div id="drawer-identity-box" class="drawer-section"></div>
    <div class="drawer-actions">
      <a href="#/intelligence?q=${encodeURIComponent(props.name || entityKey)}" class="btn-subtle" style="display:inline-block;text-align:center;text-decoration:none;">Entity 360°</a>
      <a href="#/admin" class="btn-subtle" style="display:inline-block;text-align:center;text-decoration:none;">Admin Studio</a>
    </div>`;

  content.querySelectorAll(".iff-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      iffMap = saveIffStatus(entityKey, btn.dataset.iff);
      updateFilterCounts(currentFeatures);
      renderFeaturesOnMap(view || document.getElementById("view"));
      openDrawer(feature, view);
      showToast(`IFF updated: ${props.name || entityKey} → ${btn.dataset.iff}`, "ok");
    });
  });

  content.querySelector("#c2-dispatch-btn")?.addEventListener("click", () => {
    const orderType = content.querySelector("#c2-order-type").value;
    const priority = content.querySelector("#c2-order-priority").value;
    const order = createC2Order({
      targetId: entityKey,
      targetName: props.name || entityKey,
      orderType,
      priority,
    });
    updateFilterCounts(currentFeatures);
    renderSitrepSidebar(currentFeatures);
    showToast(`C2 Order ${order.id} dispatched (${orderType})`, "ok");
  });

  drawer.classList.remove("closed");

  if (props.entity_id) {
    try {
      const res = await get(`/api/admin/geospatial/identity?entity_id=${encodeURIComponent(props.entity_id)}`);
      const box = document.getElementById("drawer-identity-box");
      if (box && res.identity) {
        box.innerHTML = `<h4>External Identity</h4><pre class="crawl-output" style="max-height:110px;font-size:11px;">${esc(JSON.stringify(res.identity, null, 2))}</pre>`;
      }
    } catch {
      // ignore
    }
  }
}

function setupEventListeners(view) {
  view.querySelector("#drawer-close")?.addEventListener("click", () => {
    document.getElementById("map-drawer")?.classList.add("closed");
    layers.reticle.clearLayers();
  });

  const sitrepPanel = view.querySelector("#map-sitrep-panel");
  const sitrepBtn = view.querySelector("#sitrep-toggle-btn");
  sitrepBtn?.addEventListener("click", () => {
    sitrepPanel?.classList.toggle("collapsed");
    sitrepBtn.textContent = sitrepPanel?.classList.contains("collapsed") ? "▸" : "◂";
  });

  view.querySelectorAll(".sitrep-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      view.querySelectorAll(".sitrep-tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      activeSitrepTab = tab.dataset.stab;
      renderFeaturesOnMap(view);
    });
  });

  view.querySelector("#c4i-posture-select")?.addEventListener("change", (e) => {
    activePosture = e.target.value;
    const root = view.querySelector("#map-root");
    root?.classList.remove("posture-peace", "posture-elevated", "posture-alert", "posture-defcon-2");
    root?.classList.add(`posture-${activePosture.toLowerCase()}`);
    showToast(`Command Posture changed to ${activePosture}`, activePosture === "DEFCON-2" ? "error" : "ok");
  });

  view.querySelector("#c4i-iff-filter")?.addEventListener("change", (e) => {
    activeIffFilter = e.target.value;
    renderFeaturesOnMap(view);
  });

  view.querySelector("#map-theme-select")?.addEventListener("change", (e) => {
    const root = view.querySelector("#map-root");
    if (!root) return;
    root.classList.remove("theme-cyan", "theme-emerald", "theme-amber");
    root.classList.add(e.target.value);
  });

  view.querySelector("#map-basemap-select")?.addEventListener("change", (e) => {
    const next = e.target.value;
    if (baseLayers[activeBaseKey]) mapInstance.removeLayer(baseLayers[activeBaseKey]);
    if (mapInstance.hasLayer(seamarkOverlay)) mapInstance.removeLayer(seamarkOverlay);
    if (baseLayers[next]) baseLayers[next].addTo(mapInstance);
    if (next === "nautical") seamarkOverlay.addTo(mapInstance);
    activeBaseKey = next;
  });

  view.querySelector("#toggle-theater")?.addEventListener("change", (e) => {
    theaterEnabled = e.target.checked;
    renderStrategicTheater();
  });
  view.querySelector("#toggle-geofences")?.addEventListener("change", (e) => {
    geofencesEnabled = e.target.checked;
    renderGeofences();
  });
  view.querySelector("#toggle-radar")?.addEventListener("change", (e) => {
    radarSweepEnabled = e.target.checked;
    view.querySelector("#map-radar-overlay")?.classList.toggle("hidden", !radarSweepEnabled);
  });
  view.querySelector("#toggle-graticule")?.addEventListener("change", (e) => {
    graticuleEnabled = e.target.checked;
    renderGraticule();
  });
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
  view.querySelector("#toggle-heatmap")?.addEventListener("change", async (e) => {
    heatmapEnabled = e.target.checked;
    await refreshHeatmap();
  });

  view.querySelector("#toggle-sim")?.addEventListener("change", (e) => {
    simEnabled = e.target.checked;
    if (simTimer) {
      clearInterval(simTimer);
      simTimer = null;
    }
    if (simEnabled) {
      showToast("Live kinematic target simulation active", "ok");
      simTimer = setInterval(() => {
        currentFeatures.forEach((f) => {
          const kind = classifyFeature(f);
          if ((kind === "vessel" || kind === "aircraft") && Array.isArray(f.geometry?.coordinates)) {
            const p = f.properties || {};
            const rad = ((p._heading ?? 0) * Math.PI) / 180;
            const step = kind === "aircraft" ? 0.04 : 0.012;
            f.geometry.coordinates[0] += step * Math.sin(rad);
            f.geometry.coordinates[1] += step * Math.cos(rad);
          }
        });
        renderFeaturesOnMap(view);
      }, 1500);
    }
  });

  view.querySelector("#toggle-live-poll")?.addEventListener("change", (e) => {
    if (livePollTimer) {
      clearInterval(livePollTimer);
      livePollTimer = null;
    }
    if (e.target.checked) {
      showToast("Auto-poll enabled (15s)", "ok");
      livePollTimer = setInterval(() => loadGeospatialData(view), 15000);
    }
  });

  view.querySelector("#datalink-ping")?.addEventListener("click", async () => {
    const t0 = performance.now();
    try {
      await get("/api/overview");
      const ms = Math.round(performance.now() - t0);
      const msEl = document.getElementById("datalink-ms");
      if (msEl) msEl.textContent = `${ms}ms`;
      showToast(`Link-16 & Ontology sync verified (${ms}ms)`, "ok");
    } catch {
      showToast("Data link ping failed", "error");
    }
  });

  view.querySelector("#c4i-aar-export")?.addEventListener("click", () => {
    const md = buildC4iBriefingMarkdown({
      posture: activePosture,
      features: currentFeatures,
      iffMap,
      alerts: evaluateGeofencesAndInt(currentFeatures, iffMap),
      orders: loadC2Orders(),
    });
    const blob = new Blob([md], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `c4i-cop-briefing-${new Date().toISOString().slice(0, 10)}.md`;
    a.click();
    URL.revokeObjectURL(url);
    showToast("C4I AAR / COP Briefing downloaded", "ok");
  });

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

  view.querySelectorAll(".filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      view.querySelectorAll(".filter-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      activeFilter = pill.dataset.filter || "all";
      renderFeaturesOnMap(view);
    });
  });

  view.querySelectorAll(".bookmark-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      mapInstance.flyTo([Number(btn.dataset.lat), Number(btn.dataset.lon)], Number(btn.dataset.zoom), { duration: 0.85 });
    });
  });

  view.querySelector("#map-search")?.addEventListener("input", () => renderFeaturesOnMap(view));

  const readout = view.querySelector("#map-tool-readout");
  view.querySelectorAll(".toolbelt-btn[data-tool]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const chosen = btn.dataset.tool;
      if (activeTool === "draw" && drawPoints.length >= 2) {
        saveTacticalDrawing({ label: `Sector ${loadTacticalDrawings().length + 1}`, points: drawPoints });
        renderSavedDrawings();
        drawPoints = [];
      }
      activeTool = activeTool === chosen ? null : chosen;
      view.querySelectorAll(".toolbelt-btn[data-tool]").forEach((b) => b.classList.toggle("active", b.dataset.tool === activeTool));
      rulerPoints = [];
      cpaTargets = [];
      drawPoints = [];
      if (!activeTool) {
        readout?.classList.add("hidden");
        return;
      }
      readout?.classList.remove("hidden");
      if (activeTool === "ruler") readout.textContent = "📏 Click 2+ points on map to measure distance & bearing";
      if (activeTool === "rings") readout.textContent = "🎯 Click any marker or point to project 12 / 24 / 200 NM rings";
      if (activeTool === "cpa") readout.textContent = "📐 Click 2 targets on map to calculate CPA, TCPA & Intercept ETA";
      if (activeTool === "los") readout.textContent = "📡 Click any point or target to check Coastal Radar LOS coverage";
      if (activeTool === "draw") readout.textContent = "✏️ Click points on map to sketch tactical route (click Sketch again to save)";
    });
  });

  view.querySelector("#tool-clear")?.addEventListener("click", () => {
    layers.tools.clearLayers();
    layers.reticle.clearLayers();
    clearTacticalDrawings();
    renderSavedDrawings();
    rulerPoints = [];
    cpaTargets = [];
    drawPoints = [];
    activeTool = null;
    view.querySelectorAll(".toolbelt-btn[data-tool]").forEach((b) => b.classList.remove("active"));
    readout?.classList.add("hidden");
  });

  mapInstance.on("click", (e) => {
    const { lat, lng } = e.latlng;
    if (activeTool === "rings") {
      drawMaritimeRings(lat, lng, "Selected Point");
    } else if (activeTool === "los") {
      showRadarHorizonReadout(lat, lng, "Selected Coordinate");
    } else if (activeTool === "draw") {
      drawPoints.push([lat, lng]);
      L.circleMarker([lat, lng], { radius: 4, color: "#f472b6", fillColor: "#f472b6", fillOpacity: 1 }).addTo(layers.tools);
      if (drawPoints.length >= 2) {
        L.polyline(drawPoints, { color: "#f472b6", weight: 2.5, dashArray: "4, 4" }).addTo(layers.tools);
      }
      readout.innerHTML = `✏️ Sketching tactical route (${drawPoints.length} waypoints) — click <strong>Sketch</strong> again to save`;
    } else if (activeTool === "ruler") {
      rulerPoints.push([lat, lng]);
      L.circleMarker([lat, lng], { radius: 4, color: "#fbbf24", fillColor: "#fbbf24", fillOpacity: 1 }).addTo(layers.tools);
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
        readout.innerHTML = `📏 Total: <strong>${totalNm.toFixed(1)} NM</strong> (${totalKm.toFixed(1)} km) · Bearing: <strong>${brg.toFixed(1)}°</strong>`;
      }
    }
  });

  mapInstance.on("moveend", renderGraticule);
  mapInstance.on("zoomend", () => {
    renderGraticule();
    const zoomEl = document.getElementById("hud-zoom");
    if (zoomEl) zoomEl.textContent = mapInstance.getZoom();
  });
  mapInstance.on("mousemove", (e) => {
    const latEl = document.getElementById("hud-lat");
    const lonEl = document.getElementById("hud-lon");
    if (latEl) latEl.textContent = `${e.latlng.lat.toFixed(4)}°`;
    if (lonEl) lonEl.textContent = `${e.latlng.lng.toFixed(4)}°`;
  });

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
    if (timeDisplay) timeDisplay.textContent = frameTime.toISOString().replace("T", " ").slice(0, 19) + " UTC";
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
