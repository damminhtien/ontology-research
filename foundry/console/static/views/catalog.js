/** Production Data Catalog Workspace (/api/v1/catalog).
 * Covers Universal Asset Inventory, Search & Discovery, 8-Section Dataset Detail,
 * Bounded Format-Aware Preview, Source Contracts, Storage Breakdown, Ontology Coverage,
 * Snapshots, Physical/Structural/Semantic Quality, and Lineage Graph.
 */
import { esc, get, post, badge, showToast } from "../api.js";
import { buildCatalogAssetQuery } from "./catalog_query.js";

const PROVENANCE_TOKEN_KEY = "foundry.provenance.token";

function catalogToken() {
  return sessionStorage.getItem(PROVENANCE_TOKEN_KEY) || "";
}

function catalogGet(path) {
  return get(path, catalogToken());
}

function catalogPost(path, body = {}) {
  return post(path, body, catalogToken());
}

function handleCatalogAction(action) {
  return async (...args) => {
    try {
      return await action(...args);
    } catch (error) {
      showToast(error?.message || "Catalog request failed", "error");
      return null;
    }
  };
}

function fmtBytes(bytes) {
  if (bytes === null || bytes === undefined) return "unavailable";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let val = Number(bytes);
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function fmtNum(val) {
  return val === null || val === undefined ? "unavailable" : Number(val).toLocaleString();
}

export async function renderCatalog(view, params) {
  const activeTab = params.get("tab") || "inventory";
  const selectedAsset = params.get("asset") || "";

  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot green"></span> DATA CATALOG v1</div>
        <h2>Data Catalog &amp; Lake Explorer</h2>
        <p class="view-sub">Derived metadata projection across sources, canonical logs, Parquet lake, read models, and semantic datasets.</p>
      </div>
      <div class="row" style="gap:8px;">
        <label class="mono" for="cat-provenance-token">Source access</label>
        <input id="cat-provenance-token" type="password" autocomplete="off" placeholder="Optional scoped token" value="${esc(catalogToken())}" class="input-text" style="width:180px;">
        <button id="cat-save-token" class="btn-subtle">Apply</button>
        <button id="cat-tab-inventory" class="btn-subtle ${activeTab === "inventory" && !selectedAsset ? "active" : ""}">📦 Inventory</button>
        <button id="cat-tab-sources" class="btn-subtle ${activeTab === "sources" ? "active" : ""}">🔌 Sources</button>
        <button id="cat-tab-storage" class="btn-subtle ${activeTab === "storage" ? "active" : ""}">💾 Storage</button>
        <button id="cat-tab-coverage" class="btn-subtle ${activeTab === "coverage" ? "active" : ""}">📐 Coverage</button>
        <button id="cat-refresh-btn" class="btn-primary">↻ Refresh Metadata</button>
      </div>
    </div>
    <div id="cat-body"></div>`;

  const body = view.querySelector("#cat-body");

  view.querySelector("#cat-save-token")?.addEventListener("click", () => {
    const value = view.querySelector("#cat-provenance-token")?.value.trim() || "";
    if (value) sessionStorage.setItem(PROVENANCE_TOKEN_KEY, value);
    else sessionStorage.removeItem(PROVENANCE_TOKEN_KEY);
    showToast("Catalog access scope applied", "ok");
    renderCatalog(view, params);
  });

  view.querySelector("#cat-tab-inventory")?.addEventListener("click", () => {
    location.hash = "#/catalog?tab=inventory";
  });
  view.querySelector("#cat-tab-sources")?.addEventListener("click", () => {
    location.hash = "#/catalog?tab=sources";
  });
  view.querySelector("#cat-tab-storage")?.addEventListener("click", () => {
    location.hash = "#/catalog?tab=storage";
  });
  view.querySelector("#cat-tab-coverage")?.addEventListener("click", () => {
    location.hash = "#/catalog?tab=coverage";
  });
  view.querySelector("#cat-refresh-btn")?.addEventListener("click", handleCatalogAction(async () => {
    const res = await catalogPost("/api/v1/catalog/refresh", {});
    showToast(`Refreshed ${res.assets} assets & ${res.storage_objects} storage objects`, "ok");
    renderCatalog(view, params);
  }));

  try {
    if (selectedAsset) {
      await renderAssetDetail(body, selectedAsset, params);
    } else if (activeTab === "sources") {
      await renderSourcesTab(body);
    } else if (activeTab === "storage") {
      await renderStorageTab(body);
    } else if (activeTab === "coverage") {
      await renderCoverageTab(body);
    } else {
      await renderInventoryTab(body, params);
    }
  } catch (error) {
    body.innerHTML = `<div class="panel"><p class="error-text">${esc(error?.message || "Catalog request failed")}</p></div>`;
  }
}

async function renderInventoryTab(body, params) {
  const filters = {
    q: params.get("q") || "",
    asset_type: params.get("asset_type") || "",
    data_layer: params.get("data_layer") || "",
    source_id: params.get("source_id") || "",
    storage_backend: params.get("storage_backend") || "",
    data_format: params.get("data_format") || "",
    schema_version: params.get("schema_version") || "",
    freshness_status: params.get("freshness_status") || "",
    quality_status: params.get("quality_status") || "",
    min_records: params.get("min_records") || "",
    max_records: params.get("max_records") || "",
    min_size_bytes: params.get("min_size_bytes") || "",
    max_size_bytes: params.get("max_size_bytes") || "",
    updated_after: params.get("updated_after") || "",
    updated_before: params.get("updated_before") || "",
  };
  const sortBy = params.get("sort_by") || "name";
  const sortDir = params.get("sort_dir") || "asc";
  const limit = [50, 100, 200].includes(Number(params.get("limit"))) ? Number(params.get("limit")) : 50;
  const offset = Math.max(0, Number(params.get("offset") || 0));

  const qs = buildCatalogAssetQuery(filters, { limit, offset, sortBy, sortDir });

  const data = await catalogGet(`/api/v1/catalog/assets?${qs}`);

  const selectFilter = (key, label, values) => `
    <label class="catalog-filter">${label}
      <select id="cat-filter-${key}" data-filter="${key}" class="input-select">
        <option value="">All ${label}</option>
        ${values.map((value) => `<option value="${esc(value)}" ${filters[key] === value ? "selected" : ""}>${esc(value)}</option>`).join("")}
      </select>
    </label>`;
  const textFilter = (key, label, type = "text") => `
    <label class="catalog-filter">${label}
      <input id="cat-filter-${key}" data-filter="${key}" type="${type}" value="${esc(filters[key])}" class="input-text" placeholder="${label}">
    </label>`;

  body.innerHTML = `
    <div class="panel" style="margin-bottom:14px;">
      <div class="row" style="gap:10px;flex-wrap:wrap;align-items:end;">
        ${textFilter("q", "Search name, source, schema, ontology terms, tags")}
        ${selectFilter("asset_type", "Asset type", ["data_source", "raw_archive", "canonical_event_log", "parquet_dataset", "read_model", "ontology_module", "rdf_dataset", "rdf_snapshot", "reference_dataset"])}
        ${selectFilter("data_layer", "Layer", ["source", "raw", "canonical_log", "lake", "projection", "ontology", "semantic", "reference"])}
        ${textFilter("source_id", "Source ID")}
        ${selectFilter("storage_backend", "Backend", ["source_registry", "local_fs", "git_repo", "parquet_lake", "sqlite_readmodel", "oxigraph"])}
        ${textFilter("data_format", "Format")}
        ${textFilter("schema_version", "Schema version")}
        ${selectFilter("freshness_status", "Freshness", ["current", "stale", "inconsistent", "unknown", "not_applicable", "empty", "never_ingested", "ingestion_running", "ingestion_failed"])}
        ${selectFilter("quality_status", "Quality", ["passed", "failed", "incomplete", "unknown", "not_evaluated"])}
        ${textFilter("min_records", "Records ≥", "number")}
        ${textFilter("max_records", "Records ≤", "number")}
        ${textFilter("min_size_bytes", "Bytes ≥", "number")}
        ${textFilter("max_size_bytes", "Bytes ≤", "number")}
        ${textFilter("updated_after", "Updated after", "date")}
        ${textFilter("updated_before", "Updated before", "date")}
        <label class="catalog-filter">Sort
          <select id="cat-sort" class="input-select">
          <option value="name" ${sortBy === "name" ? "selected" : ""}>Sort: Name</option>
          <option value="record_count" ${sortBy === "record_count" ? "selected" : ""}>Sort: Records</option>
          <option value="size_bytes" ${sortBy === "size_bytes" ? "selected" : ""}>Sort: Size</option>
          <option value="updated_at" ${sortBy === "updated_at" ? "selected" : ""}>Sort: Updated</option>
          </select>
        </label>
        <label class="catalog-filter">Direction
          <select id="cat-sort-dir" class="input-select">
            <option value="asc" ${sortDir === "asc" ? "selected" : ""}>Ascending</option>
            <option value="desc" ${sortDir === "desc" ? "selected" : ""}>Descending</option>
          </select>
        </label>
        <label class="catalog-filter">Page size
          <select id="cat-limit" class="input-select">
            ${[50, 100, 200].map((value) => `<option value="${value}" ${limit === value ? "selected" : ""}>${value}</option>`).join("")}
          </select>
        </label>
        <button id="cat-apply-btn" class="btn-primary">Search</button>
      </div>
    </div>

    <div class="panel">
      <div class="row section-heading">
        <h4>Discovered &amp; Registered Assets (${data.total})</h4>
        <span class="mono">Showing ${data.items.length ? offset + 1 : 0}–${offset + data.items.length} of ${data.total}</span>
      </div>
      <div class="table-wrap">
        <table class="data">
          <thead>
            <tr>
              <th>Asset</th><th>Type</th><th>Layer</th><th>Format</th>
              <th>Logical Records</th><th>Physical Size</th><th>Availability</th><th>Freshness</th>
            </tr>
          </thead>
          <tbody>
            ${
              data.items.length
                ? data.items
                    .map(
                      (a) => `
                  <tr class="cat-asset-row" data-id="${esc(a.asset_id)}" style="cursor:pointer;">
                    <td>
                      <strong>${esc(a.name)}</strong>
                      <div class="mono" style="font-size:10px;color:var(--muted);">${esc(a.asset_id)}</div>
                    </td>
                    <td class="mono">${esc(a.asset_type)}</td>
                    <td><span class="badge info">${esc(a.data_layer)}</span></td>
                    <td class="mono">${esc(a.data_format)}</td>
                    <td class="mono">${fmtNum(a.logical_record_count)}</td>
                    <td class="mono">${fmtBytes(a.physical_size_bytes)}</td>
                    <td>${badge(a.availability_status === "available" ? "ok" : a.availability_status === "degraded" ? "warn" : ["unknown", "not_configured", "empty"].includes(a.availability_status) ? "info" : "error", a.availability_status)}</td>
                    <td>${badge(a.freshness_status === "current" ? "ok" : ["unknown", "empty", "not_applicable"].includes(a.freshness_status) ? "info" : "warn", a.freshness_status)}</td>
                  </tr>`
                    )
                    .join("")
                : `<tr><td colspan="8" class="empty">No matching assets found.</td></tr>`
            }
          </tbody>
        </table>
      </div>
      <div class="row" style="justify-content:space-between;margin-top:12px;">
        <button id="cat-prev" class="btn-subtle" ${offset <= 0 ? "disabled" : ""}>← Previous</button>
        <button id="cat-next" class="btn-subtle" ${!data.has_more ? "disabled" : ""}>Next →</button>
      </div>
    </div>`;

  const applySearch = (nextOffset = 0) => {
    const next = new URLSearchParams({ tab: "inventory", sort_by: body.querySelector("#cat-sort").value, sort_dir: body.querySelector("#cat-sort-dir").value, limit: String(limit), offset: String(nextOffset) });
    for (const input of body.querySelectorAll("[data-filter]")) {
      const value = input.value.trim();
      if (value) next.set(input.dataset.filter, value);
    }
    next.set("limit", body.querySelector("#cat-limit").value);
    location.hash = `#/catalog?${next}`;
  };

  body.querySelector("#cat-apply-btn")?.addEventListener("click", () => applySearch(0));
  body.querySelectorAll("[data-filter]").forEach((input) => input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") applySearch(0);
  }));
  body.querySelector("#cat-prev")?.addEventListener("click", () => applySearch(Math.max(0, offset - limit)));
  body.querySelector("#cat-next")?.addEventListener("click", () => applySearch(offset + limit));
  body.querySelectorAll(".cat-asset-row").forEach((row) => {
    row.addEventListener("click", () => {
      const next = new URLSearchParams(params);
      next.set("asset", row.dataset.id);
      location.hash = `#/catalog?${next}`;
    });
  });
}

