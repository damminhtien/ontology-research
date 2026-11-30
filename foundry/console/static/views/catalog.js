/** Production Data Catalog Workspace (/api/v1/catalog).
 * Covers Universal Asset Inventory, Search & Discovery, 8-Section Dataset Detail,
 * Bounded Format-Aware Preview, Source Contracts, Storage Breakdown, Ontology Coverage,
 * Snapshots, Physical/Structural/Semantic Quality, and Lineage Graph.
 */
import { esc, get, post, badge, showToast } from "../api.js";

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
        <button id="cat-tab-inventory" class="btn-subtle ${activeTab === "inventory" && !selectedAsset ? "active" : ""}">📦 Inventory</button>
        <button id="cat-tab-sources" class="btn-subtle ${activeTab === "sources" ? "active" : ""}">🔌 Sources</button>
        <button id="cat-tab-storage" class="btn-subtle ${activeTab === "storage" ? "active" : ""}">💾 Storage</button>
        <button id="cat-tab-coverage" class="btn-subtle ${activeTab === "coverage" ? "active" : ""}">📐 Coverage</button>
        <button id="cat-refresh-btn" class="btn-primary">↻ Refresh Metadata</button>
      </div>
    </div>
    <div id="cat-body"></div>`;

  const body = view.querySelector("#cat-body");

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
  view.querySelector("#cat-refresh-btn")?.addEventListener("click", async () => {
    const res = await post("/api/v1/catalog/refresh", {});
    showToast(`Refreshed ${res.assets} assets & ${res.storage_objects} storage objects`, "ok");
    renderCatalog(view, params);
  });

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
}

async function renderInventoryTab(body, params) {
  const q = params.get("q") || "";
  const assetType = params.get("asset_type") || "";
  const dataLayer = params.get("data_layer") || "";
  const sortBy = params.get("sort_by") || "name";
  const offset = Number(params.get("offset") || 0);
  const limit = 50;

  const qs = new URLSearchParams({ q, limit, offset, sort_by: sortBy });
  if (assetType) qs.set("asset_type", assetType);
  if (dataLayer) qs.set("data_layer", dataLayer);

  const data = await get(`/api/v1/catalog/assets?${qs}`);

  body.innerHTML = `
    <div class="panel" style="margin-bottom:14px;">
      <div class="row" style="gap:10px;flex-wrap:wrap;">
        <input id="cat-q" value="${esc(q)}" placeholder="Search name, source, schema field, IRI, tag…" class="input-text" style="flex:1;min-width:220px;">
        <select id="cat-type" class="input-select">
          <option value="">All Asset Types</option>
          ${["data_source", "canonical_event_log", "parquet_dataset", "read_model", "ontology_module", "rdf_dataset", "reference_dataset"]
            .map((t) => `<option value="${t}" ${assetType === t ? "selected" : ""}>${t}</option>`)
            .join("")}
        </select>
        <select id="cat-layer" class="input-select">
          <option value="">All Layers</option>
          ${["source", "canonical_log", "lake", "projection", "ontology", "semantic", "reference"]
            .map((l) => `<option value="${l}" ${dataLayer === l ? "selected" : ""}>${l}</option>`)
            .join("")}
        </select>
        <select id="cat-sort" class="input-select">
          <option value="name" ${sortBy === "name" ? "selected" : ""}>Sort: Name</option>
          <option value="record_count" ${sortBy === "record_count" ? "selected" : ""}>Sort: Records</option>
          <option value="size_bytes" ${sortBy === "size_bytes" ? "selected" : ""}>Sort: Size</option>
          <option value="updated_at" ${sortBy === "updated_at" ? "selected" : ""}>Sort: Updated</option>
        </select>
        <button id="cat-apply-btn" class="btn-primary">Search</button>
      </div>
    </div>

    <div class="panel">
      <div class="row section-heading">
        <h4>Discovered &amp; Registered Assets (${data.total})</h4>
        <span class="mono">Showing ${data.items.length} of ${data.total}</span>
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
                    <td>${badge(a.availability_status === "available" ? "ok" : a.availability_status === "degraded" ? "warn" : "error", a.availability_status)}</td>
                    <td>${badge(a.freshness_status === "available" ? "ok" : "warn", a.freshness_status)}</td>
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
    const next = new URLSearchParams({
      tab: "inventory",
      q: body.querySelector("#cat-q").value.trim(),
      asset_type: body.querySelector("#cat-type").value,
      data_layer: body.querySelector("#cat-layer").value,
      sort_by: body.querySelector("#cat-sort").value,
      offset: String(nextOffset),
    });
    location.hash = `#/catalog?${next}`;
  };

  body.querySelector("#cat-apply-btn")?.addEventListener("click", () => applySearch(0));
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
  const detail = await get(`/api/v1/catalog/assets/${encodeURIComponent(assetId)}/detail`);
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
        </div>
      </div>
      <p class="view-sub">${esc(a.description)}</p>
      <div class="cards">
        <div class="card"><h4>Logical Records</h4><div class="value mono">${fmtNum(a.logical_record_count)}</div></div>
        <div class="card"><h4>Physical Rows</h4><div class="value mono">${fmtNum(a.physical_row_count)}</div></div>
        <div class="card"><h4>Physical Size</h4><div class="value mono">${fmtBytes(a.physical_size_bytes)}</div></div>
        <div class="card"><h4>Schema / Contract</h4><div class="value mono" style="font-size:14px;">${esc(a.schema_version || "unavailable")}</div></div>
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
          ? `<table class="data"><thead><tr><th>Field</th><th>Physical Type</th><th>Logical Type</th></tr></thead><tbody>
              ${a.schema_fields.map((f) => `<tr><td class="mono">${esc(f.name)}</td><td class="mono">${esc(f.physical_type)}</td><td class="mono">${esc(f.logical_type)}</td></tr>`).join("")}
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
      <div class="row section-heading">
        <h4>Bounded Record Preview (max 100/page)</h4>
        <button id="cat-load-preview" class="btn-primary">Load Preview</button>
      </div>
      <div id="cat-preview-out"><p class="empty">Click "Load Preview" to inspect records safely.</p></div>
    </div>

    <div id="dtab-ontology" class="admin-tab-pane panel">
      <h4>Ontology Mapping &amp; Coverage</h4>
      <p class="view-sub">Eligible Classes: ${detail.ontology_coverage.eligible_classes} · Eligible Properties: ${detail.ontology_coverage.eligible_properties}</p>
      <div>Mapped Classes: ${esc((detail.ontology_coverage.declared_mapped_classes || []).join(", ") || "unknown / none declared")}</div>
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
      ${
        detail.snapshots.length
          ? `<table class="data"><thead><tr><th>Snapshot ID</th><th>Created</th><th>Records</th><th>Size</th><th>Version</th></tr></thead><tbody>
              ${detail.snapshots.map((s) => `<tr><td class="mono">${esc(s.snapshot_id)}</td><td class="mono">${esc(s.created_at)}</td><td class="mono">${fmtNum(s.record_count)}</td><td class="mono">${fmtBytes(s.size_bytes)}</td><td class="mono">${esc(s.schema_version || s.ontology_version || "—")}</td></tr>`).join("")}
            </tbody></table>`
          : `<p class="empty">No historical manifest snapshots recorded for this dataset.</p>`
      }
    </div>

    <div id="dtab-lineage" class="admin-tab-pane panel">
      <h4>Lineage &amp; Dependencies</h4>
      <p class="view-sub">Nodes: ${detail.lineage.nodes.length} · Edges: ${detail.lineage.edges.length}</p>
      <table class="data">
        <thead><tr><th>Upstream</th><th>Relationship</th><th>Downstream</th><th>Completeness</th><th>Evidence</th></tr></thead>
        <tbody>
          ${detail.lineage.edges.map((e) => `<tr><td class="mono">${esc(e.upstream_id)}</td><td>${badge("info", e.relationship_type)}</td><td class="mono">${esc(e.downstream_id)}</td><td>${esc(e.completeness)}</td><td class="mono" style="font-size:11px;">${esc(e.evidence_ref || "—")}</td></tr>`).join("") || `<tr><td colspan="5" class="empty">No lineage edges recorded.</td></tr>`}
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

  body.querySelector("#cat-run-profile")?.addEventListener("click", async () => {
    const prof = await post(`/api/v1/catalog/assets/${encodeURIComponent(assetId)}/profile?force=true`, {});
    body.querySelector("#cat-profile-out").innerHTML = renderProfileHtml(prof);
    showToast(`Profile computed (${prof.stat_mode})`, "ok");
  });

  body.querySelector("#cat-load-preview")?.addEventListener("click", async () => {
    const prev = await get(`/api/v1/catalog/assets/${encodeURIComponent(assetId)}/preview?limit=100`);
    const out = body.querySelector("#cat-preview-out");
    if (!prev.records.length) {
      out.innerHTML = `<p class="empty">No previewable records available for this dataset.</p>`;
      return;
    }
    const cols = Object.keys(prev.records[0]);
    out.innerHTML = `
      <p class="view-sub">Showing ${prev.returned} records (format: ${esc(prev.data_format)})${prev.truncated_by_byte_limit ? " · truncated at 512KB limit" : ""}</p>
      <div class="table-wrap" style="max-height:380px;">
        <table class="data">
          <thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
          <tbody>
            ${prev.records
              .map(
                (r) => `<tr>${cols
                  .map((c) => {
                    const v = r[c];
                    const txt = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v ?? "null");
                    return `<td class="mono" style="font-size:11px;max-width:260px;overflow:hidden;text-overflow:ellipsis;">${esc(txt)}</td>`;
                  })
                  .join("")}</tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>`;
  });

  body.querySelector("#cat-run-quality")?.addEventListener("click", async () => {
    const rep = await post(`/api/v1/catalog/assets/${encodeURIComponent(assetId)}/quality`, {});
    body.querySelector("#cat-quality-out").innerHTML = renderQualityHtml(rep);
    showToast(`Quality evaluated: ${rep.overall_status}`, rep.overall_status === "failed" ? "error" : "ok");
  });
}

