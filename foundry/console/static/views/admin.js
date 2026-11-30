/** Admin view: Token-gated write operations, review queue triage, visual merge studio,
 * quality gate runners, event audit stream, and maintenance controls.
 */
import { esc, get, post, badge, showToast, copyToClipboard } from "../api.js";
import * as maplibregl from "maplibre-gl";
import { addLocalOsmOverlay, createTacticalMap } from "./maplibre_engine.js";

const TOKEN_KEY = "foundry.admin.token";

export async function renderAdmin(viewEl) {
  let localSession = false;
  try {
    const session = await post("/api/crawler/session", {});
    localSession = session.authenticated === true;
  } catch {
    localSession = false;
  }
  if (localSession) sessionStorage.removeItem(TOKEN_KEY);

  viewEl._cleanup = () => {
    const container = document.getElementById("admin-mini-map");
    const map = container?._maplibre_map;
    if (map) {
      map.remove();
      delete container._maplibre_map;
    }
  };

  viewEl.innerHTML = `
    <div class="admin-portal-wrapper">
      <!-- Admin Top Status Bar -->
      <div class="admin-top-bar panel">
        <div class="admin-top-info">
          <div class="admin-title">
            <span class="pulse-dot green"></span>
            <strong>Ontology Administration & Correction Center</strong>
          </div>
          <p class="view-sub">All mutations append audited events to the production event log with actor tracking (ADR-0002).</p>
        </div>
        <div class="admin-auth-pill">
          ${localSession
            ? `<span class="badge ok">🔒 Local browser session active</span>`
            : `<div class="token-input-group">
                 <input id="admin-token" type="password" placeholder="Admin token ($FOUNDRY_CONSOLE_TOKEN)"
                        value="${esc(sessionStorage.getItem(TOKEN_KEY) ?? "")}" class="token-input">
                 <button id="admin-save-token" class="btn-subtle">Save</button>
               </div>`}
        </div>
      </div>

      <!-- Admin Tabs Navigation -->
      <div class="admin-tabs-nav">
        <button class="admin-tab-btn active" data-tab="tab-review">📑 Review Queue (<span id="tab-review-count">0</span>)</button>
        <button class="admin-tab-btn" data-tab="tab-analytics">📊 Analytics & Export</button>
        <button class="admin-tab-btn" data-tab="tab-studio">🔀 Merge & Split Studio</button>
        <button class="admin-tab-btn" data-tab="tab-map">🗺️ Geospatial Tracker</button>
        <button class="admin-tab-btn" data-tab="tab-universe">🪐 3D Universe</button>
        <button class="admin-tab-btn" data-tab="tab-quality">🛡️ SHACL & Quality</button>
        <button class="admin-tab-btn" data-tab="tab-audit">📜 Audit Stream</button>
        <button class="admin-tab-btn" data-tab="tab-maintenance">⚙️ Maintenance</button>
      </div>

      <!-- Tab Content Area -->
      <div class="admin-tab-content">
        <!-- TAB 1: REVIEW QUEUE -->
        <section id="tab-review" class="admin-tab-pane active">
          <div class="panel-section-header">
            <div>
              <h3>Resolution Review Queue (<code>ResolutionReviewQueued</code>)</h3>
              <p class="view-sub">Ambiguous entity references and unconfirmed identity candidates requiring human review.</p>
            </div>
            <button id="btn-refresh-review" class="btn-primary">↻ Refresh Queue</button>
          </div>
          <div id="review-queue-cards" class="review-queue-grid">
            <p class="view-sub">Loading review queue…</p>
          </div>
        </section>

        <!-- TAB 2: ANALYTICS & EXPORT -->
        <section id="tab-analytics" class="admin-tab-pane">
          <div class="panel-section-header">
            <div>
              <h3>Ontology Telemetry, Timeseries & Snapshot Export</h3>
              <p class="view-sub">Live event ingestion dynamics, entity type distribution, and geospatial conflict ratio.</p>
            </div>
            <div class="row">
              <button id="btn-refresh-analytics" class="btn-subtle">↻ Refresh</button>
              <button id="btn-export-json" class="btn-subtle">⬇ Export JSON</button>
              <button id="btn-export-geojson" class="btn-primary">⬇ Export GeoJSON</button>
            </div>
          </div>
          <div id="analytics-kpi-cards" class="cards" style="margin-bottom:16px;"></div>
          <div class="grid-2">
            <div class="panel">
              <h4>Event Ingestion Timeline</h4>
              <div id="analytics-timeline-chart" class="d3-chart-box"></div>
            </div>
            <div class="panel">
              <h4>Entity Type Breakdown</h4>
              <div id="analytics-entity-chart" class="d3-chart-box"></div>
            </div>
          </div>
        </section>

        <!-- TAB 3: MERGE & SPLIT STUDIO -->
        <section id="tab-studio" class="admin-tab-pane">
          <div class="grid-2">
            <!-- Merge Workbench -->
            <div class="panel">
              <h3>Entity Merge Studio (Under-merge repair)</h3>
              <p class="view-sub">Redirect duplicate entities into a survivor canonical entity with explicit evidence.</p>

              <div class="form-group">
                <label>Survivor Entity (Keeper):</label>
                <div class="typeahead-wrap">
                  <input id="merge-survivor-input" placeholder="Type name or urn:world:entity:…" class="input-text">
                  <div id="survivor-suggestions" class="suggestions-dropdown hidden"></div>
                </div>
              </div>

              <div class="form-group">
                <label>Duplicate Entity (To merge into survivor):</label>
                <div class="typeahead-wrap">
                  <input id="merge-duplicate-input" placeholder="Type name or urn:world:entity:…" class="input-text">
                  <div id="duplicate-suggestions" class="suggestions-dropdown hidden"></div>
                </div>
              </div>

              <div class="form-group">
                <label>Reason / Audit Note:</label>
                <input id="merge-reason-input" placeholder="e.g. Duplicate registered under separate feeds" class="input-text">
              </div>

              <div class="row" style="margin-top:14px;gap:10px;">
                <button id="btn-merge-preview" class="btn-subtle">🔍 Pre-Flight Impact Analysis</button>
                <button id="btn-execute-merge" class="btn-primary">Confirm & Merge Entities</button>
              </div>

              <!-- Pre-Flight Preview Result Area -->
              <div id="merge-preview-box" class="preview-box hidden"></div>
            </div>

            <!-- Split Workbench & Recent History -->
            <div class="panel">
              <h3>Entity Split Workbench (Undo merge)</h3>
              <p class="view-sub">Rollback or decouple previously merged entities by recording an audited split event.</p>

              <div class="form-group">
                <label>Survivor Entity ID:</label>
                <input id="split-survivor-input" placeholder="urn:world:entity:…" class="input-text">
              </div>
              <div class="form-group">
                <label>Duplicate Entity ID to restore:</label>
                <input id="split-duplicate-input" placeholder="urn:world:entity:…" class="input-text">
              </div>
              <div class="form-group">
                <label>Split Reason:</label>
                <input id="split-reason-input" placeholder="e.g. Correct mistaken merge" class="input-text">
              </div>
              <button id="btn-execute-split" class="btn-danger" style="margin-top:10px;">Execute Split (Undo)</button>

              <hr style="border:0;border-top:1px solid var(--border);margin:20px 0 14px;">

              <h4>Recent Merge & Split History</h4>
              <div id="merge-history-list" class="history-list">
                <p class="view-sub">Loading history…</p>
              </div>
            </div>
          </div>
        </section>

        <!-- TAB 3: GEOSPATIAL TRACKER -->
        <section id="tab-map" class="admin-tab-pane">
          <div class="panel-section-header">
            <div>
              <h3>Source Observation Map Preview</h3>
              <p class="view-sub">Source-linked positions with observation timestamps and provenance.</p>
            </div>
            <a href="#/map" class="btn-primary" style="text-decoration:none;display:inline-block;">Open Position Map ↗</a>
          </div>
          <div id="admin-mini-map" class="admin-mini-map-container"></div>
        </section>

        <!-- TAB 4: 3D UNIVERSE -->
        <section id="tab-universe" class="admin-tab-pane">
          <div class="panel-section-header">
            <div>
              <h3>Ontology Graph & Source Globe Preview</h3>
              <p class="view-sub">Ontology axioms and source-backed positions loaded from project data.</p>
            </div>
            <a href="#/universe" class="btn-primary" style="text-decoration:none;display:inline-block;">Open Fullscreen 3D Universe ↗</a>
          </div>
          <div id="admin-mini-3d" class="admin-mini-3d-container">
            <div style="padding:40px;text-align:center;">
              <p>Open the ontology graph and source position globe.</p>
              <a href="#/universe" class="btn-primary" style="text-decoration:none;display:inline-block;margin-top:10px;">Launch 3D Universe View</a>
            </div>
          </div>
        </section>

        <!-- TAB 5: SHACL & QUALITY SUITE -->
        <section id="tab-quality" class="admin-tab-pane">
          <div class="panel-section-header">
            <div>
              <h3>Ontology Quality & Validation Suite</h3>
              <p class="view-sub">Execute real-time SHACL graph conformance and 41 Competency Queries regression test.</p>
            </div>
            <div class="row">
              <button id="btn-run-shacl" class="btn-primary">▶ Run SHACL Validator</button>
              <button id="btn-run-cq" class="btn-subtle">▶ Run 41 CQ Suite</button>
            </div>
          </div>
          <div id="quality-results" class="quality-results-grid">
            <div class="panel">
              <h4>SHACL Conformance Gate</h4>
              <p class="empty">Click "Run SHACL Validator" to validate active data and shapes.</p>
            </div>
            <div class="panel">
              <h4>Competency Queries (CQ)</h4>
              <p class="empty">Click "Run 41 CQ Suite" to verify executable requirements.</p>
            </div>
          </div>
        </section>

        <!-- TAB 6: AUDIT & EVENT STREAM -->
        <section id="tab-audit" class="admin-tab-pane">
          <div class="panel-section-header">
            <div>
              <h3>Immutable Event Audit Stream</h3>
              <p class="view-sub">Direct chronological inspection of events on the append-only event log.</p>
            </div>
            <div class="row">
              <select id="audit-filter-type" class="input-select">
                <option value="">All Event Types</option>
                <option value="EntityCreated">EntityCreated</option>
                <option value="EntityMerged">EntityMerged</option>
                <option value="EntitySplit">EntitySplit</option>
                <option value="ExternalIdBound">ExternalIdBound</option>
                <option value="ResolutionReviewQueued">ResolutionReviewQueued</option>
                <option value="AssertionMade">AssertionMade</option>
              </select>
              <input id="audit-filter-search" type="search" placeholder="Search payload / event ID…" class="input-text">
              <button id="btn-refresh-audit" class="btn-subtle">Filter</button>
            </div>
          </div>
          <div id="audit-stream-table" class="table-wrap">
            <p class="view-sub">Loading audit stream…</p>
          </div>
        </section>

        <!-- TAB 7: MAINTENANCE & CACHE -->
        <section id="tab-maintenance" class="admin-tab-pane">
          <div class="panel-section-header">
            <div>
              <h3>System Maintenance & Projection Operations</h3>
              <p class="view-sub">Cache invalidation, read-model replay, external identifier backfill, and lake exports.</p>
            </div>
          </div>
          <div class="cards" style="margin-top:14px;">
            <div class="card" style="flex:1;">
              <h4>Read-Model In-Memory Cache</h4>
              <p class="view-sub">Invalidates in-process read model cache so next query reads freshest snapshot.</p>
              <button id="btn-maint-cache" class="btn-subtle">Clear Read-Model Cache</button>
            </div>
            <div class="card" style="flex:1;">
              <h4>Projection Full Replay</h4>
              <p class="view-sub">Forces re-indexing of all entities, assertions, and spatial locations from the log.</p>
              <button id="btn-maint-replay" class="btn-primary">Trigger Projection Replay</button>
            </div>
            <div class="card" style="flex:1;">
              <h4>External ID Backfill</h4>
              <p class="view-sub">Discovers Wikidata bindings in existing records and commits ExternalIdBound events.</p>
              <button id="btn-maint-backfill" class="btn-subtle">Run External ID Backfill</button>
            </div>
          </div>
          <pre id="maint-result" class="crawl-output" style="margin-top:16px;display:none;"></pre>
        </section>
      </div>
    </div>`;

  const token = () =>
    localSession ? "" : document.getElementById("admin-token")?.value.trim() ?? "";

  // Token save listener
  document.getElementById("admin-save-token")?.addEventListener("click", () => {
    sessionStorage.setItem(TOKEN_KEY, token());
    showToast("Admin token saved in browser session", "ok");
  });

  // Prefill if coming from Map
  const prefill = sessionStorage.getItem("foundry.admin.prefill_duplicate");
  if (prefill) {
    sessionStorage.removeItem("foundry.admin.prefill_duplicate");
    const dupInput = document.getElementById("merge-duplicate-input");
    if (dupInput) dupInput.value = prefill;
  }

  // Tab switching
  viewEl.querySelectorAll(".admin-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      viewEl.querySelectorAll(".admin-tab-btn").forEach((b) => b.classList.remove("active"));
      viewEl.querySelectorAll(".admin-tab-pane").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      const target = viewEl.querySelector(`#${btn.dataset.tab}`);
      if (target) target.classList.add("active");

      // Auto-refresh target tab data
      if (btn.dataset.tab === "tab-review") loadReviewQueue(token());
      if (btn.dataset.tab === "tab-analytics") loadAdminAnalytics(token());
      if (btn.dataset.tab === "tab-studio") loadMergeHistory(token());
      if (btn.dataset.tab === "tab-audit") loadAuditStream(token());
      if (btn.dataset.tab === "tab-map") initMiniMap(token());
      if (btn.dataset.tab === "tab-universe") loadUniverseSummary(token());
    });
  });

  // Wire action buttons
  document.getElementById("btn-refresh-review")?.addEventListener("click", () => loadReviewQueue(token()));
  document.getElementById("btn-refresh-analytics")?.addEventListener("click", () => loadAdminAnalytics(token()));
  document.getElementById("btn-export-json")?.addEventListener("click", () => exportEntitiesSnapshot("json", token()));
  document.getElementById("btn-export-geojson")?.addEventListener("click", () => exportEntitiesSnapshot("geojson", token()));
  document.getElementById("btn-refresh-audit")?.addEventListener("click", () => loadAuditStream(token()));

  document.getElementById("btn-merge-preview")?.addEventListener("click", () => runMergePreview(token()));
  document.getElementById("btn-execute-merge")?.addEventListener("click", () => runExecuteMerge(token()));
  document.getElementById("btn-execute-split")?.addEventListener("click", () => runExecuteSplit(token()));

  document.getElementById("btn-run-shacl")?.addEventListener("click", () => runShaclSuite(token()));
  document.getElementById("btn-run-cq")?.addEventListener("click", () => runCqSuite(token()));

  document.getElementById("btn-maint-cache")?.addEventListener("click", () => maintCacheClear(token()));
  document.getElementById("btn-maint-replay")?.addEventListener("click", () => maintReplay(token()));
  document.getElementById("btn-maint-backfill")?.addEventListener("click", () => maintBackfill(token()));

  // Setup entity autocomplete for merge inputs
  setupEntityAutocomplete("merge-survivor-input", "survivor-suggestions", token);
  setupEntityAutocomplete("merge-duplicate-input", "duplicate-suggestions", token);

  // Initial loads
  await loadReviewQueue(token());
  await loadMergeHistory(token());
}