async function renderAssetDetail(body, assetId, params) {
  const detail = await catalogGet(`/api/v1/catalog/assets/${encodeURIComponent(assetId)}/detail`);
  const a = detail.asset;

  const backParams = new URLSearchParams(params);
  backParams.delete("asset");

  body.innerHTML = `
    <div class="row" style="margin-bottom:12px;justify-content:space-between;">
      <button id="cat-back-btn" class="btn-subtle">← Back to Search Results</button>
      <span class="mono" style="font-size:11px;">Collected at: ${esc(a.collected_at)}</span>
    </div>

    <div class="panel" style="margin-bottom:14px;">
      <div class="row section-heading">
        <div>
          <h3 style="margin:0;">${esc(a.name)}</h3>
          <code style="font-size:11px;">${esc(a.asset_id)}</code>
        </div>
        <div class="row" style="gap:6px;">
          ${badge("info", a.data_layer)}
          ${badge(a.availability_status === "available" ? "ok" : "warn", a.availability_status)}
          ${badge(a.freshness_status === "current" ? "ok" : ["unknown", "empty", "not_applicable"].includes(a.freshness_status) ? "info" : "warn", a.freshness_status)}
        </div>
      </div>
      <p class="view-sub">${esc(a.description)}</p>
      <div class="cards">
        <div class="card"><h4>Logical Records</h4><div class="value mono">${fmtNum(a.logical_record_count)}</div></div>
        <div class="card"><h4>Physical Rows</h4><div class="value mono">${fmtNum(a.physical_row_count)}</div></div>
        <div class="card"><h4>Physical Size</h4><div class="value mono">${fmtBytes(a.physical_size_bytes)}</div></div>
        <div class="card"><h4>Schema / Contract</h4><div class="value mono" style="font-size:14px;">${esc(a.schema_version || "unavailable")} / ${esc(a.contract_version || "—")}</div></div>
      </div>
    </div>

    <div class="admin-tabs-nav" id="cat-detail-tabs">
      <button class="admin-tab-btn active" data-dtab="dtab-schema">Schema</button>
      <button class="admin-tab-btn" data-dtab="dtab-profile">Data Profile</button>
      <button class="admin-tab-btn" data-dtab="dtab-preview">Record Preview</button>
      <button class="admin-tab-btn" data-dtab="dtab-ontology">Ontology Mapping</button>
      <button class="admin-tab-btn" data-dtab="dtab-quality">Quality</button>
      <button class="admin-tab-btn" data-dtab="dtab-snapshots">Snapshots (${detail.snapshots.length})</button>
      <button class="admin-tab-btn" data-dtab="dtab-lineage">Lineage</button>
    </div>

    <div id="dtab-schema" class="admin-tab-pane active panel">
      <h4>Schema Fields (${(a.schema_fields || []).length})</h4>
      ${
        (a.schema_fields || []).length
        ? `<table class="data"><thead><tr><th>Field</th><th>Physical Type</th><th>Logical Type</th><th>Nullable</th><th>Semantic Type</th><th>Description</th></tr></thead><tbody>
              ${a.schema_fields.map((f) => `<tr><td class="mono">${esc(f.name)}</td><td class="mono">${esc(f.physical_type || "unknown")}</td><td class="mono">${esc(f.logical_type || "unknown")}</td><td>${f.nullable === undefined ? "unknown" : f.nullable ? "yes" : "no"}</td><td class="mono">${esc(f.semantic_type || f.mapped_iri || "unknown")}</td><td>${esc(f.description || "—")}</td></tr>`).join("")}
            </tbody></table>`
          : `<p class="empty">Schema fields are not explicitly declared for this format (${esc(a.data_format)}).</p>`
      }
    </div>

    <div id="dtab-profile" class="admin-tab-pane panel">
      <div class="row section-heading">
        <h4>Statistical Data Profile</h4>
        <button id="cat-run-profile" class="btn-primary">Compute / Refresh Profile</button>
      </div>
      <div id="cat-profile-out">${detail.profile ? renderProfileHtml(detail.profile) : '<p class="empty">Profile not computed yet. Click "Compute / Refresh Profile" (bounded sample).</p>'}</div>
    </div>

    <div id="dtab-preview" class="admin-tab-pane panel">
      <div class="row section-heading" style="flex-wrap:wrap;align-items:end;">
        <h4>Bounded Record Preview (max 100/page)</h4>
        ${a.asset_type === "read_model" ? `<label>Record type <select id="cat-preview-type" class="input-select"><option value="locations">Locations</option><option value="entities">Entities</option><option value="assertions">Assertions</option></select></label>` : ""}
        <label>Filter field <input id="cat-preview-filter-col" class="input-text" placeholder="field or nested.field" style="width:150px;"></label>
        <label>Operator <select id="cat-preview-operator" class="input-select"><option value="contains">contains</option><option value="eq">=</option><option value="neq">≠</option><option value="gt">&gt;</option><option value="gte">≥</option><option value="lt">&lt;</option><option value="lte">≤</option></select></label>
        <label>Value <input id="cat-preview-filter-val" class="input-text" placeholder="Filter value" style="width:150px;"></label>
        <label>Sort field <input id="cat-preview-sort" class="input-text" placeholder="optional" style="width:140px;"></label>
        <label>Columns <input id="cat-preview-columns" class="input-text" placeholder="field1,field2" style="width:170px;"></label>
        <button id="cat-load-preview" class="btn-primary">Load Preview</button>
      </div>
      <div class="row" style="justify-content:space-between;margin-bottom:8px;">
        <span id="cat-preview-status" class="view-sub"></span>
        <div class="row"><button id="cat-preview-prev" class="btn-subtle" disabled>← Previous</button><button id="cat-preview-next" class="btn-subtle" disabled>Next →</button><button id="cat-preview-export" class="btn-subtle" disabled>Export page JSON</button></div>
      </div>
      <div id="cat-preview-out"><p class="empty">Click "Load Preview" to inspect records safely.</p></div>
    </div>

    <div id="dtab-ontology" class="admin-tab-pane panel">
      <h4>Ontology Mapping &amp; Coverage</h4>
      <p class="view-sub">Eligible Classes: ${detail.ontology_coverage.eligible_classes} · Eligible Properties: ${detail.ontology_coverage.eligible_properties} · Required-property coverage: ${esc(detail.ontology_coverage.required_property_coverage?.status || "unknown")}</p>
      <div class="grid-2">
        <section><h5>Declared classes</h5><div>${(detail.ontology_coverage.declared_mapped_classes || []).map((iri) => `<a class="intelligence-chip mono" href="#/explorer">${esc(iri)}</a>`).join("") || '<p class="empty">No declared class mapping.</p>'}</div></section>
        <section><h5>Observed classes</h5><div>${(detail.ontology_coverage.observed_classes || []).map((iri) => `<a class="intelligence-chip mono" href="#/explorer">${esc(iri)}</a>`).join("") || `<p class="empty">No observed class evidence (${esc(detail.ontology_coverage.canonical_counts_status)}).</p>`}</div></section>
      </div>
      <h5>Declared property mappings</h5>
      <table class="data"><thead><tr><th>Source field</th><th>Canonical property IRI</th><th>Mapping version</th></tr></thead><tbody>
        ${(detail.ontology_coverage.field_mappings || []).flatMap((item) => item.mappings.map((mapping) => `<tr><td class="mono">${esc(mapping.field)}</td><td class="mono">${esc(mapping.ontology_iri)}</td><td>${esc(mapping.mapping_version || "unknown")}</td></tr>`)).join("") || '<tr><td colspan="3" class="empty">No source-field mapping declarations.</td></tr>'}
      </tbody></table>
    </div>

    <div id="dtab-quality" class="admin-tab-pane panel">
      <div class="row section-heading">
        <h4>Dataset Quality &amp; Integrity</h4>
        <button id="cat-run-quality" class="btn-primary">▶ Run Quality Checks</button>
      </div>
      <div id="cat-quality-out">${detail.quality_history.length ? renderQualityHtml(detail.quality_history[0]) : '<p class="empty">Not evaluated yet.</p>'}</div>
    </div>

    <div id="dtab-snapshots" class="admin-tab-pane panel">
      <h4>Snapshots &amp; Versions (${detail.snapshots.length})</h4>
      ${detail.snapshots.length > 1 ? `<div class="row" style="margin-bottom:12px;"><label>Compare <select id="cat-snapshot-left" class="input-select">${detail.snapshots.map((s) => `<option value="${esc(s.snapshot_id)}">${esc(s.snapshot_id)}</option>`).join("")}</select></label><label>with <select id="cat-snapshot-right" class="input-select">${detail.snapshots.map((s, index) => `<option value="${esc(s.snapshot_id)}" ${index === 1 ? "selected" : ""}>${esc(s.snapshot_id)}</option>`).join("")}</select></label><button id="cat-compare-snapshots" class="btn-subtle">Compare metadata</button></div><div id="cat-snapshot-diff"></div>` : ""}
      ${
        detail.snapshots.length
          ? `<table class="data"><thead><tr><th>Snapshot ID</th><th>Kind</th><th>Created</th><th>Parent</th><th>Records</th><th>Size</th><th>Schema / Mapping / Ontology</th><th>Run / Watermark</th><th>Status</th></tr></thead><tbody>
              ${detail.snapshots.map((s) => `<tr><td class="mono">${esc(s.snapshot_id)}</td><td class="mono">${esc(s.metadata?.snapshot_kind || "unknown")}</td><td class="mono">${esc(s.created_at)}</td><td class="mono">${esc(s.parent_snapshot_id || "—")}</td><td class="mono">${fmtNum(s.record_count)}</td><td class="mono">${fmtBytes(s.size_bytes)}</td><td class="mono">${esc([s.schema_version, s.mapping_version, s.ontology_version].filter(Boolean).join(" / ") || "unknown")}</td><td class="mono">${esc([s.ingestion_run_id, s.event_watermark].filter(Boolean).join(" / ") || "—")}</td><td>${badge(s.availability_status === "available" ? "ok" : "warn", s.availability_status)}</td></tr>`).join("")}
            </tbody></table>`
          : `<p class="empty">No historical manifest snapshots recorded for this dataset.</p>`
      }
    </div>

    <div id="dtab-lineage" class="admin-tab-pane panel">
      <div class="row section-heading"><h4>Lineage &amp; Dependencies</h4><label>Direction <select id="cat-lineage-direction" class="input-select"><option value="both">Both</option><option value="upstream">Upstream</option><option value="downstream">Downstream</option></select></label><label>Depth <select id="cat-lineage-depth" class="input-select">${[1,2,3,4,5,6].map((depth) => `<option value="${depth}" ${depth === 3 ? "selected" : ""}>${depth}</option>`).join("")}</select></label><button id="cat-lineage-expand" class="btn-subtle">Expand graph</button></div>
      <p id="cat-lineage-summary" class="view-sub">Nodes: ${detail.lineage.nodes.length} · Edges: ${detail.lineage.edges.length}${detail.lineage.truncated ? " · bounded result" : ""}</p>
      <div id="cat-lineage-graph" class="table-wrap" style="overflow:auto;margin:10px 0;"></div>
      <table class="data">
        <thead><tr><th>Upstream</th><th>Relationship</th><th>Downstream</th><th>Granularity / Completeness</th><th>Run / Mapping version</th><th>Recorded</th><th>Evidence</th></tr></thead>
        <tbody id="cat-lineage-edge-rows">
          ${detail.lineage.edges.map((e) => `<tr><td class="mono">${esc(e.upstream_id)}</td><td>${badge("info", e.relationship_type)}</td><td class="mono">${esc(e.downstream_id)}</td><td>${esc(e.granularity)} / ${esc(e.completeness)}</td><td class="mono">${esc([e.ingestion_run_id, e.mapping_version].filter(Boolean).join(" / ") || "—")}</td><td class="mono">${esc(e.recorded_at || "unknown")}</td><td class="mono" style="font-size:11px;">${esc(e.evidence_ref || "unknown")}</td></tr>`).join("") || `<tr><td colspan="7" class="empty">No evidence-backed lineage edges recorded.</td></tr>`}
        </tbody>
      </table>
    </div>`;

  body.querySelector("#cat-back-btn")?.addEventListener("click", () => {
    location.hash = `#/catalog?${backParams}`;
  });

  body.querySelectorAll("#cat-detail-tabs .admin-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      body.querySelectorAll("#cat-detail-tabs .admin-tab-btn").forEach((b) => b.classList.remove("active"));
      body.querySelectorAll(".admin-tab-pane").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      body.querySelector(`#${btn.dataset.dtab}`)?.classList.add("active");
    });
  });

  body.querySelector("#cat-run-profile")?.addEventListener("click", handleCatalogAction(async () => {
    const prof = await catalogPost(`/api/v1/catalog/assets/${encodeURIComponent(assetId)}/profile?force=true`, {});
    body.querySelector("#cat-profile-out").innerHTML = renderProfileHtml(prof);
    showToast(`Profile computed (${prof.stat_mode})`, "ok");
  }));

  let previewOffset = 0;
  let latestPreview = null;
  const loadPreview = async (nextOffset = 0) => {
    const query = new URLSearchParams({ limit: "100", offset: String(nextOffset) });
    const recordType = body.querySelector("#cat-preview-type")?.value;
    const filterColumn = body.querySelector("#cat-preview-filter-col")?.value.trim();
    const filterValue = body.querySelector("#cat-preview-filter-val")?.value;
    const sortBy = body.querySelector("#cat-preview-sort")?.value.trim();
    const columns = body.querySelector("#cat-preview-columns")?.value.trim();
    if (recordType) query.set("record_type", recordType);
    if (filterColumn) query.set("filter_col", filterColumn);
    if (filterValue) query.set("filter_val", filterValue);
    if (filterColumn && filterValue) query.set("filter_operator", body.querySelector("#cat-preview-operator").value);
    if (sortBy) query.set("sort_by", sortBy);
    if (columns) query.set("columns", columns);
    const prev = await catalogGet(`/api/v1/catalog/assets/${encodeURIComponent(assetId)}/preview?${query}`);
    latestPreview = prev;
    previewOffset = prev.offset;
    const out = body.querySelector("#cat-preview-out");
    body.querySelector("#cat-preview-status").textContent = `Rows ${prev.returned}; total ${fmtNum(prev.total_available)}; ${prev.preview_status}; filter ${prev.filter_scope}; sort ${prev.sort_scope}${prev.truncated_by_byte_limit ? "; response clipped at 512 KB" : ""}`;
    body.querySelector("#cat-preview-prev").disabled = previewOffset <= 0;
    body.querySelector("#cat-preview-next").disabled = prev.has_more !== true;
    body.querySelector("#cat-preview-export").disabled = prev.records.length === 0;
    if (!prev.records.length) {
      out.innerHTML = `<p class="empty">No previewable records available for this dataset.</p>`;
      return prev;
    }
    const cols = Object.keys(prev.records[0]);
    out.innerHTML = `
      <p class="view-sub">Showing ${prev.returned} records (format: ${esc(prev.data_format)}) · selected columns: ${esc(prev.selected_columns.join(", ") || "all")}</p>
      <div class="table-wrap" style="max-height:380px;">
        <table class="data">
          <thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
          <tbody>
            ${prev.records
              .map(
                (r) => `<tr>${cols
                  .map((c) => {
                    const v = r[c];
                    const txt = JSON.stringify(v, null, 2) ?? "null";
                    const entityLink = c === "entity_id" && typeof v === "string" ? `<a class="link-button" href="#/intelligence?q=${encodeURIComponent(v)}">Entity 360°</a>` : "";
                    return `<td style="font-size:11px;max-width:300px;vertical-align:top;"><div class="mono" style="max-height:60px;overflow:auto;white-space:pre-wrap;">${esc(txt.slice(0, 1000))}${txt.length > 1000 ? "…" : ""}</div><div class="row" style="gap:4px;margin-top:4px;"><button type="button" class="btn-subtle cat-preview-copy" data-row="${prev.records.indexOf(r)}" data-field="${esc(c)}">Copy</button>${entityLink}</div><details><summary>Record detail</summary><pre style="max-width:420px;white-space:pre-wrap;overflow:auto;">${esc(txt)}</pre></details></td>`;
                  })
                  .join("")}</tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>`;
    out.querySelectorAll(".cat-preview-copy").forEach((button) => button.addEventListener("click", handleCatalogAction(async () => {
      const row = latestPreview?.records[Number(button.dataset.row)];
      if (!row || !(button.dataset.field in row)) return;
      await navigator.clipboard.writeText(JSON.stringify(row[button.dataset.field], null, 2));
      showToast("Value copied", "ok");
    })));
    return prev;
  };

  body.querySelector("#cat-load-preview")?.addEventListener("click", handleCatalogAction(() => loadPreview(0)));
  body.querySelector("#cat-preview-prev")?.addEventListener("click", handleCatalogAction(() => loadPreview(Math.max(0, previewOffset - 100))));
  body.querySelector("#cat-preview-next")?.addEventListener("click", handleCatalogAction(() => loadPreview(previewOffset + 100)));
  body.querySelector("#cat-preview-export")?.addEventListener("click", () => {
    if (!latestPreview?.records.length) return;
    const blob = new Blob([latestPreview.records.map((row) => JSON.stringify(row)).join("\n") + "\n"], { type: "application/x-ndjson" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${assetId.replace(/[^A-Za-z0-9._-]/g, "_")}-preview.jsonl`;
    link.click();
    URL.revokeObjectURL(url);
  });

  body.querySelector("#cat-compare-snapshots")?.addEventListener("click", handleCatalogAction(async () => {
    const left = body.querySelector("#cat-snapshot-left").value;
    const right = body.querySelector("#cat-snapshot-right").value;
    const out = body.querySelector("#cat-snapshot-diff");
    if (!left || !right || left === right) {
      out.innerHTML = '<p class="empty">Choose two different snapshots to compare.</p>';
      return;
    }
    const qs = new URLSearchParams({ left, right });
    const comparison = await catalogGet(`/api/v1/catalog/snapshots/compare?${qs}`);
    out.innerHTML = `<p class="view-sub">${esc(comparison.comparison_granularity)} comparison · record delta ${fmtNum(comparison.deltas.record_count_delta)} · size delta ${fmtBytes(comparison.deltas.size_bytes_delta)} · schema changed ${comparison.deltas.schema_changed ?? "unknown"} · ontology changed ${comparison.deltas.ontology_changed ?? "unknown"} · checksum changed ${comparison.deltas.checksum_changed ?? "unknown"}</p>`;
  }));

  body.querySelector("#cat-lineage-expand")?.addEventListener("click", handleCatalogAction(async () => {
    const direction = body.querySelector("#cat-lineage-direction").value;
    const depth = body.querySelector("#cat-lineage-depth").value;
    const graph = await catalogGet(`/api/v1/catalog/assets/${encodeURIComponent(assetId)}/lineage?direction=${direction}&depth=${depth}`);
    renderLineageGraph(body, graph, params);
  }));
  renderLineageGraph(body, detail.lineage, params);

  body.querySelector("#cat-run-quality")?.addEventListener("click", handleCatalogAction(async () => {
    const rep = await catalogPost(`/api/v1/catalog/assets/${encodeURIComponent(assetId)}/quality`, {});
    body.querySelector("#cat-quality-out").innerHTML = renderQualityHtml(rep);
    showToast(`Quality evaluated: ${rep.overall_status}`, rep.overall_status === "failed" ? "error" : "ok");
  }));
}

