/** Geospatial Operations Map v3: Next-Level Maritime & Spatial Command Center.
 * Features:
 * - Strategic Theater Overlays: SLOC shipping corridors, EEZ boundaries, coastal radar cones, Lat/Lon graticule
 * - Animated Radar Sweep & Target Lock Reticle
 * - Tactical SVG Symbology (Vessels with heading vectors, Aircraft, Naval Bases, Conflict strobes)
 * - Collapsible Live SITREP Target Feed synced with map & filters
 * - Multi-Basemap Switcher (Dark, Satellite, Nautical + Seamarks, Terrain)
 * - Marker Clustering, Thermal Heatmap, Distance/Bearing Ruler, 12/24/200 NM Range Rings
 * - HUD Theme Switcher (Cyber Cyan, Sonar Emerald, Amber Alert) + Dual UTC/ICT Clock
 */
import { esc, get, badge, formatCoords, showToast } from "../api.js";

let mapInstance = null;
let playbackTimer = null;
let livePollTimer = null;
let clockTimer = null;
let simTimer = null;

let currentFeatures = [];
let activeFilter = "all";
let clusterEnabled = true;
let heatmapEnabled = false;
let labelsEnabled = true;
let radarSweepEnabled = true;
let theaterEnabled = true;
let graticuleEnabled = true;
let simEnabled = false;
let rulerMode = false;
let ringMode = false;
let rulerPoints = [];
let lockedTargetMarker = null;

let baseLayers = {};
let activeBaseKey = "dark";
let seamarkOverlay = null;
let heatLayer = null;

