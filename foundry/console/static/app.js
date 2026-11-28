/** Hash router for the Semantic Foundry Console SPA. */
import { get } from "./api.js";
import { renderDashboard } from "./views/dashboard.js";
import { renderExplorer } from "./views/explorer.js";
import { renderUniverse } from "./views/universe.js";
import { renderMap } from "./views/map.js";
import { renderVersions } from "./views/versions.js";
import { renderImpact } from "./views/impact.js";
import { renderMonitor } from "./views/monitor.js";
import { renderProjection } from "./views/projection.js";
import { renderAdmin } from "./views/admin.js";
import { renderCrawler } from "./views/crawler.js";
import { renderIntelligence } from "./views/intelligence.js";
import { renderSemanticQuery } from "./views/semantic.js";
import { renderCatalog } from "./views/catalog.js";
import { renderQuality } from "./views/quality.js";
import { renderGraphExplorer } from "./views/graph_explorer.js";
import { renderOntologyStudio } from "./views/ontology_studio.js";
import { renderLineage } from "./views/lineage.js";
import { renderResolution } from "./views/resolution.js";
import { renderCuration } from "./views/curation.js";
import { renderMapping } from "./views/mapping.js";
import { renderQueryBuilder } from "./views/query_builder.js";
import { renderTemporal } from "./views/temporal.js";

const routes = {
  dashboard: { title: "Dashboard", render: renderDashboard },
  catalog: { title: "Data Catalog & Lake Explorer", render: renderCatalog },
  quality: { title: "Data Quality Center", render: renderQuality },
  lineage: { title: "Data Lineage Explorer", render: renderLineage },
  "ontology-studio": { title: "Ontology Studio", render: renderOntologyStudio },
  mapping: { title: "Ontology Mapping Studio", render: renderMapping },
  explorer: { title: "Ontology Explorer", render: renderExplorer },
  versions: { title: "Versions & Releases", render: renderVersions },
  impact: { title: "Impact Analysis", render: renderImpact },
  "graph-explorer": { title: "Knowledge Graph Explorer", render: renderGraphExplorer },
  resolution: { title: "Entity Resolution Workbench", render: renderResolution },
  curation: { title: "Knowledge Curation Studio", render: renderCuration },
  temporal: { title: "Temporal Knowledge Explorer", render: renderTemporal },
  "query-builder": { title: "Semantic Query Builder", render: renderQueryBuilder },
  universe: { title: "3D Universe & Knowledge Graph", render: renderUniverse },
  map: { title: "C4I Tactical Map", render: renderMap },
  monitor: { title: "Data Monitor", render: renderMonitor },
  crawler: { title: "Crawl Control", render: renderCrawler },
  projection: { title: "Projection", render: renderProjection },
  intelligence: { title: "Entity 360°", render: renderIntelligence },
  semantic: { title: "Semantic Query", render: renderSemanticQuery },
  admin: { title: "Admin Portal & Control Center", render: renderAdmin },
};

const viewEl = document.getElementById("view");

function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [view, queryString] = raw.split("?");
  return {
    view: routes[view] ? view : "dashboard",
    params: new URLSearchParams(queryString ?? ""),
  };
}

async function route() {
  const { view, params } = parseHash();
  if (typeof viewEl._cleanup === "function") {
    viewEl._cleanup();
    delete viewEl._cleanup;
  }
  document.querySelectorAll("#nav a").forEach((a) => {
    a.classList.toggle("active", a.dataset.view === view);
  });
  viewEl.innerHTML = `<h2 class="view-title">${routes[view].title}</h2><p class="view-sub">loading…</p>`;
  try {
    await routes[view].render(viewEl, params);
  } catch (err) {
    viewEl.innerHTML = `<p class="error-text">Failed to load view: ${err.message}</p>`;
  }
  location.hash = `#/${view}${params.toString() ? `?${params}` : ""}`;
}

async function refreshHealthBadge() {
  const badgeEl = document.getElementById("health-badge");
  try {
    const data = await get("/api/overview");
    const problems = [
      data.version_check.passed ? null : "versions",
      data.dag_check.passed ? null : "dag",
      data.cq.failed > 0 ? `${data.cq.failed} cq` : null,
    ].filter(Boolean);
    badgeEl.className = `badge ${problems.length ? "error" : "ok"}`;
    badgeEl.textContent = problems.length
      ? `issues: ${problems.join(", ")}`
      : "all checks passed";
  } catch (err) {
    badgeEl.className = "badge warn";
    badgeEl.textContent = err.message;
  }
}

window.addEventListener("hashchange", () => {
  route();
  refreshHealthBadge();
});
route();
refreshHealthBadge();
setInterval(refreshHealthBadge, 30000);

document.addEventListener("keydown", (event) => {
  if (event.key !== "/" || event.target.tagName === "INPUT") return;
  const searchBox = document.querySelector('input[data-role="search"]');
  if (searchBox) {
    event.preventDefault();
    searchBox.focus();
  }
});