function renderLineageGraph(body, graph, params) {
  const nodes = graph.nodes || [];
  const edges = graph.edges || [];
  const graphBox = body.querySelector("#cat-lineage-graph");
  const summary = body.querySelector("#cat-lineage-summary");
  if (!graphBox || !summary) return;
  summary.textContent = `Nodes: ${nodes.length} · Edges: ${edges.length}${graph.truncated ? " · result capped for safe traversal" : ""}`;
  if (!nodes.length) {
    graphBox.innerHTML = '<p class="empty">No visible lineage nodes.</p>';
  } else {
    const columns = Math.min(4, Math.max(1, nodes.length));
    const rows = Math.ceil(nodes.length / columns);
    const width = columns * 230 + 30;
    const height = rows * 88 + 30;
    const positions = new Map(nodes.map((node, index) => [
      node.id,
      { x: 15 + (index % columns) * 230, y: 15 + Math.floor(index / columns) * 88 },
    ]));
    const svgEdges = edges.map((edge) => {
      const from = positions.get(edge.upstream_id);
      const to = positions.get(edge.downstream_id);
      if (!from || !to) return "";
      const x1 = from.x + 195;
      const y1 = from.y + 30;
      const x2 = to.x;
      const y2 = to.y + 30;
      return `<path d="M ${x1} ${y1} C ${x1 + 35} ${y1}, ${x2 - 35} ${y2}, ${x2} ${y2}" fill="none" stroke="#38bdf8" stroke-opacity=".7" stroke-width="2" marker-end="url(#catalog-arrow)"><title>${esc(edge.relationship_type)}</title></path>`;
    }).join("");
    const svgNodes = nodes.map((node) => {
      const pos = positions.get(node.id);
      return `<g class="cat-lineage-node" data-id="${esc(node.id)}" tabindex="0" role="button" aria-label="Open ${esc(node.name)}" transform="translate(${pos.x},${pos.y})" style="cursor:pointer"><rect width="195" height="60" rx="8" fill="#0d1520" stroke="#38bdf8"/><text x="10" y="22" fill="#e2e8f0" font-size="12" font-weight="600">${esc(node.name.slice(0, 26))}</text><text x="10" y="40" fill="#94a3b8" font-size="9">${esc(node.data_layer)} · ${esc(node.asset_type)}</text><title>${esc(node.id)}</title></g>`;
    }).join("");
    graphBox.innerHTML = `<svg width="${width}" height="${height}" role="img" aria-label="Directed data lineage graph"><defs><marker id="catalog-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#38bdf8"/></marker></defs>${svgEdges}${svgNodes}</svg>`;
    graphBox.querySelectorAll(".cat-lineage-node").forEach((element) => {
      const open = () => {
        const next = new URLSearchParams(params);
        next.set("asset", element.dataset.id);
        location.hash = `#/catalog?${next}`;
      };
      element.addEventListener("click", open);
      element.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          open();
        }
      });
    });
  }
  const edgeRows = body.querySelector("#cat-lineage-edge-rows");
  if (edgeRows) {
    edgeRows.innerHTML = edges.map((edge) => `<tr><td class="mono">${esc(edge.upstream_id)}</td><td>${badge("info", edge.relationship_type)}</td><td class="mono">${esc(edge.downstream_id)}</td><td>${esc(edge.granularity)} / ${esc(edge.completeness)}</td><td class="mono">${esc([edge.ingestion_run_id, edge.mapping_version].filter(Boolean).join(" / ") || "—")}</td><td class="mono">${esc(edge.recorded_at || "unknown")}</td><td class="mono" style="font-size:11px;">${esc(edge.evidence_ref || "unknown")}</td></tr>`).join("") || '<tr><td colspan="7" class="empty">No evidence-backed lineage edges recorded.</td></tr>';
  }
}