async function loadReviewQueue(authToken) {
  const container = document.getElementById("review-queue-cards");
  const countEl = document.getElementById("tab-review-count");
  if (!container) return;

  try {
    const data = await post("/api/admin/review", {}, authToken);
    const items = data.items || [];
    if (countEl) countEl.textContent = items.length;

    if (!items.length) {
      container.innerHTML = '<p class="empty" style="grid-column:1/-1;">No pending items in the review queue. All candidate matches are resolved.</p>';
      return;
    }

    container.innerHTML = items
      .map((item, idx) => `
        <div class="review-card panel" data-event-id="${esc(item.event_id)}">
          <div class="row section-heading">
            <strong>${esc(item.reference_name || item.name || "Unknown Reference")}</strong>
            ${badge("warn", item.entity_type || "Entity")}
          </div>
          <p class="review-reason">${esc(item.reason || "Unresolved candidate match")}</p>
          <div class="review-meta">
            <div>Event ID: <code class="mono">${esc(item.event_id)}</code></div>
            <div>Time: <span class="mono">${esc(item.occurred_at || "—")}</span></div>
            ${item.external_id ? `<div>External ID: <code>${esc(item.external_source)}:${esc(item.external_id)}</code></div>` : ""}
            ${item.candidates?.length ? `<div>Candidates: <strong>${item.candidates.length} match(es)</strong></div>` : ""}
          </div>
          <div class="review-actions">
            <button class="btn-primary btn-sm" onclick="window.quickMergeReview('${esc(item.reference_name)}')">Merge Entity</button>
            <button class="btn-subtle btn-sm" onclick="window.dismissReview('${esc(item.event_id)}')">Dismiss</button>
            <button class="btn-danger btn-sm" onclick="window.cannotLinkReview('${esc(item.event_id)}')">Cannot-Link</button>
          </div>
        </div>`)
      .join("");
  } catch (err) {
    container.innerHTML = `<p class="error-text">Failed to load review queue: ${esc(err.message)}</p>`;
  }
}

