/** Structured semantic queries with an API-generated preview and exportable results. */
import { esc, post } from "../api.js";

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
        <div class="form-group"><label>Name Contains</label><input id="qb-name" placeholder="Filter by a name or alias" class="input-text"></div>
        <div class="form-group"><label>Source ID</label><input id="qb-source" placeholder="Filter by a source identifier" class="input-text"></div>
        <div class="row" style="margin-top:12px;gap:10px;">
          <button id="qb-run-btn" class="btn-primary" type="button">▶ Execute Query</button>
          <button id="qb-export-btn" class="btn-subtle" type="button" disabled>⬇ Export JSON</button>
        </div>
        <p id="qb-status" class="view-sub" role="status">Set optional filters, then execute a query.</p>
      </section>
      <section class="panel">
        <h4>Generated SPARQL Preview</h4>
        <pre id="qb-sparql" class="crawl-output" style="min-height:150px;">No query has been run.</pre>
      </section>
    </div>

    <section class="panel" style="margin-top:16px;">
      <div class="row section-heading">
        <h4>Results (<span id="qb-total">—</span>)</h4>
      </div>
      <div id="qb-results" class="table-wrap" aria-live="polite"><p class="empty">No query has been run.</p></div>
    </section>`;

  const runButton = view.querySelector("#qb-run-btn");
  const exportButton = view.querySelector("#qb-export-btn");
  const status = view.querySelector("#qb-status");
  const total = view.querySelector("#qb-total");
  const preview = view.querySelector("#qb-sparql");
  const results = view.querySelector("#qb-results");
  let lastResult = null;
  let active = true;
  exportButton.disabled = true;
  view._cleanup = () => { active = false; };

  async function execute() {
    if (!active || runButton.disabled) return;
    runButton.disabled = true;
    runButton.textContent = "Running…";
    exportButton.disabled = true;
    lastResult = null;
    status.className = "view-sub";
    status.textContent = "Loading matching entities…";
    total.textContent = "…";
    preview.textContent = "Waiting for the API query plan…";
    results.innerHTML = '<p class="empty">Loading matching entities…</p>';

    try {
      const response = await post("/api/platform/query/execute", {
        entity_type: view.querySelector("#qb-type").value.trim(),
        name_contains: view.querySelector("#qb-name").value.trim(),
        source_id: view.querySelector("#qb-source").value.trim(),
        limit: 50,
        offset: 0,
      });
      if (!active) return;

      lastResult = response;
      preview.textContent = response.sparql_preview || "The API returned no query preview.";
      total.textContent = response.total ?? 0;
      status.textContent = `Loaded ${(response.items || []).length} of ${response.total ?? 0} matching entities.`;
      exportButton.disabled = false;
      if (!(response.items || []).length) {
        results.innerHTML = '<p class="empty">No matching entities found.</p>';
        return;
      }
      results.innerHTML = `
        <table class="data">
          <thead><tr><th>Name</th><th>Type</th><th>Entity ID</th><th>Location</th></tr></thead>
          <tbody>
            ${response.items
              .map(
                (item) => `<tr>
                  <td><a href="#/intelligence?q=${encodeURIComponent(item.name)}">${esc(item.name)}</a></td>
                  <td class="mono">${esc(item.entity_type)}</td>
                  <td class="mono" style="font-size:11px;">${esc(item.entity_id)}</td>
                  <td class="mono" style="font-size:11px;">${esc(item.location_uri || "—")}</td>
                </tr>`,
              )
              .join("")}
          </tbody>
        </table>`;
    } catch (error) {
      if (!active) return;
      const message = error instanceof Error ? error.message : String(error);
      status.className = "view-sub error-text";
      status.textContent = `Query failed: ${message}`;
      total.textContent = "—";
      preview.textContent = "No query preview is available.";
      results.innerHTML = '<p class="empty">The query did not return results.</p>';
    } finally {
      if (active) {
        runButton.disabled = false;
        runButton.textContent = "▶ Execute Query";
      }
    }
  }

  runButton.addEventListener("click", execute);
  exportButton.addEventListener("click", () => {
    if (!lastResult || exportButton.disabled) return;
    const blob = new Blob([JSON.stringify(lastResult, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "semantic-query-results.json";
    anchor.click();
    URL.revokeObjectURL(url);
  });
}
