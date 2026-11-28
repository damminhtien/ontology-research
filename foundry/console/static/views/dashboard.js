/** Dashboard view: modern Command Center overview with KPIs, quick actions, D3 event mix, and modules. */
import { get, esc, badge } from "../api.js";

export async function renderDashboard(view) {
  const data = await get("/api/overview");
  const worstStability = Math.min(
    ...(data.stability.modules.length
      ? data.stability.modules.map((m) => m.stability)
      : [1])
  );
  const totalClasses = data.modules.reduce((acc, m) => acc + (m.classes || 0), 0);
  const totalProps = data.modules.reduce((acc, m) => acc + (m.properties || 0), 0);

  const hero = `
    <section class="dashboard-hero panel">
      <div class="dashboard-hero-copy">
        <div class="live-indicator"><span class="pulse-dot green"></span> SEMANTIC COMMAND CENTER</div>
        <h2>Ontology &amp; Maritime Knowledge Graph</h2>
        <p class="view-sub">${data.modules.length} ontology modules · ${totalClasses} classes · ${totalProps} properties · ${data.cq.total} competency queries</p>
      </div>
      <div class="dashboard-hero-actions">
        <a href="#/map" class="btn-primary" style="text-decoration:none;">🗺️ Open Tactical Map</a>
        <a href="#/universe" class="btn-subtle" style="text-decoration:none;">🪐 3D Universe</a>
        <a href="#/admin" class="btn-subtle" style="text-decoration:none;">🛡️ Admin Portal</a>
      </div>
    </section>`;

  const cards = `
    <div class="cards">
      <div class="card"><h4>Version check</h4><div class="value">${badge(data.version_check.passed ? "ok" : "error", data.version_check.passed ? "PASS" : "FAIL")}</div></div>
      <div class="card"><h4>Dependency DAG</h4><div class="value">${badge(data.dag_check.passed ? "ok" : "error", data.dag_check.passed ? "OK" : "CYCLE")}</div></div>
      <div class="card"><h4>CQ regression</h4><div class="value">${data.cq.failed === 0 ? badge("ok", `${data.cq.total} PASS`) : badge("error", `${data.cq.failed} FAIL`)}</div><div class="sub">${esc((data.cq.failed_ids || []).join(", ")) || "All queries green"}</div></div>
      <div class="card"><h4>Worst stability</h4><div class="value mono">${worstStability}</div><div class="sub">KPI #4 threshold</div></div>
      <div class="card"><h4>Projection</h4><div class="value" id="proj-value">…</div><div class="sub" id="proj-sub">loading</div></div>
      <div class="card"><h4>Events logged</h4><div class="value mono">${data.events.exists ? data.events.total : "—"}</div><div class="sub">${data.events.exists ? `${Object.keys(data.events.by_type).length} event types` : "no log yet"}</div></div>
    </div>`;

  const moduleRows = data.modules
    .map(
      (m) => `<tr>
        <td class="mono">${esc(m.name)}</td>
        <td class="mono">${esc(m.version)}</td>
        <td>${m.classes} / ${m.properties}</td>
        <td>${badge(m.status, m.status)}</td>
        <td class="mono">${esc(m.latest_version ?? "—")}</td>
        <td class="mono">${esc(m.last_release ?? "—")}</td>
      </tr>`
    )
    .join("");

  const stabilityRows = data.stability.modules
    .map(
      (s) => `<tr>
        <td class="mono">${esc(s.module)}</td>
        <td><span class="meter ${s.ok ? "" : "low"}"><div style="width:${Math.round(s.stability * 100)}%"></div></span> ${s.stability}</td>
        <td>${s.breaking}/${s.releases}</td>
        <td>${badge(s.ok ? "ok" : "error", s.ok ? `>= ${s.threshold}` : `< ${s.threshold}`)}</td>
      </tr>`
    )
    .join("");

  view.innerHTML = `
    ${hero}
    ${cards}
    <div class="grid-2" style="margin-top:16px;">
      <section class="panel">
        <h3 class="section-title" style="margin-top:0;">Event Log Breakdown</h3>
        <div id="dashboard-event-chart" class="d3-chart-box"></div>
      </section>
      <section class="panel">
        <h3 class="section-title" style="margin-top:0;">Semantic stability (roadmap KPI #4)</h3>
        <table class="data">
          <thead><tr><th>Module</th><th>Stability</th><th>Breaking / Releases</th><th>Threshold</th></tr></thead>
          <tbody>${stabilityRows}</tbody>
        </table>
      </section>
    </div>
    <section><h3 class="section-title">Ontology Modules</h3>
      <table class="data">
        <thead><tr><th>Module</th><th>Version</th><th>Classes / Props</th><th>Version status</th><th>Last released</th><th>Last release date</th></tr></thead>
        <tbody>${moduleRows}</tbody>
      </table>
    </section>`;

  renderEventBreakdown(document.getElementById("dashboard-event-chart"), data.events);

  // Populate the projection card asynchronously; it is allowed to fail soft.
  try {
    const proj = await get("/api/projection");
    const valueEl = document.getElementById("proj-value");
    const subEl = document.getElementById("proj-sub");
    if (!proj.exists) {
      valueEl.textContent = "—";
      subEl.textContent = "no event log yet";
    } else {
      const backlog = proj.projection_backlog_events;
      valueEl.innerHTML = badge(backlog === 0 ? "ok" : "error", `${backlog} waiting`);
      const applyLatency = proj.last_apply_latency_seconds;
      const latency =
        applyLatency === null || applyLatency === undefined
          ? "apply latency not measured yet"
          : `last apply ${(applyLatency * 1000).toFixed(1)}ms`;
      subEl.textContent = `${latency} · ${proj.with_location} located`;
    }
  } catch (_err) {
    // leave placeholder; health badge will show API issues
  }
}

function renderEventBreakdown(container, events) {
  if (!container) return;
  if (!events?.exists || !events.by_type || !Object.keys(events.by_type).length) {
    container.innerHTML = `<p class="empty">No events logged yet. Run <code>make seed-console</code> to populate sample telemetry.</p>`;
    return;
  }
  const entries = Object.entries(events.by_type).sort((a, b) => b[1] - a[1]);
  const max = Math.max(...entries.map((e) => e[1]), 1);
  container.innerHTML = `
    <div class="analytics-bars">
      ${entries
        .slice(0, 7)
        .map(
          ([etype, count]) => `
        <div class="analytics-bar-row">
          <div class="analytics-bar-label">
            <span class="mono">${esc(etype)}</span>
            <strong>${count}</strong>
          </div>
          <div class="analytics-bar-track">
            <div class="analytics-bar-fill" style="width:${Math.round((count / max) * 100)}%"></div>
          </div>
        </div>`
        )
        .join("")}
    </div>`;
}