let layers = {
  cluster: null,
  raw: null,
  vectors: null,
  theater: null,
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

// Strategic Maritime Theater Overlays (SLOCs, Radar Stations, EEZ Reference)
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
    <div class="map-view-container theme-cyan" id="map-root">
      <!-- Map Top HUD Bar -->
      <header class="map-hud-header">
        <div class="map-hud-title">
          <span class="live-indicator"><span class="pulse-dot green"></span> MARITIME COMMAND GIS</span>
          <strong>South China Sea Tactical Picture</strong>
          <span class="badge info" id="map-total-badge">0 targets</span>
        </div>
        <div class="map-hud-filters">
          <div class="hud-clock" id="hud-clock">UTC --:--:-- | ICT --:--:--</div>
          <input id="map-search" type="search" placeholder="Search target, MMSI, URI, source…" class="map-search-input">
          <select id="map-basemap-select" class="input-select" title="Switch Basemap">
            <option value="dark">🌑 Tactical Dark</option>
            <option value="satellite">🛰️ Satellite Imagery</option>
            <option value="nautical">⚓ Nautical + Seamarks</option>
            <option value="terrain">🏔️ Topo / Terrain</option>
          </select>
          <select id="map-theme-select" class="input-select" title="HUD Theme">
            <option value="theme-cyan">💠 Cyber Cyan</option>
            <option value="theme-emerald">🟢 Sonar Emerald</option>
            <option value="theme-amber">🟠 Amber Alert</option>
          </select>
          <button id="map-export-geojson" class="btn-subtle" title="Export GeoJSON">⬇ GeoJSON</button>
        </div>
      </header>

      <!-- Category Filter, Layer Toggles & Sector Bookmark Ribbon -->
      <div class="map-sub-ribbon">
        <div class="map-filter-pills" id="map-filter-pills">
          <button class="filter-pill active" data-filter="all">All (<span id="cnt-all">0</span>)</button>
          <button class="filter-pill" data-filter="vessel">🚢 Vessels (<span id="cnt-vessel">0</span>)</button>
          <button class="filter-pill" data-filter="aircraft">✈️ Aircraft (<span id="cnt-aircraft">0</span>)</button>
          <button class="filter-pill" data-filter="facility">⚓ Bases/Ports (<span id="cnt-facility">0</span>)</button>
          <button class="filter-pill conflict" data-filter="conflict">⚠️ Conflicts (<span id="cnt-conflict">0</span>)</button>
        </div>
        <div class="map-layer-pills">
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-theater" checked> Theater</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-radar" checked> Radar Sweep</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-graticule" checked> Grid</label>
          <label class="hud-toggle-pill"><input type="checkbox" id="toggle-labels" checked> Labels</label>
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

      <!-- Main Map & Floating HUDs -->
      <div class="map-canvas-wrapper">
        <div id="leaflet-map" class="leaflet-map-el"></div>

        <!-- Animated Radar Sweep Overlay -->
        <div id="map-radar-overlay" class="map-radar-overlay">
          <div class="radar-ring r1"></div>
          <div class="radar-ring r2"></div>
          <div class="radar-ring r3"></div>
          <div class="radar-sweep-beam"></div>
        </div>

        <!-- Collapsible Left SITREP Target Feed -->
        <aside id="map-sitrep-panel" class="map-sitrep-panel">
          <div class="sitrep-header">
            <span>📡 LIVE SITREP FEED</span>
            <button id="sitrep-toggle-btn" class="btn-icon" title="Collapse/Expand">◂</button>
          </div>
          <div class="sitrep-stats-bar">
            <div class="sitrep-stat"><small>ASSETS</small><strong id="sitrep-assets">0</strong></div>
            <div class="sitrep-stat"><small>CONFLICTS</small><strong id="sitrep-conflicts" style="color:#f43f5e;">0</strong></div>
            <div class="sitrep-stat"><small>RADARS</small><strong>${RADAR_STATIONS.length}</strong></div>
          </div>
          <div id="sitrep-list" class="sitrep-list">
            <p class="empty" style="padding:12px;">Loading targets…</p>
          </div>
        </aside>

        <!-- Floating Tactical Toolbelt -->
        <div class="map-toolbelt" id="map-toolbelt">
          <button id="tool-ruler" class="toolbelt-btn" title="Measure Distance (NM / km) & Bearing">📏 <span>Ruler</span></button>
          <button id="tool-rings" class="toolbelt-btn" title="Project Maritime Range Rings (12/24/200 NM)">🎯 <span>Rings</span></button>
          <button id="tool-clear" class="toolbelt-btn" title="Clear Tactical Overlays">🧹 <span>Clear</span></button>
        </div>

        <!-- Floating Tool Readout Chip -->
        <div id="map-tool-readout" class="map-tool-readout hidden"></div>

        <!-- Bottom-Left Live Cursor Telemetry HUD -->
        <div class="map-telemetry-hud" id="map-cursor-hud">
          <span>LAT <strong id="hud-lat">14.0000°</strong></span>
          <span>LON <strong id="hud-lon">111.0000°</strong></span>
          <span>ZOOM <strong id="hud-zoom">6</strong></span>
          <span>SCALE <strong id="hud-mode">TACTICAL</strong></span>
        </div>

        <!-- Slide-in Entity Telemetry Drawer -->
        <aside id="map-drawer" class="map-drawer closed">
          <div class="map-drawer-header">
            <h3 id="drawer-title">Target Telemetry</h3>
            <button id="drawer-close" class="btn-icon" aria-label="Close">&times;</button>
          </div>
          <div id="drawer-content" class="map-drawer-body">
            <p class="empty">Click on any target or observation to lock reticle and inspect provenance.</p>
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
  layers.graticule = L.layerGroup().addTo(mapInstance);
  layers.tools = L.layerGroup().addTo(mapInstance);
  layers.reticle = L.layerGroup().addTo(mapInstance);

  mapInstance.addLayer(clusterEnabled ? layers.cluster : layers.raw);

  renderStrategicTheater();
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
    const ictDate = new Date(now.getTime() + 7 * 3600 * 1000);
    const ict = ictDate.toISOString().slice(11, 19);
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
  rulerMode = false;
  ringMode = false;
  simEnabled = false;
  rulerPoints = [];
  lockedTargetMarker = null;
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

  // EEZ Reference Envelopes
  EEZ_REFERENCE_POLYGONS.forEach((zone) => {
    L.polygon(zone.coords, {
      color: zone.color,
      weight: 1.4,
      opacity: 0.65,
      dashArray: "8, 6",
      fillColor: zone.color,
      fillOpacity: 0.04,
    })
      .bindTooltip(zone.name, { sticky: true })
      .addTo(layers.theater);
  });

  // SLOC & Patrol Corridors
  SHIPPING_LANES.forEach((lane) => {
    L.polyline(lane.coords, {
      color: lane.color,
      weight: 2.2,
      opacity: 0.65,
      dashArray: "6, 8",
    })
      .bindTooltip(lane.name, { sticky: true })
      .addTo(layers.theater);
  });

  // Coastal Radar Stations + Coverage Footprints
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
    L.polyline(
      [
        [lat, west],
        [lat, east],
      ],
      { color: "#38bdf8", weight: 0.6, opacity: 0.14, interactive: false }
    ).addTo(layers.graticule);
  }
  for (let lon = west; lon <= east; lon += step) {
    L.polyline(
      [
        [south, lon],
        [north, lon],
      ],
      { color: "#38bdf8", weight: 0.6, opacity: 0.14, interactive: false }
    ).addTo(layers.graticule);
  }
}

