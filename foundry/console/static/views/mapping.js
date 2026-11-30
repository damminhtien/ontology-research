/** Feature 08: Ontology Mapping Studio (Source schema discovery, field mapping & dry-run). */
import { esc, get, post, badge, showToast } from "../api.js";

export async function renderMapping(view) {
  const data = await get("/api/platform/mapping/templates");
  const templates = data.templates || [];
  const first = templates[0] || { target_class: "core:Entity", suggested_mappings: [] };

  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot cyan"></span> SCHEMA MAPPING</div>
        <h2>Ontology Mapping Studio</h2>
        <p class="view-sub">Discover source fields, map to ontology classes &amp; properties, and dry-run validate before ingestion.</p>
      </div>
      <select id="map-tpl-select" class="input-select">
        ${templates.map((t, i) => `<option value="${i}">${esc(t.name)}</option>`).join("")}
      </select>
    </div>

    <div class="grid-2">
      <section class="panel">
        <h4>Field Mappings → <code id="map-target-class">${esc(first.target_class)}</code></h4>
        <div id="map-rules-box" style="margin-top:10px;"></div>
        <h4 style="margin-top:16px;">Sample Input Records (JSON)</h4>
        <textarea id="map-sample-json" class="studio-code-editor" style="min-height:140px;">${esc(
          JSON.stringify(
            [{ mmsi: "574001234", vessel_name: "CSB-8001", lat: "11.99", lon: "109.21" }],
            null,
            2
          )
        )}</textarea>
        <button id="map-dryrun-btn" class="btn-primary" style="margin-top:10px;">▶ Run Mapping Dry-Run</button>
      </section>
      <section class="panel">
        <h4>Dry-Run Validation Output</h4>
        <div id="map-dryrun-out"><p class="empty">Click "Run Mapping Dry-Run" to validate transformed RDF records.</p></div>
      </section>
    </div>`;

  function renderRules(tpl) {
    view.querySelector("#map-target-class").textContent = tpl.target_class;
    view.querySelector("#map-rules-box").innerHTML = `
      <table class="data">
        <thead><tr><th>Source Field</th><th>Ontology Property</th><th>Transform</th></tr></thead>
        <tbody>
          ${(tpl.suggested_mappings || [])
            .map(
              (r) => `<tr>
                <td class="mono">${esc(r.source)}</td>
                <td class="mono">${esc(r.property)}</td>
                <td><span class="badge info">${esc(r.transform)}</span></td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>`;
  }

  renderRules(first);

  view.querySelector("#map-tpl-select")?.addEventListener("change", (e) => {
    const tpl = templates[Number(e.target.value)];
    if (tpl) renderRules(tpl);
  });

  view.querySelector("#map-dryrun-btn")?.addEventListener("click", async () => {
    const idx = Number(view.querySelector("#map-tpl-select").value) || 0;
    const tpl = templates[idx] || first;
    let sampleRows = [];
    try {
      sampleRows = JSON.parse(view.querySelector("#map-sample-json").value);
    } catch {
      showToast("Invalid sample JSON", "error");
      return;
    }
    const res = await post("/api/platform/mapping/dry-run", {
      target_class: tpl.target_class,
      mappings: tpl.suggested_mappings || [],
      sample_rows: Array.isArray(sampleRows) ? sampleRows : [sampleRows],
    });
    view.querySelector("#map-dryrun-out").innerHTML = `
      <div class="row section-heading">
        ${badge(res.valid ? "ok" : "warn", res.valid ? "VALID" : `${res.errors.length} WARNINGS`)}
        <span class="mono">${res.rows_evaluated} rows</span>
      </div>
      ${res.errors.length ? `<pre class="crawl-output">${esc(res.errors.join("\n"))}</pre>` : ""}
      <pre class="crawl-output" style="margin-top:8px;">${esc(JSON.stringify(res.preview, null, 2))}</pre>`;
  });
}
