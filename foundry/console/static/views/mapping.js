/** Ontology Mapping Studio: source schema discovery, field mapping, and dry-run validation. */
import { esc, get, post, badge, showToast } from "../api.js";

export async function renderMapping(view) {
  const response = await get("/api/platform/mapping/templates");
  const templates = Array.isArray(response?.templates) ? response.templates : [];
  if (!templates.length) {
    view.innerHTML = `
      <section class="platform-header panel">
        <div>
          <div class="live-indicator"><span class="pulse-dot cyan"></span> SCHEMA MAPPING</div>
          <h2>Ontology Mapping Studio</h2>
          <p class="view-sub">No source mapping templates are available from the API.</p>
        </div>
      </section>`;
    return;
  }

  const first = templates[0];
  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot cyan"></span> SCHEMA MAPPING</div>
        <h2>Ontology Mapping Studio</h2>
        <p class="view-sub">Map supplied source records to ontology fields and validate the transformation without ingesting data.</p>
      </div>
      <select id="map-tpl-select" class="input-select" aria-label="Mapping template">
        ${templates.map((template, index) => `<option value="${index}">${esc(template.name)}</option>`).join("")}
      </select>
    </div>

    <div class="grid-2">
      <section class="panel">
        <h4>Field Mappings → <code id="map-target-class">${esc(first.target_class)}</code></h4>
        <div id="map-rules-box" style="margin-top:10px;"></div>
        <h4 style="margin-top:16px;">Input Records (JSON)</h4>
        <p class="view-sub">Paste records obtained from a real source. The editor starts empty.</p>
        <textarea id="map-sample-json" class="studio-code-editor" aria-label="Source records JSON" placeholder="Paste source JSON" style="min-height:140px;"></textarea>
        <button id="map-dryrun-btn" class="btn-primary" type="button" style="margin-top:10px;">▶ Validate Supplied Records</button>
      </section>
      <section class="panel">
        <h4>Dry-Run Validation Output</h4>
        <div id="map-dryrun-out"><p class="empty">Paste source records to validate the mapping.</p></div>
      </section>
    </div>`;

  function renderRules(template) {
    view.querySelector("#map-target-class").textContent = template.target_class;
    view.querySelector("#map-rules-box").innerHTML = `
      <table class="data">
        <thead><tr><th>Source Field</th><th>Ontology Property</th><th>Transform</th></tr></thead>
        <tbody>
          ${(template.suggested_mappings || [])
            .map(
              (rule) => `<tr>
                <td class="mono">${esc(rule.source)}</td>
                <td class="mono">${esc(rule.property)}</td>
                <td><span class="badge info">${esc(rule.transform)}</span></td>
              </tr>`,
            )
            .join("")}
        </tbody>
      </table>`;
  }

  renderRules(first);

  view.querySelector("#map-tpl-select")?.addEventListener("change", (event) => {
    const template = templates[Number(event.target.value)];
    if (template) renderRules(template);
  });

  view.querySelector("#map-dryrun-btn")?.addEventListener("click", async () => {
    const template = templates[Number(view.querySelector("#map-tpl-select").value)];
    const input = view.querySelector("#map-sample-json").value.trim();
    if (!input) {
      showToast("Paste records from a source before validating", "warn");
      return;
    }

    let parsedRows;
    try {
      parsedRows = JSON.parse(input);
    } catch {
      showToast("Input must be valid JSON", "error");
      return;
    }
    const rows = Array.isArray(parsedRows) ? parsedRows : [parsedRows];
    if (!rows.length || rows.some((row) => !row || typeof row !== "object" || Array.isArray(row))) {
      showToast("Provide one JSON object or a non-empty array of objects", "warn");
      return;
    }

    const result = await post("/api/platform/mapping/dry-run", {
      target_class: template.target_class,
      mappings: template.suggested_mappings || [],
      sample_rows: rows,
    });
    view.querySelector("#map-dryrun-out").innerHTML = `
      <div class="row section-heading">
        ${badge(result.valid ? "ok" : "warn", result.valid ? "VALID" : `${result.errors.length} WARNINGS`)}
        <span class="mono">${result.rows_evaluated} rows</span>
      </div>
      ${result.errors.length ? `<pre class="crawl-output">${esc(result.errors.join("\n"))}</pre>` : ""}
      <pre class="crawl-output" style="margin-top:8px;">${esc(JSON.stringify(result.preview, null, 2))}</pre>`;
  });
}