async function loadGeospatialData(view) {
  try {
    const geoData = await get("/api/admin/geospatial/features?limit=2000");
    currentFeatures = (geoData.features || []).map((f, idx) => {
      // Assign deterministic kinematic heading/speed fallback if not present for visual vectors
      const props = f.properties || {};
      if (props._heading === undefined) {
        props._heading = props.heading_deg ?? ((idx * 47 + 25) % 360);
      }
      if (props._speed === undefined) {
        props._speed = props.speed_knots ?? (10 + (idx % 12));
      }
      return f;
    });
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
  const aEl = document.getElementById("sitrep-assets");
  const cEl = document.getElementById("sitrep-conflicts");
  if (aEl) aEl.textContent = counts.all;
  if (cEl) cEl.textContent = counts.conflict;
}

function createMarkerIcon(kind, props) {
  const isConflict = Boolean(props.location_conflict);
  const heading = props._heading ?? 0;

  if (kind === "vessel") {
    const color = isConflict ? "#f43f5e" : "#38bdf8";
    const svg = `
      <svg width="36" height="36" viewBox="0 0 36 36" xmlns="http://www.w3.org/2000/svg">
        <circle cx="18" cy="18" r="14" fill="${color}" fill-opacity="0.16" stroke="${color}" stroke-width="1.3" stroke-dasharray="3 2"/>
        <g transform="rotate(${heading} 18 18)">
          <polygon points="18,4 24,25 18,21 12,25" fill="${color}" stroke="#ffffff" stroke-width="1.1"/>
        </g>
      </svg>`;
    return L.divIcon({
      className: `custom-vessel-marker ${isConflict ? "conflict-pulse" : ""}`,
      html: svg,
      iconSize: [36, 36],
      iconAnchor: [18, 18],
      popupAnchor: [0, -16],
    });
  }

  if (kind === "aircraft") {
    const color = isConflict ? "#f43f5e" : "#a78bfa";
    const svg = `
      <svg width="36" height="36" viewBox="0 0 36 36" xmlns="http://www.w3.org/2000/svg">
        <circle cx="18" cy="18" r="14" fill="${color}" fill-opacity="0.14" stroke="${color}" stroke-width="1.2"/>
        <g transform="rotate(${heading} 18 18)">
          <path d="M18 5 L20.5 14 L29 19 L29 21.5 L20.5 19 L20.5 26 L23.5 28.5 L23.5 30 L18 28.5 L12.5 30 L12.5 28.5 L15.5 26 L15.5 19 L7 21.5 L7 19 L15.5 14 Z" fill="${color}" stroke="#fff" stroke-width="0.8"/>
        </g>
      </svg>`;
    return L.divIcon({
      className: "custom-vessel-marker",
      html: svg,
      iconSize: [36, 36],
      iconAnchor: [18, 18],
      popupAnchor: [0, -16],
    });
  }

  const borderColor = isConflict ? "#f43f5e" : "#34d399";
  const glyph = props.category === "base" ? "🛡️" : "⚓";
  return L.divIcon({
    className: "custom-facility-marker",
    html: `<div class="facility-marker-pin ${isConflict ? "conflict-pulse" : ""}" style="border-color:${borderColor};"><span class="facility-icon">${glyph}</span></div>`,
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
  lockedTargetMarker = L.marker([lat, lon], { icon: reticleIcon, interactive: false }).addTo(
    layers.reticle
  );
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
    if (activeFilter === "conflict" && !p.location_conflict) return false;
    if (activeFilter !== "all" && activeFilter !== "conflict" && kind !== activeFilter) return false;
    if (query) {
      const hay = [p.name, p.entity_id, p.entity_type, p.location_uri, ...(p.source_ids || [])]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  const sitrepList = document.getElementById("sitrep-list");
  if (sitrepList) {
    if (!filtered.length) {
      sitrepList.innerHTML = `<p class="empty" style="padding:12px;">No targets match filter.</p>`;
    } else {
      sitrepList.innerHTML = filtered
        .slice(0, 80)
        .map((f, idx) => {
          const p = f.properties || {};
          const coords = f.geometry?.coordinates || [0, 0];
          const kind = classifyFeature(f);
          const icon = kind === "aircraft" ? "✈️" : kind === "facility" ? "⚓" : "🚢";
          return `
            <div class="sitrep-item ${p.location_conflict ? "is-conflict" : ""}" data-idx="${idx}">
              <div class="sitrep-item-top">
                <span>${icon} <strong>${esc(p.name || p.entity_id)}</strong></span>
                ${p.location_conflict ? `<span class="badge error">CONFLICT</span>` : `<span class="badge ok">${esc(p.entity_type || "ASSET")}</span>`}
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
  }

  filtered.forEach((feature) => {
    const props = feature.properties || {};
    const geom = feature.geometry || {};
    const kind = classifyFeature(feature);
    if (geom.type !== "Point" || !Array.isArray(geom.coordinates)) return;

    const [lon, lat] = geom.coordinates;
    const marker = L.marker([lat, lon], { icon: createMarkerIcon(kind, props) });
    if (labelsEnabled) {
      marker.bindTooltip(esc(props.name || props.entity_id), {
        permanent: false,
        direction: "top",
        offset: [0, -14],
        className: "tactical-tooltip",
      });
    }

    const sourcesText = (props.source_ids || []).join(", ") || "—";
    marker.bindPopup(`
      <div class="map-popup">
        <div class="map-popup-header">
          <strong>${esc(props.name || props.entity_id)}</strong>
          ${props.location_conflict ? badge("error", "CONFLICT") : badge("ok", "VERIFIED")}
        </div>
        <div class="map-popup-meta">
          <div>Type: <strong>${esc(props.entity_type || "Entity")}</strong></div>
          <div>Course: <strong>${Math.round(props._heading ?? 0)}°</strong> · Speed: <strong>${props._speed ?? 12} kts</strong></div>
          <div>Coords: <span class="mono">${formatCoords(lat, lon)}</span></div>
          <div>Sources: <span class="mono">${esc(sourcesText)}</span></div>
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
        lockTargetReticle(lat, lon);
        openDrawer(feature);
      }
    });

    targetLayer.addLayer(marker);

    // Draw heading speed vector leader line for vessels & aircraft
    if (kind === "vessel" || kind === "aircraft") {
      const hdgRad = ((props._heading ?? 0) * Math.PI) / 180;
      const vecLen = kind === "aircraft" ? 0.55 : 0.28;
      const tipLat = lat + vecLen * Math.cos(hdgRad);
      const tipLon = lon + vecLen * Math.sin(hdgRad);
      L.polyline(
        [
          [lat, lon],
          [tipLat, tipLon],
        ],
        {
          color: props.location_conflict ? "#f43f5e" : kind === "aircraft" ? "#a78bfa" : "#38bdf8",
          weight: 1.6,
          opacity: 0.75,
          dashArray: "3, 4",
          interactive: false,
        }
      ).addTo(layers.vectors);
    }
  });

  if (filtered.length === 1 && filtered[0].geometry?.coordinates && query) {
    const [lon, lat] = filtered[0].geometry.coordinates;
    mapInstance.flyTo([lat, lon], 10);
    lockTargetReticle(lat, lon);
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
    L.circle([lat, lon], {
      radius: r.nm * 1852,
      color: r.color,
      weight: 1.5,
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
  const coords = feature.geometry?.coordinates;
  title.textContent = props.name || props.entity_id || "Target Telemetry";

  content.innerHTML = `
    <div class="drawer-section">
      <div class="row section-heading">
        <h4>Target Telemetry</h4>
        ${props.location_conflict ? badge("error", "Location Conflict") : badge("ok", "Track Locked")}
      </div>
      <table class="data">
        <tbody>
          <tr><td>Name</td><td><strong>${esc(props.name || "—")}</strong></td></tr>
          <tr><td>Entity ID</td><td class="mono" style="font-size:11px;">${esc(props.entity_id || "—")}</td></tr>
          <tr><td>Type</td><td class="mono">${esc(props.entity_type || "Entity")}</td></tr>
          ${coords ? `<tr><td>Coordinates</td><td class="mono">${formatCoords(coords[1], coords[0])}</td></tr>` : ""}
          <tr><td>Course / Speed</td><td class="mono">${Math.round(props._heading ?? 0)}° · ${props._speed ?? 12} kts</td></tr>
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
      // ignore optional metadata error
    }
  }
}

function setupEventListeners(view) {
  view.querySelector("#drawer-close")?.addEventListener("click", () => {
    document.getElementById("map-drawer")?.classList.add("closed");
    layers.reticle.clearLayers();
  });

  // SITREP Collapse Toggle
  const sitrepPanel = view.querySelector("#map-sitrep-panel");
  const sitrepBtn = view.querySelector("#sitrep-toggle-btn");
  sitrepBtn?.addEventListener("click", () => {
    sitrepPanel?.classList.toggle("collapsed");
    sitrepBtn.textContent = sitrepPanel?.classList.contains("collapsed") ? "▸" : "◂";
  });

  // HUD Theme Switcher
  view.querySelector("#map-theme-select")?.addEventListener("change", (e) => {
    const root = view.querySelector("#map-root");
    if (!root) return;
    root.classList.remove("theme-cyan", "theme-emerald", "theme-amber");
    root.classList.add(e.target.value);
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

  // Layer Toggles
  view.querySelector("#toggle-theater")?.addEventListener("change", (e) => {
    theaterEnabled = e.target.checked;
    renderStrategicTheater();
  });
  view.querySelector("#toggle-radar")?.addEventListener("change", (e) => {
    radarSweepEnabled = e.target.checked;
    view.querySelector("#map-radar-overlay")?.classList.toggle("hidden", !radarSweepEnabled);
  });
  view.querySelector("#toggle-graticule")?.addEventListener("change", (e) => {
    graticuleEnabled = e.target.checked;
    renderGraticule();
  });
  view.querySelector("#toggle-labels")?.addEventListener("change", (e) => {
    labelsEnabled = e.target.checked;
    renderFeaturesOnMap(view);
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

  // Live Motion Kinematic Simulation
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
      mapInstance.flyTo(
        [Number(btn.dataset.lat), Number(btn.dataset.lon)],
        Number(btn.dataset.zoom),
        { duration: 0.85 }
      );
    });
  });

  view.querySelector("#map-search")?.addEventListener("input", () => renderFeaturesOnMap(view));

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
      readout.textContent = "📏 Click 2+ points on map to measure distance (NM / km) & bearing";
    }
  });

  ringsBtn?.addEventListener("click", () => {
    ringMode = !ringMode;
    rulerMode = false;
    ringsBtn.classList.toggle("active", ringMode);
    rulerBtn?.classList.remove("active");
    if (ringMode) {
      readout.classList.remove("hidden");
      readout.textContent = "🎯 Click any marker or coordinate to project 12 / 24 / 200 NM rings";
    }
  });

  clearBtn?.addEventListener("click", () => {
    layers.tools.clearLayers();
    layers.reticle.clearLayers();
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