function renderProfileHtml(prof) {
  return `
    <p class="view-sub">Mode: ${badge("info", prof.stat_mode)} · Sampling: ${esc(prof.sampling_method || "not recorded")} · Records: ${fmtNum(prof.record_count)} · Sample Size: <strong>${fmtNum(prof.sample_size)}</strong> · Duplicates on declared key: ${fmtNum(prof.duplicate_count)} · Profiled At: <span class="mono">${esc(prof.profiled_at)}</span> · Version: <code>${esc((prof.dataset_version || "unknown").slice(0, 16))}</code></p>
    ${
      (prof.fields || []).length
        ? `<table class="data"><thead><tr><th>Field</th><th>Nulls</th><th>Null Ratio</th><th>Distinct in sample</th><th>Numeric summary</th><th>Top values</th></tr></thead><tbody>
            ${prof.fields
              .map(
                (f) => `<tr>
                  <td class="mono">${esc(f.name)}</td>
                  <td class="mono">${f.null_count}</td>
                  <td class="mono">${(f.null_ratio * 100).toFixed(1)}%</td>
                  <td class="mono">${f.distinct_count}</td>
                  <td class="mono">${f.numeric ? `<div>min ${f.numeric.min} · p25 ${f.numeric.quantiles.p25} · median ${f.numeric.quantiles.p50}</div><div>p75 ${f.numeric.quantiles.p75} · p90 ${f.numeric.quantiles.p90} · max ${f.numeric.max}</div><div>mean ${f.numeric.mean} · sd ${f.numeric.stddev}</div><div>10 bins: ${f.numeric.histogram.bins.join(", ")}</div>` : "—"}</td>
                  <td class="mono">${(f.top_values || []).map((entry) => `${esc(entry.value)} (${entry.count})`).join("<br>")}</td>
                </tr>`
              )
              .join("")}
          </tbody></table>`
        : `<p class="empty">No field statistics available.</p>`
    }`;
}