async function runMergePreview(authToken) {
  const survivorId = document.getElementById("merge-survivor-input")?.value.trim();
  const duplicateId = document.getElementById("merge-duplicate-input")?.value.trim();
  const box = document.getElementById("merge-preview-box");
  if (!box) return;

  if (!survivorId || !duplicateId) {
    showToast("Please enter both Survivor ID and Duplicate ID", "warn");
    return;
  }

  box.classList.remove("hidden");
  box.innerHTML = "<p class='view-sub'>Calculating pre-flight impact analysis…</p>";

  try {
    const data = await post(
      "/api/admin/merge/preview",
      { survivor_id: survivorId, duplicate_id: duplicateId },
      authToken
    );

    let html = `
      <div class="row section-heading">
        <h4>Pre-Flight Merge Analysis Result</h4>
        ${data.can_merge ? badge("ok", "MERGE COMPATIBLE") : badge("error", "CONFLICT DETECTED")}
      </div>
      <div class="cards" style="margin:10px 0;">
        <div class="card" style="flex:1;">
          <h4>Survivor (Keeper)</h4>
          <div class="mono" style="font-size:12px;">${esc(data.survivor?.entity_id || survivorId)}</div>
          <div class="view-sub">${esc(data.survivor?.entity_type)} · ${data.survivor?.aliases?.length || 0} aliases</div>
        </div>
        <div class="card" style="flex:1;">
          <h4>Duplicate (Will Redirect)</h4>
          <div class="mono" style="font-size:12px;">${esc(data.duplicate?.entity_id || duplicateId)}</div>
          <div class="view-sub">${esc(data.duplicate?.entity_type)} · ${data.duplicate?.aliases?.length || 0} aliases</div>
        </div>
      </div>`;

    if (data.warnings && data.warnings.length) {
      html += `<div class="p-2" style="background:#fef2f2;border:1px solid #fecaca;border-radius:6px;margin-bottom:10px;">
        <strong style="color:var(--err);">Warnings / Blockers:</strong>
        <ul style="margin:4px 0 0;padding-left:20px;color:var(--err);">
          ${data.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}
        </ul>
      </div>`;
    }

    html += `
      <div class="preview-metrics">
        <span>Moved Aliases: <strong>${data.moved_aliases?.length || 0}</strong></span>
        <span>Moved External IDs: <strong>${data.moved_external_ids?.length || 0}</strong></span>
        <span>Redirect Target: <strong>Survivor</strong></span>
      </div>`;

    box.innerHTML = html;
  } catch (err) {
    box.innerHTML = `<p class="error-text">Preview error: ${esc(err.message)}</p>`;
  }
}

