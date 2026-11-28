/** Feature 10: Temporal Knowledge Explorer (As-Of query & snapshot comparison). */
import { esc, get, badge } from "../api.js";

export async function renderTemporal(view) {
  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot cyan"></span> TEMPORAL KNOWLEDGE</div>
        <h2>Temporal Knowledge Explorer</h2>
        <p class="view-sub">Inspect knowledge state as-of any timestamp and compare two snapshots across the append-only event log.</p>
      </div>
    </div>

    <div class="panel">
      <div class="grid-2">
        <div class="form-group">
          <label>Snapshot A (As-Of ISO Timestamp, blank = latest)</label>
          <input id="tmp-asof" placeholder="e.g. 2026-11-21T12:00:00Z" class="input-text">
        </div>
        <div class="form-group">
          <label>Compare To Snapshot B (optional)</label>
          <input id="tmp-compare" placeholder="e.g. 2026-11-28T23:59:59Z" class="input-text">
        </div>
      </div>
      <button id="tmp-run-btn" class="btn-primary" style="margin-top:10px;">⏳ Query Temporal State</button>
    </div>

    <div id="tmp-output" style="margin-top:16px;"></div>`;

  async function run() {
    const asOf = view.querySelector("#tmp-asof").value.trim();
    const cmp = view.querySelector("#tmp-compare").value.trim();
    const res = await get(`/api/platform/temporal/as-of?as_of=${encodeURIComponent(asOf)}&compare_to=${encodeURIComponent(cmp)}`);
    const out = view.querySelector("#tmp-output");
    let diffHtml = "";
    if (res.diff) {
      diffHtml = `
        <div class="cards" style="margin-bottom:14px;">
          <div class="card"><h4>Added</h4><div class="value mono">${res.diff.added.length}</div></div>
          <div class="card"><h4>Removed</h4><div class="value mono">${res.diff.removed.length}</div></div>
          <div class="card"><h4>Updated</h4><div class="value mono">${res.diff.changed.length}</div></div>
        </div>`;
    }
    out.innerHTML = `
      ${diffHtml}
      <div class="panel">
        <div class="row section-heading">
          <h4>Snapshot State (${esc(res.as_of)})</h4>
          <span class="badge info">${res.total} entities</span>
        </div>
        <table class="data">
          <thead><tr><th>Entity</th><th>Type</th><th>Last Event</th><th>Occurred At</th></tr></thead>
          <tbody>
            ${(res.items || [])
              .map(
                (i) => `<tr>
                  <td><strong>${esc(i.name)}</strong></td>
                  <td class="mono">${esc(i.entity_type)}</td>
                  <td>${badge("info", i.event_type)}</td>
                  <td class="mono">${esc(i.occurred_at)}</td>
                </tr>`
              )
              .join("") || `<tr><td colspan="4" class="empty">No events in range.</td></tr>`}
          </tbody>
        </table>
      </div>`;
  }

  view.querySelector("#tmp-run-btn")?.addEventListener("click", run);
  await run();
}