function renderQualityHtml(rep) {
  return `
    <p class="view-sub">Overall: ${rep.policy_version !== "2" ? badge("warn", "legacy result; reevaluate") : badge(rep.overall_status === "passed" ? "ok" : rep.overall_status === "failed" ? "error" : "warn", rep.overall_status)} · Policy: ${esc(rep.policy_version || "legacy_unverified")} · Evaluated: <span class="mono">${esc(rep.evaluated_at)}</span></p>
    <table class="data">
      <thead><tr><th>Check ID</th><th>Category</th><th>Name</th><th>Status</th><th>Affected / Denom</th><th>Time (ms)</th></tr></thead>
      <tbody>
        ${(rep.checks || [])
          .map(
            (c) => `<tr>
              <td class="mono">${esc(c.check_id)}</td>
              <td>${esc(c.category)}</td>
              <td>${esc(c.name)}</td>
              <td>${badge(c.status === "passed" ? "ok" : c.status === "failed" ? "error" : "warn", c.status)}</td>
              <td class="mono">${c.affected_count} / ${c.denominator}</td>
              <td class="mono">${c.execution_ms}</td>
            </tr>`
          )
          .join("")}
      </tbody>
    </table>`;
}

async function renderSourcesTab(body) {
  const data = await catalogGet("/api/v1/catalog/sources");
  body.innerHTML = `
    <div class="panel">
      <div class="row section-heading">
        <h4>Registered Source Contracts (${data.total})</h4>
        <a href="#/crawler" class="btn-subtle" style="text-decoration:none;">Open Crawl Control ↗</a>
      </div>
      <p class="view-sub">This list contains registered source contracts. Crawl Control manages ingestion adapters separately; a configured adapter does not create a source contract.</p>
      <table class="data">
        <thead><tr><th>Source / endpoint</th><th>Schema / storage</th><th>License / redistribution</th><th>Freshness policy</th><th>Availability / freshness</th><th>Latest run</th><th>Contract / history</th></tr></thead>
        <tbody>
          ${(data.sources || []).length
            ? data.sources
            .map(
              (s, index) => `<tr>
                <td class="mono"><strong>${esc(s.source_id)}</strong><div>${esc(s.metadata?.identifier || "unknown")}</div></td>
                <td class="mono">${esc(s.schema_version || "unknown")}<div>${esc(s.metadata?.storage_policy || "unknown")}</div></td>
                <td>${esc(s.metadata?.license || "unknown")}<div>${esc(s.metadata?.redistribution_policy || "unknown")}</div></td>
                <td>${esc(s.metadata?.freshness_policy || "unknown")}</td>
                <td>${badge(s.availability_status === "available" ? "ok" : s.availability_status === "degraded" ? "warn" : "info", s.availability_status)} ${badge(s.freshness_status === "ingestion_failed" ? "error" : ["available", "empty"].includes(s.freshness_status) ? "ok" : "info", s.freshness_status)}</td>
                <td class="mono">${esc(s.metadata?.last_run?.status || "never ingested")}<div>${esc(s.last_ingested_at || "—")}</div></td>
                <td><details><summary>Contract details</summary><div class="catalog-contract"><p><strong>Identifier rules</strong><br>${esc(s.metadata?.identifier_rules || "unknown")}</p><p><strong>Mapping rules</strong><br>${esc(s.metadata?.mapping_rules || "unknown")}</p><p><strong>Data quality checks</strong></p><ul>${(s.metadata?.data_quality_checks || []).map((check) => `<li>${esc(check)}</li>`).join("") || "<li>unknown</li>"}</ul></div><button class="btn-subtle cat-source-runs" data-source-id="${esc(s.source_id)}">Load run history</button><div id="cat-source-runs-${index}"></div></details></td>
              </tr>`
            )
            .join("")
            : '<tr><td colspan="7" class="empty">No source contracts are registered in the catalog.</td></tr>'}
        </tbody>
      </table>
    </div>`;
  body.querySelectorAll(".cat-source-runs").forEach((button) => button.addEventListener("click", async () => {
    const output = button.closest("tr")?.querySelector("[id^='cat-source-runs-']");
    if (!output) return;
    try {
      const query = new URLSearchParams({ source_id: button.dataset.sourceId });
      const result = await catalogGet(`/api/v1/catalog/sources/runs?${query}`);
      output.innerHTML = result.runs.length ? `<table class="data"><thead><tr><th>Run</th><th>Status</th><th>Started</th><th>Finished</th><th>Summary</th></tr></thead><tbody>${result.runs.map((run) => `<tr><td class="mono">${esc(run.run_id)}</td><td>${badge(run.status === "completed" ? "ok" : run.status === "failed" ? "error" : "warn", run.status)}</td><td>${esc(run.started_at || "unknown")}</td><td>${esc(run.finished_at || "unknown")}</td><td class="mono">${esc(JSON.stringify(run.summary || {}))}</td></tr>`).join("")}</tbody></table>` : '<p class="empty">No run history is available for this source.</p>';
    } catch (error) {
      output.innerHTML = `<p class="error-text">${esc(error.message)}</p>`;
    }
  }));
}

