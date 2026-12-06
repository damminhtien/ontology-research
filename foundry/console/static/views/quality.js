/** Feature 02: Data Quality Center with formula-backed metrics and issue drilldown. */
import { esc, get, badge } from "../api.js";

export async function renderQuality(view) {
  const data = await get("/api/platform/quality");
  const issues = data.issues || {};
  const productionStatus = data.validation?.production?.status || "not_evaluated";

  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator">DATA QUALITY</div>
        <h2>Data Quality Center</h2>
        <p class="view-sub">Formula-backed semantic &amp; production data quality metrics with explicit denominators.</p>
      </div>
      <div>${badge(productionStatus === "failed" ? "error" : "info", `PRODUCTION SHACL: ${productionStatus.toUpperCase()}`)}</div>
    </div>

    <div class="cards">
      ${(data.metrics || [])
        .map((m) => {
          const pct = Number.isFinite(m.value) ? Math.round(m.value * 100) : null;
          const isBad = pct !== null && (m.key === "contradiction" ? pct > 5 : pct < 80);
          return `
            <div class="card">
              <h4>${esc(m.label)}</h4>
              <div class="value mono">${pct === null ? "—" : `${pct}%`}</div>
              <div class="sub">${m.numerator} / ${m.denominator}</div>
              <div class="sub" style="font-size:10px;opacity:0.75;margin-top:4px;">${esc(m.formula)}</div>
              ${pct === null ? '<div class="sub">Not evaluated or no records.</div>' : `<span class="meter ${isBad ? "low" : ""}" style="margin-top:8px;"><div style="width:${pct}%"></div></span>`}
            </div>`;
        })
        .join("")}
    </div>

    <div class="grid-2" style="margin-top:16px;">
      <section class="panel">
        <div class="row section-heading">
          <h3>Location Conflicts (${issues.location_conflict_count ?? "—"})</h3>
          ${badge(issues.location_conflict_count ? "error" : "ok", `${issues.location_conflict_count ?? "unknown"} active; up to 50 shown`)}
        </div>
        <div class="table-wrap" style="max-height:280px;">
          <table class="data">
            <thead><tr><th>Entity</th><th>Type</th><th>Sources</th><th>Action</th></tr></thead>
            <tbody>
              ${
                (issues.location_conflicts || []).length
                  ? issues.location_conflicts
                      .map(
                        (c) => `<tr>
                          <td><strong>${esc(c.name || c.entity_id)}</strong></td>
                          <td class="mono">${esc(c.entity_type)}</td>
                          <td class="mono">${esc((c.source_ids || []).join(", "))}</td>
                          <td><a href="#/curation" class="btn-subtle" style="text-decoration:none;">Resolve</a></td>
                        </tr>`
                      )
                      .join("")
                  : `<tr><td colspan="4" class="empty">No location conflicts detected.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </section>

      <section class="panel">
        <div class="row section-heading">
          <h3>Entities without entity relationships (${issues.isolated_entity_count ?? "—"})</h3>
          <span class="badge info">Review Backlog: ${issues.review_backlog ?? 0}</span>
        </div>
        <div class="table-wrap" style="max-height:280px;">
          <table class="data">
            <thead><tr><th>Entity ID</th><th>Type</th><th>Inspect</th></tr></thead>
            <tbody>
              ${
                (issues.isolated_entities || []).length
                  ? issues.isolated_entities
                      .map(
                        (o) => `<tr>
                          <td class="mono" style="font-size:11px;">${esc(o.entity_id)}</td>
                          <td class="mono">${esc(o.entity_type)}</td>
                          <td><a href="#/lineage?id=${encodeURIComponent(o.entity_id)}" class="btn-subtle" style="text-decoration:none;">Lineage</a></td>
                        </tr>`
                      )
                      .join("")
                  : `<tr><td colspan="3" class="empty">No isolated entities found.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </section>
    </div>`;
}
