/** 3D view of loaded ontology axioms and source-reported position observations. */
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
            <span class="pulse-dot cyan"></span> Ontology Graph & Source Positions
          </div>
          <div class="universe-sub">Ontology links come from Turtle modules; globe markers come from source-linked coordinate assertions.</div>
        </div>

        <div class="universe-mode-switch">
          <button id="mode-graph-btn" class="btn-mode active">🕸️ 3D Knowledge Graph</button>
          <button id="mode-globe-btn" class="btn-mode">🌍 3D Source Globe</button>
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
          <h3 id="hud-node-name" class="hud-node-title">Select an ontology term</h3>
          <code id="hud-node-id" class="hud-node-iri">IRI</code>
          <p id="hud-node-desc" class="hud-node-desc">Labels and relationships are read from loaded ontology modules.</p>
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
          <div class="legend-item">Nodes and links show declared ontology terms and axioms.</div>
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

  view.querySelector("#hud-node-desc").textContent =
    node.description || "Loaded from the ontology modules declared in this repository.";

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

async function init3DGlobe(container, view) {
  container.innerHTML = "";
  if (typeof THREE === "undefined") {
    container.innerHTML = `<div class="p-4 error-text">Three.js is unavailable.</div>`;
    return;
  }

  let features = [];
  try {
    const data = await get("/api/admin/geospatial/features?limit=5000");
    features = (data.features || []).filter((feature) =>
      feature.geometry?.type === "Point" &&
      Array.isArray(feature.properties?.source_ids) &&
      feature.properties.source_ids.length > 0
    );
  } catch (error) {
    container.innerHTML = `<div class="p-4 error-text">Could not load source-backed positions: ${esc(error.message)}</div>`;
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

  scene.add(new THREE.AmbientLight(0xffffff, 0.85));
  const dirLight = new THREE.DirectionalLight(0x38bdf8, 1.5);
  dirLight.position.set(100, 80, 100);
  scene.add(dirLight);

  const globeGroup = new THREE.Group();
  scene.add(globeGroup);
  const globeRadius = 60;
  const sphereGeo = new THREE.SphereGeometry(globeRadius, 48, 48);
  const sphereMat = new THREE.MeshPhongMaterial({
    color: 0x0f1c2d,
    emissive: 0x050c18,
    shininess: 30,
  });
  globeGroup.add(new THREE.Mesh(sphereGeo, sphereMat));

  const atmosphere = new THREE.Mesh(
    new THREE.SphereGeometry(globeRadius * 1.025, 48, 48),
    new THREE.MeshBasicMaterial({
      color: 0x38bdf8,
      wireframe: true,
      transparent: true,
      opacity: 0.12,
    })
  );
  globeGroup.add(atmosphere);

  const ringMaterial = new THREE.LineBasicMaterial({
    color: 0x1e3a5f,
    transparent: true,
    opacity: 0.35,
  });
  for (let latitude = -60; latitude <= 60; latitude += 30) {
    const radius = globeRadius * Math.cos((latitude * Math.PI) / 180);
    const y = globeRadius * Math.sin((latitude * Math.PI) / 180);
    const points = [];
    for (let index = 0; index <= 64; index += 1) {
      const angle = (index / 64) * Math.PI * 2;
      points.push(new THREE.Vector3(radius * Math.cos(angle), y, radius * Math.sin(angle)));
    }
    const geometry = new THREE.BufferGeometry().setFromPoints(points);
    globeGroup.add(new THREE.Line(geometry, ringMaterial));
  }

  function latLonToVector3(latitude, longitude, radius = globeRadius) {
    const phi = (90 - latitude) * (Math.PI / 180);
    const theta = (longitude + 180) * (Math.PI / 180);
    return new THREE.Vector3(
      -(radius * Math.sin(phi) * Math.cos(theta)),
      radius * Math.cos(phi),
      radius * Math.sin(phi) * Math.sin(theta)
    );
  }

  features.forEach((feature) => {
    const [longitude, latitude] = feature.geometry.coordinates;
    const point = latLonToVector3(latitude, longitude, globeRadius + 1.2);
    const conflict = feature.properties.location_conflict;
    const color = conflict ? 0xf87171 : 0x38bdf8;
    const marker = new THREE.Mesh(
      new THREE.SphereGeometry(1.3, 12, 12),
      new THREE.MeshBasicMaterial({ color })
    );
    marker.position.copy(point);
    marker.userData = feature.properties;
    globeGroup.add(marker);

    const stem = new THREE.Line(
      new THREE.BufferGeometry().setFromPoints([
        latLonToVector3(latitude, longitude, globeRadius),
        point,
      ]),
      new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.8 })
    );
    globeGroup.add(stem);
  });

  globeGroup.rotation.y = -1.8;
  globeGroup.rotation.x = 0.25;

  let isDragging = false;
  let previousMouse = { x: 0, y: 0 };
  renderer.domElement.addEventListener("mousedown", (event) => {
    isDragging = true;
    previousMouse = { x: event.clientX, y: event.clientY };
  });
  window.addEventListener("mouseup", () => {
    isDragging = false;
  });
  window.addEventListener("mousemove", (event) => {
    if (!isDragging) return;
    globeGroup.rotation.y += (event.clientX - previousMouse.x) * 0.006;
    globeGroup.rotation.x += (event.clientY - previousMouse.y) * 0.006;
    previousMouse = { x: event.clientX, y: event.clientY };
  });

  if (features.length === 0) {
    const empty = document.createElement("div");
    empty.className = "p-4 muted";
    empty.textContent = "No source-backed positions are available.";
    container.appendChild(empty);
  }

  function animate() {
    globeAnimId = requestAnimationFrame(animate);
    if (!isDragging) globeGroup.rotation.y += 0.0018;
    renderer.render(scene, camera);
  }
  animate();
}