async function runExecuteMerge(authToken) {
  const survivorId = document.getElementById("merge-survivor-input")?.value.trim();
  const duplicateId = document.getElementById("merge-duplicate-input")?.value.trim();
  const reason = document.getElementById("merge-reason-input")?.value.trim();

  if (!survivorId || !duplicateId) {
    showToast("Please provide Survivor and Duplicate entity IDs", "warn");
    return;
  }

  try {
    const res = await post(
      "/api/admin/merge",
      {
        survivor_id: survivorId,
        duplicate_id: duplicateId,
        reason: reason || "Manual merge via console admin",
        actor: "console-admin",
        same_entity_evidence: {
          evidence_id: `evidence:${Date.now()}`,
          source: "console-admin-ui",
          basis: "explicit-analyst-confirmation",
          recorded_by: "console-user",
        },
      },
      authToken
    );

    showToast(`Successfully merged ${duplicateId} into ${survivorId}!`, "ok");
    document.getElementById("merge-duplicate-input").value = "";
    document.getElementById("merge-reason-input").value = "";
    document.getElementById("merge-preview-box").classList.add("hidden");
    loadMergeHistory(authToken);
  } catch (err) {
    showToast(`Merge failed: ${err.message}`, "error");
  }
}

async function runExecuteSplit(authToken) {
  const survivorId = document.getElementById("split-survivor-input")?.value.trim();
  const duplicateId = document.getElementById("split-duplicate-input")?.value.trim();
  const reason = document.getElementById("split-reason-input")?.value.trim();

  if (!survivorId || !duplicateId) {
    showToast("Please provide Survivor and Duplicate IDs for split", "warn");
    return;
  }

  try {
    await post(
      "/api/admin/split",
      {
        survivor_id: survivorId,
        duplicate_id: duplicateId,
        reason: reason || "Undo merge via console admin",
        actor: "console-admin",
      },
      authToken
    );

    showToast(`Successfully split ${duplicateId} from ${survivorId}!`, "ok");
    document.getElementById("split-duplicate-input").value = "";
    loadMergeHistory(authToken);
  } catch (err) {
    showToast(`Split failed: ${err.message}`, "error");
  }
}

