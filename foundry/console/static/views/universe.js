/** 3D Knowledge Universe & Tactical Globe:
 * Mode 1: 3D Force-Directed Knowledge Graph of classes, properties, entities, and assertions.
 * Mode 2: 3D Interactive Tactical Earth Globe with orbital arcs connecting maritime assets.
 */
import { esc, get, badge } from "../api.js";

let graphInstance = null;
let globeAnimId = null;
let currentMode = "graph"; // "graph" | "globe"

export async function renderUniverse(view) {
  // Clean up any existing instances
  if (globeAnimId) {
    cancelAnimationFrame(globeAnimId);
    globeAnimId = null;
  }
  if (graphInstance) {
    try {
      graphInstance._destructor();
    } catch {
      // ignore
    }
    graphInstance = null;
  }

  view.innerHTML = `
    <div class="universe-container">
      <!-- 3D Header HUD -->
      <header class="universe-header-hud">
        <div class="universe-title-group">
          <div class="universe-title">
            <span class="pulse-dot cyan"></span> 3D Knowledge Universe & Spatial Globe
          </div>
          <div class="universe-sub">Explore full ontology semantics, entity topology, and orbital maritime coordinates in 3D.</div>
        </div>

        <div class="universe-mode-switch">
          <button id="mode-graph-btn" class="btn-mode active">🕸️ 3D Knowledge Graph</button>
          <button id="mode-globe-btn" class="btn-mode">🌍 3D Tactical Globe</button>
        </div>

        <div class="universe-controls-group">
          <button id="toggle-autorotate" class="btn-subtle" title="Toggle Auto-Rotation">Auto-Rotate: ON</button>
          <button id="reset-3d-cam" class="btn-subtle" title="Reset Camera">Reset Camera</button>
        </div>
      </header>

      <!-- 3D Canvas Viewport -->
      <div class="universe-viewport-wrapper">
        <div id="universe-3d-canvas" class="universe-canvas"></div>

        <!-- Floating Glassmorphism Node Inspector HUD -->
        <aside id="universe-node-hud" class="universe-node-hud closed">
          <div class="universe-hud-header">
            <span id="hud-node-group" class="badge info">CORE</span>
            <button id="hud-close" class="btn-icon" aria-label="Close">&times;</button>
          </div>
          <h3 id="hud-node-name" class="hud-node-title">Entity</h3>
          <code id="hud-node-id" class="hud-node-iri">core:Entity</code>
          <p id="hud-node-desc" class="hud-node-desc">Primary abstraction for all physical, agent, and informational objects.</p>
          <div id="hud-node-links" class="hud-node-links">
            <!-- Dynamic related links -->
          </div>
          <div class="hud-actions">
            <a id="hud-btn-explorer" href="#/explorer" class="btn-primary" style="text-decoration:none;display:inline-block;text-align:center;">Inspect in Explorer</a>
            <a id="hud-btn-admin" href="#/admin" class="btn-subtle" style="text-decoration:none;display:inline-block;text-align:center;">Admin Studio</a>
          </div>
        </aside>

        <!-- 3D Legend HUD -->
        <div id="universe-legend" class="universe-legend">
          <div class="legend-item"><span class="legend-color" style="background:#38bdf8;"></span> Core Ontology</div>
          <div class="legend-item"><span class="legend-color" style="background:#a78bfa;"></span> Organization / Agent</div>
          <div class="legend-item"><span class="legend-color" style="background:#60a5fa;"></span> Platform / Vessel</div>
          <div class="legend-item"><span class="legend-color" style="background:#34d399;"></span> Tracking / Sensor</div>
          <div class="legend-item"><span class="legend-color" style="background:#fbbf24;"></span> Location / Facility</div>
          <div class="legend-item"><span class="legend-color" style="background:#f472b6;"></span> Assertion / Lineage</div>
          <div class="legend-item"><span class="legend-color" style="background:#f87171;"></span> OpenStreetMap (OSM)</div>
        </div>
      </div>
    </div>`;

  view._cleanup = () => {
    if (globeAnimId) {
      cancelAnimationFrame(globeAnimId);
      globeAnimId = null;
    }
    if (graphInstance) {
      try {
        graphInstance._destructor();
      } catch {
        // ignore
      }
      graphInstance = null;
    }
  };

  const container = view.querySelector("#universe-3d-canvas");
  const graphBtn = view.querySelector("#mode-graph-btn");
  const globeBtn = view.querySelector("#mode-globe-btn");
  const rotateBtn = view.querySelector("#toggle-autorotate");
  const resetCamBtn = view.querySelector("#reset-3d-cam");
  const nodeHud = view.querySelector("#universe-node-hud");
  const hudClose = view.querySelector("#hud-close");

  let autoRotate = true;

  hudClose?.addEventListener("click", () => nodeHud.classList.add("closed"));

  rotateBtn?.addEventListener("click", () => {
    autoRotate = !autoRotate;
    rotateBtn.textContent = `Auto-Rotate: ${autoRotate ? "ON" : "OFF"}`;
    if (graphInstance) {
      graphInstance.controls().autoRotate = autoRotate;
    }
  });

  resetCamBtn?.addEventListener("click", () => {
    if (currentMode === "graph" && graphInstance) {
      graphInstance.cameraPosition({ x: 0, y: 0, z: 300 }, { x: 0, y: 0, z: 0 }, 1000);
    }
  });

  graphBtn?.addEventListener("click", () => {
    if (currentMode === "graph") return;
    currentMode = "graph";
    graphBtn.classList.add("active");
    globeBtn.classList.remove("active");
    view.querySelector("#universe-legend").style.display = "flex";
    if (globeAnimId) {
      cancelAnimationFrame(globeAnimId);
      globeAnimId = null;
    }
    init3DForceGraph(container, view);
  });

  globeBtn?.addEventListener("click", () => {
    if (currentMode === "globe") return;
    currentMode = "globe";
    globeBtn.classList.add("active");
    graphBtn.classList.remove("active");
    view.querySelector("#universe-legend").style.display = "none";
    nodeHud.classList.add("closed");
    if (graphInstance) {
      try {
        graphInstance._destructor();
      } catch {
        // ignore
      }
      graphInstance = null;
    }
    init3DGlobe(container, view);
  });

  // Default to 3D Force Graph
  await init3DForceGraph(container, view);
}