async function renderStorageTab(body) {
  const st = await catalogGet("/api/v1/catalog/storage");
  const disk = st.disk || {};
  const usedPct = disk.total_bytes && disk.used_bytes !== null
    ? Math.round((disk.used_bytes / disk.total_bytes) * 100)
    : null;
  const renderBreakdown = (groups, keyLabel) => `
    <table class="data"><thead><tr><th>${keyLabel}</th><th>Objects</th><th>Bytes</th><th>Rows</th><th>Unknown sizes</th><th>Time range</th></tr></thead>
      <tbody>${Object.entries(groups || {}).map(([key, value]) => `<tr><td class="mono">${esc(key)}</td><td>${value.count}</td><td>${fmtBytes(value.bytes)}</td><td>${fmtNum(value.row_count)}</td><td>${value.unknown_size_objects}</td><td class="mono">${esc(value.min_timestamp || "unknown")} – ${esc(value.max_timestamp || "unknown")}</td></tr>`).join("") || `<tr><td colspan="6" class="empty">No ${keyLabel.toLowerCase()} attribution is available.</td></tr>`}</tbody>
    </table>`;
  const renderObjectExamples = (items) => (items || []).map((item) =>
    `<li class="mono">${esc(item.location_key || item.object_id || "unknown object")}</li>`
  ).join("") || "<li>None in the bounded sample.</li>";

  body.innerHTML = `
    <div class="cards" style="margin-bottom:16px;">
      <div class="card"><h4>Unique Physical Objects</h4><div class="value mono">${st.total_unique_objects}</div></div>
      <div class="card"><h4>Registered Bytes</h4><div class="value mono">${fmtBytes(st.total_registered_bytes)}</div></div>
      <div class="card"><h4>Disk Free</h4><div class="value mono">${fmtBytes(disk.free_bytes)}</div><div class="sub">${usedPct === null ? "usage unknown" : `${usedPct}% used`}</div></div>
      <div class="card"><h4>Unknown Sizes</h4><div class="value mono">${st.unknown_size_objects}</div></div>
      <div class="card"><h4>Unknown Registered Bytes</h4><div class="value mono">${st.unknown_registered_objects}</div></div>
      <div class="card"><h4>Missing / Unregistered</h4><div class="value mono">${st.anomalies.missing_count} / ${st.anomalies.unregistered_count}</div><div class="sub">up to ${st.anomalies.examples_limit} examples shown</div></div>
      <div class="card"><h4>Growth Samples</h4><div class="value mono">${st.growth?.history?.length || 0}</div><div class="sub">${esc(st.growth?.status || "unknown")}</div></div>
    </div>
    <div class="grid-2">
      <section class="panel">
        <h4>By Storage Backend</h4>
        ${renderBreakdown(st.by_backend, "Backend")}
      </section>
      <section class="panel">
        <h4>By Data Layer</h4>
        ${renderBreakdown(st.by_layer, "Layer")}
      </section>
      <section class="panel">
        <h4>By Source</h4>
        ${renderBreakdown(st.by_source, "Source")}
      </section>
      <section class="panel">
        <h4>By Partition</h4>
        ${renderBreakdown(st.by_partition, "Partition")}
      </section>
      <section class="panel">
        <h4>By Dataset</h4>
        ${renderBreakdown(st.by_dataset, "Dataset")}
      </section>
      <section class="panel">
        <h4>By Snapshot</h4>
        ${renderBreakdown(st.by_snapshot, "Snapshot")}
      </section>
    </div>`;
  const growth = document.createElement("section");
  growth.className = "panel";
  growth.style.marginTop = "14px";
  growth.innerHTML = `<h4>Daily Storage Growth</h4>${st.growth?.history?.length ? `<table class="data"><thead><tr><th>Date</th><th>Unique objects</th><th>Physical bytes</th><th>Unknown size objects</th></tr></thead><tbody>${st.growth.history.map((point) => `<tr><td class="mono">${esc(point.sample_date)}</td><td>${point.object_count}</td><td>${fmtBytes(point.bytes)}</td><td>${point.unknown_size_objects}</td></tr>`).join("")}</tbody></table>` : '<p class="empty">No daily refresh sample is available yet.</p>'}`;
  body.querySelector(".grid-2")?.after(growth);
  const anomalies = document.createElement("section");
  anomalies.className = "panel";
  anomalies.style.marginTop = "14px";
  anomalies.innerHTML = `<h4>Storage Anomalies and Verification</h4><p class="view-sub">Manifest corruption, checksums, and byte-level verification are reported only when the collector has explicit evidence; catalog refresh does not read full file contents.</p><div class="grid-2"><section><h5>Missing objects (${st.anomalies.missing_count})</h5><ul>${renderObjectExamples(st.anomalies.missing_files)}</ul></section><section><h5>Unregistered objects (${st.anomalies.unregistered_count})</h5><ul>${renderObjectExamples(st.anomalies.unregistered_files)}</ul></section><section><h5>Small Parquet files (${st.anomalies.compaction_candidate_count})</h5><ul>${renderObjectExamples(st.anomalies.compaction_candidates)}</ul></section></div>`;
  growth.after(anomalies);
}