async function loadMergeHistory(authToken) {
  const container = document.getElementById("merge-history-list");
  if (!container) return;

  try {
    const data = await get("/api/admin/history?limit=15", authToken);
    const items = data.items || [];
    if (!items.length) {
      container.innerHTML = '<p class="empty">No past merges or splits recorded in the log.</p>';
      return;
    }

    container.innerHTML = items
      .map((item) => `
        <div class="history-item">
          <div class="history-header">
            <span class="badge ${item.event_type.includes("Merged") ? "ok" : item.event_type.includes("Split") ? "warn" : "info"}">${esc(item.event_type)}</span>
            <span class="history-time mono">${esc(item.occurred_at ? item.occurred_at.slice(0, 19) : "")}</span>
          </div>
          <div class="history-summary">${esc(item.summary)}</div>
          <div class="history-actor">Actor: <strong>${esc(item.actor)}</strong></div>
          ${item.can_rollback && item.payload?.duplicate_id ? `
            <button class="btn-subtle btn-xs" style="margin-top:6px;"
                    onclick="window.quickRollbackMerge('${esc(item.payload.survivor_id)}', '${esc(item.payload.duplicate_id)}')">
              ↩ Rollback (Split)
            </button>` : ""}
        </div>`)
      .join("");
  } catch (err) {
    container.innerHTML = `<p class="error-text">Failed to load history: ${esc(err.message)}</p>`;
  }
}

async function loadAuditStream(authToken) {
  const container = document.getElementById("audit-stream-table");
  const typeFilter = document.getElementById("audit-filter-type")?.value || "";
  const searchFilter = document.getElementById("audit-filter-search")?.value || "";
  if (!container) return;

  container.innerHTML = "<p class='view-sub'>Fetching audit events…</p>";

  try {
    let url = `/api/admin/events/stream?limit=40`;
    if (typeFilter) url += `&event_type=${encodeURIComponent(typeFilter)}`;
    if (searchFilter) url += `&search=${encodeURIComponent(searchFilter)}`;

    const data = await get(url, authToken);
    const items = data.items || [];
    const notices = [];
    if (data.has_more) {
      notices.push("More matching events exist; narrow the filters to refine the results.");
    }
    if (data.truncated) {
      notices.push(
        `Search stopped after ${Number(data.scan_limit).toLocaleString()} recent events; older matches may exist.`,
      );
    }
    const notice = notices.length
      ? `<p class="view-sub">${notices.map(esc).join(" ")}</p>`
      : "";

    if (!items.length) {
      container.innerHTML = `${notice}<p class="empty">No matching audit events found in the scanned events.</p>`;
      return;
    }

    container.innerHTML = `
      ${notice}
      <table class="data">
        <thead>
          <tr>
            <th>Time</th>
            <th>Event Type</th>
            <th>Event ID</th>
            <th>Payload Highlights</th>
          </tr>
        </thead>
        <tbody>
          ${items.map((item) => `
            <tr>
              <td class="mono" style="white-space:nowrap;">${esc(item.occurred_at ? item.occurred_at.slice(0, 19) : "—")}</td>
              <td>${badge(item.event_type.includes("Merged") ? "ok" : item.event_type.includes("Created") ? "info" : "warn", item.event_type)}</td>
              <td class="mono" style="font-size:11px;">${esc(item.event_id)}</td>
              <td><pre class="audit-payload-json">${esc(JSON.stringify(item.payload, null, 2))}</pre></td>
            </tr>`).join("")}
        </tbody>
      </table>`;
  } catch (err) {
    container.innerHTML = `<p class="error-text">Failed to stream audit: ${esc(err.message)}</p>`;
  }
}

