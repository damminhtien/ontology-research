/** Feature 03: Interactive D3 Knowledge Graph Explorer with lazy expansion & Explainable Inspector. */
import { esc, get, badge } from "../api.js";

export async function renderGraphExplorer(view) {
  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot cyan"></span> KNOWLEDGE GRAPH</div>
        <h2>Knowledge Graph Explorer</h2>
        <p class="view-sub">Lazy neighbor expansion, asserted vs inferred edges, and Explainable Assertion Inspector.</p>
      </div>
      <div class="row">
        <input id="kg-seed-input" placeholder="Filter or paste entity URN…" class="input-text">
        <button id="kg-load-btn" class="btn-primary">Expand Graph</button>
      </div>
    </div>

    <div class="grid-2" style="grid-template-columns: 2fr 1fr;">
      <section class="panel" style="min-height:520px;position:relative;">
        <div id="kg-svg-canvas" style="width:100%;height:500px;"></div>
      </section>
      <aside class="panel" id="kg-inspector">
        <h3>Explainable Node Inspector</h3>
        <p class="empty">Click any node in the graph to inspect provenance, asserted/inferred links, and open Entity 360° or Data Lineage.</p>
      </aside>
    </div>`;

  async function loadGraph(seed = "") {
    const data = await get(`/api/platform/graph/explore?entity_id=${encodeURIComponent(seed)}&limit=70`);
    drawForceGraph(view.querySelector("#kg-svg-canvas"), data, view.querySelector("#kg-inspector"));
  }

  view.querySelector("#kg-load-btn")?.addEventListener("click", () => {
    loadGraph(view.querySelector("#kg-seed-input").value.trim());
  });

  await loadGraph();
}

function drawForceGraph(container, data, inspector) {
  container.innerHTML = "";
  if (typeof d3 === "undefined" || !(data.nodes || []).length) {
    container.innerHTML = `<p class="empty" style="padding:24px;">${(data.nodes || []).length ? "D3 not loaded" : "No entities in graph yet."}</p>`;
    return;
  }

  const width = container.clientWidth || 680;
  const height = 500;
  const colorMap = { Location: "#fbbf24", ExternalID: "#a78bfa", Platform: "#38bdf8", Organization: "#34d399" };

  const svg = d3.select(container).append("svg").attr("viewBox", `0 0 ${width} ${height}`).style("width", "100%").style("height", "100%");
  const g = svg.append("g");
  svg.call(d3.zoom().scaleExtent([0.3, 4]).on("zoom", (e) => g.attr("transform", e.transform)));

  const sim = d3
    .forceSimulation(data.nodes)
    .force("link", d3.forceLink(data.links).id((d) => d.id).distance(85))
    .force("charge", d3.forceManyBody().strength(-220))
    .force("center", d3.forceCenter(width / 2, height / 2));

  const link = g
    .append("g")
    .selectAll("line")
    .data(data.links)
    .join("line")
    .attr("stroke", (d) => (d.kind === "inferred" ? "#a78bfa" : "#38bdf8"))
    .attr("stroke-opacity", 0.55)
    .attr("stroke-width", 1.6)
    .attr("stroke-dasharray", (d) => (d.kind === "inferred" ? "4,3" : null));

  const node = g
    .append("g")
    .selectAll("g")
    .data(data.nodes)
    .join("g")
    .style("cursor", "pointer")
    .on("click", (_e, d) => {
      const edges = data.links.filter((l) => l.source.id === d.id || l.target.id === d.id);
      inspector.innerHTML = `
        <div class="row section-heading">
          <h4>${esc(d.label)}</h4>
          ${badge("info", d.group)}
        </div>
        <code style="display:block;font-size:11px;word-break:break-all;margin-bottom:10px;">${esc(d.id)}</code>
        <h4>Connected Facts (${edges.length})</h4>
        <div class="analytics-bars" style="margin-bottom:14px;">
          ${edges
            .map((l) => {
              const other = l.source.id === d.id ? l.target.label : l.source.label;
              return `<div class="card" style="padding:8px;"><strong>${esc(l.predicate)}</strong> <span class="badge ${l.kind === "inferred" ? "warn" : "ok"}">${esc(l.kind)}</span><div class="mono" style="font-size:11px;">→ ${esc(other)}</div></div>`;
            })
            .join("")}
        </div>
        <div class="row" style="gap:8px;">
          <a href="#/intelligence?q=${encodeURIComponent(d.label)}" class="btn-primary" style="text-decoration:none;">Entity 360°</a>
          <a href="#/lineage?id=${encodeURIComponent(d.id)}" class="btn-subtle" style="text-decoration:none;">Trace Lineage</a>
        </div>`;
    });

  node.append("circle").attr("r", 10).attr("fill", (d) => colorMap[d.group] || "#60a5fa").attr("stroke", "#0b1017").attr("stroke-width", 2);
  node.append("text").text((d) => d.label.slice(0, 22)).attr("x", 13).attr("y", 4).style("fill", "#e2e8f0").style("font-size", "11px");

  sim.on("tick", () => {
    link.attr("x1", (d) => d.source.x).attr("y1", (d) => d.source.y).attr("x2", (d) => d.target.x).attr("y2", (d) => d.target.y);
    node.attr("transform", (d) => `translate(${d.x},${d.y})`);
  });
}