async function init3DForceGraph(container, view) {
  container.innerHTML = "";
  let graphData = { nodes: [], links: [] };
  try {
    graphData = await get("/api/admin/graph/3d");
  } catch (err) {
    console.error("Failed to load 3D graph data:", err);
  }

  if (typeof ForceGraph3D === "undefined") {
    container.innerHTML = `<div class="p-4 error-text">3D Force Graph library could not be loaded. Please check your internet connection.</div>`;
    return;
  }

  const width = container.clientWidth || window.innerWidth - 240;
  const height = container.clientHeight || window.innerHeight - 120;

  graphInstance = ForceGraph3D()(container)
    .width(width)
    .height(height)
    .backgroundColor("#0a0f16")
    .graphData(graphData)
    .nodeId("id")
    .nodeLabel((node) => `<div class="hud-3d-tooltip"><strong>${esc(node.name)}</strong> (${esc(node.group)})</div>`)
    .nodeColor((node) => node.color || "#38bdf8")
    .nodeVal((node) => node.val || 10)
    .nodeResolution(24)
    .linkOpacity(0.6)
    .linkColor(() => "rgba(56, 189, 248, 0.35)")
    .linkDirectionalParticles(2)
    .linkDirectionalParticleWidth(1.8)
    .linkDirectionalParticleSpeed(0.006)
    .linkDirectionalArrowLength(3.5)
    .linkDirectionalArrowRelPos(1)
    .onNodeClick((node) => {
      // Aim at node from outside it
      const distance = 80;
      const distRatio = 1 + distance / Math.hypot(node.x, node.y, node.z);

      graphInstance.cameraPosition(
        { x: node.x * distRatio, y: node.y * distRatio, z: node.z * distRatio },
        node,
        1500
      );
      showNodeHud(node, graphData, view);
    });

  graphInstance.controls().autoRotate = true;
  graphInstance.controls().autoRotateSpeed = 0.6;
}