async function runShaclSuite(authToken) {
  const resultsGrid = document.getElementById("quality-results");
  if (!resultsGrid) return;
  resultsGrid.firstElementChild.innerHTML = "<p class='view-sub'>Running pyshacl on ontology modules & shapes…</p>";

  try {
    const data = await get("/api/admin/shacl/run", authToken);
    resultsGrid.firstElementChild.innerHTML = `
      <div class="row section-heading">
        <h4>SHACL Conformance Gate</h4>
        ${data.conforms ? badge("ok", "PASS CONFORMS") : badge("error", `${data.violations_count} VIOLATION(S)`)}
      </div>
      <p class="view-sub">${esc(data.summary)}</p>
      ${data.violations?.length ? `
        <div class="violations-list">
          ${data.violations.map((v) => `
            <div class="violation-card">
              <div class="row"><strong style="color:var(--err);">${esc(v.severity)}</strong><span class="mono">${esc(v.constraint)}</span></div>
              <div class="mono" style="font-size:11px;margin:3px 0;">Focus: ${esc(v.focus_node)}</div>
              <div style="font-size:12px;">${esc(v.message || "Constraint violation")}</div>
            </div>`).join("")}
        </div>` : '<p class="badge ok">All active axioms and instances strictly conform to shapes.</p>'}`;
  } catch (err) {
    resultsGrid.firstElementChild.innerHTML = `<p class="error-text">SHACL runner failed: ${esc(err.message)}</p>`;
  }
}

async function runCqSuite(authToken) {
  const resultsGrid = document.getElementById("quality-results");
  if (!resultsGrid || !resultsGrid.children[1]) return;
  resultsGrid.children[1].innerHTML = "<p class='view-sub'>Executing 41 competency queries…</p>";

  try {
    const data = await get("/api/admin/cq/run", authToken);
    resultsGrid.children[1].innerHTML = `
      <div class="row section-heading">
        <h4>Competency Queries Regression</h4>
        ${data.failed === 0 ? badge("ok", `41 PASS (${data.duration_ms}ms)`) : badge("error", `${data.failed} FAILED`)}
      </div>
      <p class="view-sub">All ${data.total} queries evaluated across OLAP/RDF datasets in ${data.duration_ms}ms.</p>
      <div class="cq-grid-summary">
        ${data.questions.map((q) => `
          <div class="cq-chip ${q.passed ? "passed" : "failed"}" title="${esc(q.id)}: ${q.passed ? "Passed" : esc(q.error || "Mismatch")}">
            <strong>${esc(q.id)}</strong>
            <span>${q.passed ? "✓" : "✕"}</span>
          </div>`).join("")}
      </div>`;
  } catch (err) {
    resultsGrid.children[1].innerHTML = `<p class="error-text">CQ runner failed: ${esc(err.message)}</p>`;
  }
}

async function maintCacheClear(authToken) {
  const pre = document.getElementById("maint-result");
  try {
    const res = await post("/api/admin/maintenance/cache-clear", {}, authToken);
    showToast(res.message, "ok");
    if (pre) {
      pre.style.display = "block";
      pre.textContent = JSON.stringify(res, null, 2);
    }
  } catch (err) {
    showToast(`Cache clear failed: ${err.message}`, "error");
  }
}

async function maintReplay(authToken) {
  const pre = document.getElementById("maint-result");
  try {
    const res = await post("/api/admin/maintenance/replay", {}, authToken);
    showToast(`Replay complete! ${res.stats?.entities ?? 0} entities projected`, "ok");
    if (pre) {
      pre.style.display = "block";
      pre.textContent = JSON.stringify(res, null, 2);
    }
  } catch (err) {
    showToast(`Replay failed: ${err.message}`, "error");
  }
}

async function maintBackfill(authToken) {
  const pre = document.getElementById("maint-result");
  try {
    const res = await post("/api/admin/backfill-external-ids", {}, authToken);
    showToast(`Backfill complete: ${res.appended} events appended`, "ok");
    if (pre) {
      pre.style.display = "block";
      pre.textContent = JSON.stringify(res, null, 2);
    }
  } catch (err) {
    showToast(`Backfill failed: ${err.message}`, "error");
  }
}