async function renderCoverageTab(body) {
  const cov = await catalogGet("/api/v1/catalog/ontology-coverage");
  const canonicalCountsAvailable = cov.canonical_counts_status === "available";
  const termEvidenceScope = canonicalCountsAvailable
    ? "canonical evidence and scanned RDF assets"
    : "scanned RDF assets only";
  const renderUnknownTerms = (terms, label) => (terms || []).length
    ? terms.map((term) => `<span class="intelligence-chip mono">${esc(term)}</span>`).join("")
    : `<p class="empty">No unmapped ${label} in ${termEvidenceScope}.</p>`;
  const canonicalEvidenceNote = canonicalCountsAvailable
    ? "Canonical counts are available for this source scope."
    : "Canonical counts are unavailable; term lists below show only scanned RDF assets. Enter an authorized scoped token above to include canonical evidence.";

  body.innerHTML = `
    <div class="cards" style="margin-bottom:16px;">
      <div class="card"><h4>Eligible Ontology Classes</h4><div class="value mono">${cov.eligible_classes}</div></div>
      <div class="card"><h4>Eligible Properties</h4><div class="value mono">${cov.eligible_properties}</div></div>
      <div class="card"><h4>Declared Mapped Classes</h4><div class="value mono">${cov.declared_mapped_classes.length}</div></div>
      <div class="card"><h4>Classes Without Declared Mapping</h4><div class="value mono">${cov.unused_class_count}</div></div>
      <div class="card"><h4>Canonical Evidence</h4><div class="value mono">${esc(cov.canonical_counts_status)}</div></div>
    </div>
    <p class="view-sub">${canonicalEvidenceNote}</p>
    <div class="panel">
      <div class="grid-2">
        <section><h4>Declared class IRIs</h4><div class="hud-links-chips">${cov.declared_mapped_classes.map((term) => `<span class="intelligence-chip mono">${esc(term)}</span>`).join("") || '<p class="empty">No declared class mappings.</p>'}</div></section>
        <section><h4>Observed canonical classes</h4><div class="hud-links-chips">${Object.entries(cov.observed_class_counts || {}).map(([term, count]) => `<span class="intelligence-chip mono">${esc(term)} · ${count}</span>`).join("") || `<p class="empty">Counts unavailable (${esc(cov.canonical_counts_status)}).</p>`}</div></section>
      </div>
      <h4>Observed canonical predicates</h4><div class="hud-links-chips">${Object.entries(cov.observed_property_counts || {}).map(([term, count]) => `<span class="intelligence-chip mono">${esc(term)} · ${count}</span>`).join("") || `<p class="empty">Counts unavailable (${esc(cov.canonical_counts_status)}).</p>`}</div>
      <p class="view-sub">RDF evidence: ${cov.rdf_scan.files_scanned} files / ${fmtBytes(cov.rdf_scan.bytes_scanned)} · ${esc(cov.rdf_scan.status)} · required-property coverage ${esc(cov.required_property_coverage.status)}.</p>
      <div class="grid-2"><section><h4>Unmapped semantic classes</h4><div class="hud-links-chips">${renderUnknownTerms(cov.unknown_semantic_types, "classes")}</div></section><section><h4>Unmapped semantic properties</h4><div class="hud-links-chips">${renderUnknownTerms(cov.unknown_semantic_properties, "properties")}</div></section></div>
      <h4>Unmapped source fields (${cov.unmapped_field_count})</h4><table class="data"><thead><tr><th>Asset</th><th>Field</th><th>Physical type</th></tr></thead><tbody>${(cov.unmapped_fields || []).map((item) => `<tr><td class="mono">${esc(item.asset_id)}</td><td class="mono">${esc(item.field)}</td><td>${esc(item.physical_type || "unknown")}</td></tr>`).join("") || '<tr><td colspan="3" class="empty">No unmapped fields found within the bounded scan.</td></tr>'}</tbody></table>
      ${cov.unmapped_fields_truncated || cov.unknown_semantic_terms_truncated ? '<p class="view-sub">Some evidence lists are capped at 500 terms or fields.</p>' : ""}
    </div>`;
}