function showNodeHud(node, graphData, view) {
  const hud = view.querySelector("#universe-node-hud");
  if (!hud) return;

  view.querySelector("#hud-node-group").textContent = (node.group || "node").toUpperCase();
  view.querySelector("#hud-node-name").textContent = node.name || node.id;
  view.querySelector("#hud-node-id").textContent = node.id;

  const desc = node.id.startsWith("core:")
    ? "Foundation semantic class defining core ontology entities and relations."
    : node.id.startsWith("middle:")
    ? "Domain-independent operational ontology class."
    : node.id.startsWith("domain:")
    ? "Specialized tracking and sensor vertical definition."
    : node.id.startsWith("osm:")
    ? "OpenStreetMap spatial feature and geometry projection."
    : "Active monitored entity in the operational maritime knowledge graph.";

  view.querySelector("#hud-node-desc").textContent = desc;

  // Find connected links
  const connected = graphData.links.filter(
    (l) => (l.source?.id || l.source) === node.id || (l.target?.id || l.target) === node.id
  );

  const linksList = view.querySelector("#hud-node-links");
  linksList.innerHTML = `
    <div style="font-size:11px;color:#94a3b8;margin-bottom:6px;text-transform:uppercase;">Connected Relations (${connected.length})</div>
    <div class="hud-links-chips">
      ${connected.slice(0, 8).map((l) => {
        const otherId = (l.source?.id || l.source) === node.id ? (l.target?.name || l.target?.id || l.target) : (l.source?.name || l.source?.id || l.source);
        return `<span class="intelligence-chip"><small style="opacity:0.6;">${esc(l.type)}</small> ${esc(otherId)}</span>`;
      }).join("")}
    </div>`;

  hud.classList.remove("closed");
}