function setupEntityAutocomplete(inputId, dropdownId, tokenFn) {
  const input = document.getElementById(inputId);
  const dropdown = document.getElementById(dropdownId);
  if (!input || !dropdown) return;

  let timer = null;
  input.addEventListener("input", () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length < 1) {
      dropdown.classList.add("hidden");
      return;
    }
    timer = setTimeout(async () => {
      try {
        const data = await get(`/api/admin/entities/search?q=${encodeURIComponent(q)}&limit=8`, tokenFn());
        const items = data.items || [];
        if (!items.length) {
          dropdown.innerHTML = '<div class="suggestion-item empty">No matching entities</div>';
        } else {
          dropdown.innerHTML = items
            .map((item) => `
              <div class="suggestion-item" data-entity-id="${esc(item.entity_id)}">
                <strong>${esc(item.name)}</strong>
                <span class="mono">${esc(item.entity_type)} · ${esc(item.entity_id)}</span>
              </div>`)
            .join("");

          dropdown.querySelectorAll(".suggestion-item").forEach((itemEl) => {
            itemEl.addEventListener("click", () => {
              input.value = itemEl.dataset.entityId;
              dropdown.classList.add("hidden");
            });
          });
        }
        dropdown.classList.remove("hidden");
      } catch {
        dropdown.classList.add("hidden");
      }
    }, 250);
  });

  document.addEventListener("click", (e) => {
    if (!input.contains(e.target) && !dropdown.contains(e.target)) {
      dropdown.classList.add("hidden");
    }
  });
}

async function loadAdminAnalytics(authToken) {
  const kpiEl = document.getElementById("analytics-kpi-cards");
  const timelineEl = document.getElementById("analytics-timeline-chart");
  const entityEl = document.getElementById("analytics-entity-chart");
  if (!kpiEl) return;

  try {
    const data = await get("/api/admin/analytics/timeseries", authToken);
    const geo = data.geospatial_summary || {};
    kpiEl.innerHTML = `
      <div class="card"><h4>Total Events</h4><div class="value mono">${data.total_events ?? 0}</div><div class="sub">Sampled ${data.sampled_events ?? 0}</div></div>
      <div class="card"><h4>Located Positions</h4><div class="value mono">${geo.total_located ?? 0}</div><div class="sub">${geo.unique_sources ?? 0} distinct sources</div></div>
      <div class="card"><h4>Location Conflicts</h4><div class="value">${badge(geo.conflicts > 0 ? "error" : "ok", String(geo.conflicts ?? 0))}</div><div class="sub">Multi-source discrepancies</div></div>
      <div class="card"><h4>Entity Types</h4><div class="value mono">${(data.entity_types || []).length}</div><div class="sub">Projected semantic classes</div></div>
    `;
    renderTimelineD3(timelineEl, data.timeline || []);
    renderEntityTypesD3(entityEl, data.entity_types || []);
  } catch (err) {
    kpiEl.innerHTML = `<p class="error-text">Failed to load analytics: ${esc(err.message)}</p>`;
  }
}

function renderTimelineD3(container, timeline) {
  if (!container) return;
  container.innerHTML = "";
  if (typeof d3 === "undefined" || !timeline.length) {
    container.innerHTML = `<p class="empty">${timeline.length ? "D3 not loaded" : "No timeline events yet."}</p>`;
    return;
  }
  const width = container.clientWidth || 440;
  const height = 220;
  const margin = { top: 14, right: 16, bottom: 28, left: 36 };

  const svg = d3
    .select(container)
    .append("svg")
    .attr("viewBox", `0 0 ${width} ${height}`)
    .attr("class", "d3-svg-chart");

  const x = d3
    .scaleBand()
    .domain(timeline.map((d) => d.date))
    .range([margin.left, width - margin.right])
    .padding(0.25);

  const y = d3
    .scaleLinear()
    .domain([0, d3.max(timeline, (d) => d.total) || 1])
    .nice()
    .range([height - margin.bottom, margin.top]);

  svg
    .append("g")
    .attr("transform", `translate(0,${height - margin.bottom})`)
    .call(d3.axisBottom(x).tickSizeOuter(0))
    .selectAll("text")
    .style("fill", "#94a3b8")
    .style("font-size", "10px");

  svg
    .append("g")
    .attr("transform", `translate(${margin.left},0)`)
    .call(d3.axisLeft(y).ticks(4))
    .selectAll("text")
    .style("fill", "#94a3b8")
    .style("font-size", "10px");

  svg
    .selectAll("rect.bar")
    .data(timeline)
    .join("rect")
    .attr("class", "bar")
    .attr("x", (d) => x(d.date))
    .attr("y", (d) => y(d.total))
    .attr("width", x.bandwidth())
    .attr("height", (d) => height - margin.bottom - y(d.total))
    .attr("rx", 4)
    .attr("fill", "#38bdf8")
    .append("title")
    .text((d) => `${d.date}: ${d.total} events`);
}

function renderEntityTypesD3(container, items) {
  if (!container) return;
  container.innerHTML = "";
  if (!items.length) {
    container.innerHTML = `<p class="empty">No entities projected yet.</p>`;
    return;
  }
  const max = Math.max(...items.map((i) => i.count), 1);
  container.innerHTML = `
    <div class="analytics-bars">
      ${items
        .slice(0, 8)
        .map(
          (i) => `
        <div class="analytics-bar-row">
          <div class="analytics-bar-label">
            <span class="mono">${esc(i.entity_type)}</span>
            <strong>${i.count}</strong>
          </div>
          <div class="analytics-bar-track">
            <div class="analytics-bar-fill" style="width:${Math.round((i.count / max) * 100)}%"></div>
          </div>
        </div>`
        )
        .join("")}
    </div>`;
}