function renderProfileHtml(prof) {
  return `
    <p class="view-sub">Mode: ${badge("info", prof.stat_mode)} · Sample Size: <strong>${fmtNum(prof.sample_size)}</strong> · Profiled At: <span class="mono">${esc(prof.profiled_at)}</span></p>
    ${
      (prof.fields || []).length
        ? `<table class="data"><thead><tr><th>Field</th><th>Nulls</th><th>Null Ratio</th><th>Distinct</th><th>Numeric (Min / Max / Mean)</th></tr></thead><tbody>
            ${prof.fields
              .map(
                (f) => `<tr>
                  <td class="mono">${esc(f.name)}</td>
                  <td class="mono">${f.null_count}</td>
                  <td class="mono">${(f.null_ratio * 100).toFixed(1)}%</td>
                  <td class="mono">${f.distinct_count}</td>
                  <td class="mono">${f.numeric ? `${f.numeric.min} / ${f.numeric.max} / ${f.numeric.mean}` : "—"}</td>
                </tr>`
              )
              .join("")}
          </tbody></table>`
        : `<p class="empty">No field statistics available.</p>`
    }`;
}

function renderQualityHtml(rep) {
  return `
    <p class="view-sub">Overall: ${badge(rep.overall_status === "passed" ? "ok" : rep.overall_status === "failed" ? "error" : "warn", rep.overall_status)} · Evaluated: <span class="mono">${esc(rep.evaluated_at)}</span></p>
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
  const data = await get("/api/v1/catalog/sources");
  body.innerHTML = `
    <div class="panel">
      <div class="row section-heading">
        <h4>Registered Source Contracts (${data.total})</h4>
        <a href="#/crawler" class="btn-subtle" style="text-decoration:none;">Open Crawl Control ↗</a>
      </div>
      <table class="data">
        <thead><tr><th>Source ID</th><th>Schema</th><th>License</th><th>Redistribution</th><th>Freshness Policy</th><th>Status</th></tr></thead>
        <tbody>
          ${(data.sources || [])
            .map(
              (s) => `<tr>
                <td class="mono"><strong>${esc(s.source_id)}</strong></td>
                <td class="mono">${esc(s.schema_version)}</td>
                <td>${esc(s.metadata?.license || "—")}</td>
                <td>${esc(s.metadata?.redistribution_policy || "—")}</td>
                <td class="mono">${esc(s.metadata?.freshness_policy || "—")}</td>
                <td>${badge(s.freshness_status === "available" ? "ok" : s.freshness_status === "ingestion_failed" ? "error" : "warn", s.freshness_status)}</td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>`;
}

async function renderStorageTab(body) {
  const st = await get("/api/v1/catalog/storage");
  const disk = st.disk || {};
  const usedPct = disk.total_bytes ? Math.round((disk.used_bytes / disk.total_bytes) * 100) : 0;

  body.innerHTML = `
    <div class="cards" style="margin-bottom:16px;">
      <div class="card"><h4>Unique Physical Objects</h4><div class="value mono">${st.total_unique_objects}</div></div>
      <div class="card"><h4>Registered Bytes</h4><div class="value mono">${fmtBytes(st.total_registered_bytes)}</div></div>
      <div class="card"><h4>Disk Free</h4><div class="value mono">${fmtBytes(disk.free_bytes)}</div><div class="sub">${usedPct}% used</div></div>
      <div class="card"><h4>Missing / Unregistered</h4><div class="value mono">${st.anomalies.missing_files.length} / ${st.anomalies.unregistered_files.length}</div></div>
    </div>
    <div class="grid-2">
      <section class="panel">
        <h4>By Storage Backend</h4>
        <table class="data">
          <thead><tr><th>Backend</th><th>Objects</th><th>Bytes</th></tr></thead>
          <tbody>${Object.entries(st.by_backend || {}).map(([k, v]) => `<tr><td class="mono">${esc(k)}</td><td class="mono">${v.count}</td><td class="mono">${fmtBytes(v.bytes)}</td></tr>`).join("")}</tbody>
        </table>
      </section>
      <section class="panel">
        <h4>By Data Layer</h4>
        <table class="data">
          <thead><tr><th>Layer</th><th>Objects</th><th>Bytes</th></tr></thead>
          <tbody>${Object.entries(st.by_layer || {}).map(([k, v]) => `<tr><td class="mono">${esc(k)}</td><td class="mono">${v.count}</td><td class="mono">${fmtBytes(v.bytes)}</td></tr>`).join("")}</tbody>
        </table>
      </section>
    </div>`;
}

async function renderCoverageTab(body) {
  const cov = await get("/api/v1/catalog/ontology-coverage");
  body.innerHTML = `
    <div class="cards" style="margin-bottom:16px;">
      <div class="card"><h4>Eligible Ontology Classes</h4><div class="value mono">${cov.eligible_classes}</div></div>
      <div class="card"><h4>Eligible Properties</h4><div class="value mono">${cov.eligible_properties}</div></div>
      <div class="card"><h4>Declared Mapped Classes</h4><div class="value mono">${cov.declared_mapped_classes.length}</div></div>
      <div class="card"><h4>Unused Classes</h4><div class="value mono">${cov.unused_class_count}</div></div>
    </div>
    <div class="panel">
      <h4>Mapped Canonical IRIs</h4>
      <div class="hud-links-chips">
        ${cov.declared_mapped_classes.map((c) => `<span class="intelligence-chip mono">${esc(c)}</span>`).join("") || '<p class="empty">No mapped classes declared yet.</p>'}
      </div>
    </div>`;
}