function init3DGlobe(container, view) {
  container.innerHTML = "";
  if (typeof THREE === "undefined") {
    container.innerHTML = `<div class="p-4 error-text">Three.js library is not loaded.</div>`;
    return;
  }

  const width = container.clientWidth || window.innerWidth - 240;
  const height = container.clientHeight || window.innerHeight - 120;

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x080d14);

  const camera = new THREE.PerspectiveCamera(45, width / height, 0.1, 1000);
  camera.position.set(0, 20, 220);

  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setSize(width, height);
  renderer.setPixelRatio(window.devicePixelRatio);
  container.appendChild(renderer.domElement);

  // Lighting
  const ambientLight = new THREE.AmbientLight(0xffffff, 0.85);
  scene.add(ambientLight);

  const dirLight = new THREE.DirectionalLight(0x38bdf8, 1.5);
  dirLight.position.set(100, 80, 100);
  scene.add(dirLight);

  // Earth Globe Group
  const globeGroup = new THREE.Group();
  scene.add(globeGroup);

  // Globe Core Sphere
  const globeRadius = 60;
  const sphereGeo = new THREE.SphereGeometry(globeRadius, 48, 48);
  const sphereMat = new THREE.MeshPhongMaterial({
    color: 0x0f1c2d,
    emissive: 0x050c18,
    shininess: 30,
    wireframe: false,
  });
  const globeMesh = new THREE.Mesh(sphereGeo, sphereMat);
  globeGroup.add(globeMesh);

  // Atmosphere Outer Glow
  const atmosGeo = new THREE.SphereGeometry(globeRadius * 1.025, 48, 48);
  const atmosMat = new THREE.MeshBasicMaterial({
    color: 0x38bdf8,
    wireframe: true,
    transparent: true,
    opacity: 0.12,
  });
  const atmosMesh = new THREE.Mesh(atmosGeo, atmosMat);
  globeGroup.add(atmosMesh);

  // Latitude / Longitude wire rings
  const ringMat = new THREE.LineBasicMaterial({ color: 0x1e3a5f, transparent: true, opacity: 0.35 });
  for (let lat = -60; lat <= 60; lat += 30) {
    const r = globeRadius * Math.cos((lat * Math.PI) / 180);
    const y = globeRadius * Math.sin((lat * Math.PI) / 180);
    const circleGeo = new THREE.BufferGeometry();
    const points = [];
    for (let i = 0; i <= 64; i++) {
      const theta = (i / 64) * Math.PI * 2;
      points.push(new THREE.Vector3(r * Math.cos(theta), y, r * Math.sin(theta)));
    }
    circleGeo.setFromPoints(points);
    const ring = new THREE.Line(circleGeo, ringMat);
    globeGroup.add(ring);
  }

  // Convert Lat/Lon to 3D Cartesian Vector
  function latLonToVector3(lat, lon, radius = globeRadius) {
    const phi = (90 - lat) * (Math.PI / 180);
    const theta = (lon + 180) * (Math.PI / 180);
    const x = -(radius * Math.sin(phi) * Math.cos(theta));
    const z = radius * Math.sin(phi) * Math.sin(theta);
    const y = radius * Math.cos(phi);
    return new THREE.Vector3(x, y, z);
  }

  // Key Coordinates (Cam Ranh, Da Nang, Hai Phong, Truong Sa, Hoang Sa)
  const locations = [
    { name: "Cam Ranh Base", lat: 11.998, lon: 109.219, color: 0xf43f5e },
    { name: "Da Nang Station", lat: 16.067, lon: 108.220, color: 0xfbbf24 },
    { name: "Hai Phong Port", lat: 20.844, lon: 106.688, color: 0x38bdf8 },
    { name: "Truong Sa Outpost", lat: 8.644, lon: 111.918, color: 0x34d399 },
    { name: "Hoang Sa Zone", lat: 16.533, lon: 112.333, color: 0xa78bfa },
  ];

  // Add 3D Marker Pins
  locations.forEach((loc) => {
    const pos = latLonToVector3(loc.lat, loc.lon, globeRadius + 1.2);
    const pinGeo = new THREE.SphereGeometry(1.5, 16, 16);
    const pinMat = new THREE.MeshBasicMaterial({ color: loc.color });
    const pin = new THREE.Mesh(pinGeo, pinMat);
    pin.position.copy(pos);
    globeGroup.add(pin);

    // Vertical stalk
    const stalkGeo = new THREE.BufferGeometry().setFromPoints([
      latLonToVector3(loc.lat, loc.lon, globeRadius),
      pos,
    ]);
    const stalkMat = new THREE.LineBasicMaterial({ color: loc.color, opacity: 0.8 });
    const stalk = new THREE.Line(stalkGeo, stalkMat);
    globeGroup.add(stalk);
  });

  // Add 3D Flight / Telemetry Arcs connecting bases to offshore posts
  const arcs = [
    [locations[0], locations[3]], // Cam Ranh -> Truong Sa
    [locations[1], locations[4]], // Da Nang -> Hoang Sa
    [locations[2], locations[1]], // Hai Phong -> Da Nang
    [locations[0], locations[1]], // Cam Ranh -> Da Nang
  ];

  arcs.forEach(([src, dst]) => {
    const p1 = latLonToVector3(src.lat, src.lon, globeRadius);
    const p2 = latLonToVector3(dst.lat, dst.lon, globeRadius);
    const mid = p1.clone().add(p2).multiplyScalar(0.5);
    const midLength = mid.length();
    mid.normalize().multiplyScalar(midLength + 16); // Arch altitude

    const curve = new THREE.QuadraticBezierCurve3(p1, mid, p2);
    const points = curve.getPoints(40);
    const arcGeo = new THREE.BufferGeometry().setFromPoints(points);
    const arcMat = new THREE.LineBasicMaterial({
      color: 0x38bdf8,
      transparent: true,
      opacity: 0.75,
      linewidth: 2,
    });
    const arcMesh = new THREE.Line(arcGeo, arcMat);
    globeGroup.add(arcMesh);
  });

  // Align Globe so Vietnam / SCS faces the camera initially
  globeGroup.rotation.y = -1.8;
  globeGroup.rotation.x = 0.25;

  // Simple Mouse Drag Orbit Controls
  let isDragging = false;
  let prevMouse = { x: 0, y: 0 };

  renderer.domElement.addEventListener("mousedown", (e) => {
    isDragging = true;
    prevMouse = { x: e.clientX, y: e.clientY };
  });

  window.addEventListener("mouseup", () => {
    isDragging = false;
  });

  window.addEventListener("mousemove", (e) => {
    if (!isDragging) return;
    const dx = e.clientX - prevMouse.x;
    const dy = e.clientY - prevMouse.y;
    globeGroup.rotation.y += dx * 0.006;
    globeGroup.rotation.x += dy * 0.006;
    prevMouse = { x: e.clientX, y: e.clientY };
  });

  // Render Loop
  function animate() {
    globeAnimId = requestAnimationFrame(animate);
    if (!isDragging) {
      globeGroup.rotation.y += 0.0018; // Gentle planetary rotation
    }
    renderer.render(scene, camera);
  }
  animate();
}