async function exportEntitiesSnapshot(format, authToken) {
  try {
    const data = await get(`/api/admin/entities/export?format=${format}&limit=2000`, authToken);
    const mime = format === "geojson" ? "application/geo+json" : "application/json";
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `ontology-snapshot-${new Date().toISOString().slice(0, 10)}.${format}`;
    a.click();
    URL.revokeObjectURL(url);
    showToast(`Exported ${data.total} records as ${format.toUpperCase()}`, "ok");
  } catch (err) {
    showToast(`Export failed: ${err.message}`, "error");
  }
}

async function loadUniverseSummary(authToken) {
  const box = document.getElementById("admin-mini-3d");
  if (!box) return;
  try {
    const data = await get("/api/admin/graph/3d", authToken);
    box.innerHTML = `
      <div style="padding:28px;text-align:center;">
        <div class="cards" style="max-width:560px;margin:0 auto 18px;">
          <div class="card"><h4>Graph Nodes</h4><div class="value mono">${(data.nodes || []).length}</div></div>
          <div class="card"><h4>Semantic Links</h4><div class="value mono">${(data.links || []).length}</div></div>
        </div>
        <p class="view-sub">Interactive 3D Force-Directed Knowledge Graph & Tactical Earth Globe ready.</p>
        <a href="#/universe" class="btn-primary" style="text-decoration:none;display:inline-block;margin-top:10px;">Launch 3D Universe View ↗</a>
      </div>`;
  } catch {
    // keep static fallback
  }
}

function initMiniMap(authToken) {
  const container = document.getElementById("admin-mini-map");
  if (!container) return;
  if (container._maplibre_map) {
    setTimeout(() => container._maplibre_map.resize(), 120);
    return;
  }

  const miniMap = createTacticalMap(container, { center: [111, 14], zoom: 5 });
  container._maplibre_map = miniMap;
  void addLocalOsmOverlay(miniMap, { token: authToken });

  get("/api/admin/geospatial/features?limit=500", authToken)
    .then((geoData) => {
      const features = (geoData.features || []).filter((feature) =>
        feature.geometry?.type === "Point" && Array.isArray(feature.geometry.coordinates)
      );
      const addFeatures = () => {
        if (!miniMap.getSource("admin-position-source")) {
          miniMap.addSource("admin-position-source", {
            type: "geojson",
            data: { type: "FeatureCollection", features },
          });
          miniMap.addLayer({
            id: "admin-position-points",
            type: "circle",
            source: "admin-position-source",
            paint: {
              "circle-radius": 6,
              "circle-color": ["case", ["get", "location_conflict"], "#f43f5e", "#38bdf8"],
              "circle-opacity": 0.9,
              "circle-stroke-color": "#ffffff",
              "circle-stroke-width": 1,
            },
          });
          miniMap.addLayer({
            id: "admin-position-labels",
            type: "symbol",
            source: "admin-position-source",
            minzoom: 8,
            layout: {
              "text-field": ["coalesce", ["get", "name"], ["get", "entity_type"]],
              "text-size": 10,
              "text-offset": [0, 1.1],
            },
            paint: { "text-color": "#dbeafe", "text-halo-color": "#080d14", "text-halo-width": 1 },
          });
          miniMap.on("click", "admin-position-points", (event) => {
            const feature = event.features?.[0];
            if (!feature) return;
            new maplibregl.Popup()
              .setLngLat(event.lngLat)
              .setText(`${feature.properties?.name || "Entity"} (${feature.properties?.entity_type || ""})`)
              .addTo(miniMap);
          });
        }
        miniMap.resize();
      };
      if (miniMap.isStyleLoaded()) addFeatures();
      else miniMap.once("load", addFeatures);
      setTimeout(() => miniMap.resize(), 150);
    })
    .catch(() => {});
}

// Global window helpers for quick actions
window.quickMergeReview = (entityName) => {
  const dup = document.getElementById("merge-duplicate-input");
  const tabBtn = document.querySelector('[data-tab="tab-studio"]');
  if (dup) dup.value = entityName;
  if (tabBtn) tabBtn.click();
};

window.dismissReview = async (eventId) => {
  const token = sessionStorage.getItem(TOKEN_KEY) || "";
  try {
    await post("/api/admin/review/resolve", { event_id: eventId, action: "dismiss" }, token);
    showToast("Review item dismissed", "ok");
    const card = document.querySelector(`[data-event-id="${eventId}"]`);
    if (card) card.remove();
  } catch (err) {
    showToast(`Failed to dismiss: ${err.message}`, "error");
  }
};

window.cannotLinkReview = async (eventId) => {
  const token = sessionStorage.getItem(TOKEN_KEY) || "";
  try {
    await post("/api/admin/review/resolve", { event_id: eventId, action: "cannot_link" }, token);
    showToast("Cannot-link constraint recorded", "ok");
    const card = document.querySelector(`[data-event-id="${eventId}"]`);
    if (card) card.remove();
  } catch (err) {
    showToast(`Failed to record constraint: ${err.message}`, "error");
  }
};

window.quickRollbackMerge = (survivorId, duplicateId) => {
  const survInput = document.getElementById("split-survivor-input");
  const dupInput = document.getElementById("split-duplicate-input");
  if (survInput) survInput.value = survivorId;
  if (dupInput) dupInput.value = duplicateId;
  showToast("Pre-filled survivor and duplicate for rollback split", "info");
};
