/** Feature 09: Visual Semantic Query Builder with live SPARQL preview, pagination & export. */
import { esc, post, showToast } from "../api.js";

export async function renderQueryBuilder(view) {
  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot cyan"></span> QUERY ENGINE</div>
        <h2>Semantic Query Builder</h2>
        <p class="view-sub">Build structured ontology queries without writing SPARQL, preview the generated query plan, and export results.</p>
      </div>
    </div>

    <div class="grid-2">
      <section class="panel">
        <h4>Query Parameters</h4>
        <div class="form-group"><label>Entity Class / Type</label><input id="qb-type" placeholder="e.g. Platform, Vessel, Organization" class="input-text"></div>
        <div class="form-group"><label>Name Contains</label><input id="qb-name" placeholder="e.g. Alpha, Cam Ranh" class="input-text"></div>
        <div class="form-group"><label>Source ID</label><input id="qb-source" placeholder="e.g. ais, wikidata" class="input-text"></div>
        <div class="row" style="margin-top:12px;gap:10px;">
          <button id="qb-run-btn" class="btn-primary">▶ Execute Query</button>
          <button id="qb-export-btn" class="btn-subtle">⬇ Export JSON</button>
        </div>
      </section>
      <section class="panel">
        <h4>Generated SPARQL Preview</h4>
        <pre id="qb-sparql" class="crawl-output" style="min-height:150px;">SELECT ?s ?name ?type WHERE { ?s a ?type . } LIMIT 50</pre>
      </section>
    </div>

    <section class="panel" style="margin-top:16px;">
      <div class="row section-heading">
        <h4>Results (<span id="qb-total">0</span>)</h4>
      </div>
      <div id="qb-results" class="table-wrap"><p class="empty">Execute a query to inspect matching entities.</p></div>
    </section>`;

  let lastResult = null;

  async function execute() {
    const res = await post("/api/platform/query/execute", {
      entity_type: view.querySelector("#qb-type").value.trim(),
      name_contains: view.querySelector("#qb-name").value.trim(),
      source_id: view.querySelector("#qb-source").value.trim(),
      limit: 50,
      offset: 0,
    });
    lastResult = res;
    view.querySelector("#qb-sparql").textContent = res.sparql_preview || "";
    view.querySelector("#qb-total").textContent = res.total ?? 0;
    const box = view.querySelector("#qb-results");
    if (!(res.items || []).length) {
      box.innerHTML = `<p class="empty">No matching entities found.</p>`;
      return;
    }
    box.innerHTML = `
      <table class="data">
        <thead><tr><th>Name</th><th>Type</th><th>Entity ID</th><th>Location</th></tr></thead>
        <tbody>
          ${res.items
            .map(
              (r) => `<tr>
                <td><a href="#/intelligence?q=${encodeURIComponent(r.name)}">${esc(r.name)}</a></td>
                <td class="mono">${esc(r.entity_type)}</td>
                <td class="mono" style="font-size:11px;">${esc(r.entity_id)}</td>
                <td class="mono" style="font-size:11px;">${esc(r.location_uri || "—")}</td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>`;
  }

  view.querySelector("#qb-run-btn")?.addEventListener("click", execute);
  view.querySelector("#qb-export-btn")?.addEventListener("click", () => {
    if (!lastResult) return;
    const blob = new Blob([JSON.stringify(lastResult, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `semantic-query-results.json`;
    a.click();
    URL.revokeObjectURL(url);
    showToast("Query results exported", "ok");
  });

  await execute();
}
