/** Feature 05: Data Lineage Explorer (Source -> Record -> Identity -> Event -> Projection). */
import { esc, get, badge } from "../api.js";

export async function renderLineage(view, params) {
  const initialId = params.get("id") || "";
  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot green"></span> PROVENANCE &amp; LINEAGE</div>
        <h2>Data Lineage Explorer</h2>
        <p class="view-sub">Trace any fact from original source &amp; external identity to event log and read-model projection.</p>
      </div>
      <div class="row">
        <input id="lineage-id-input" value="${esc(initialId)}" placeholder="Enter entity URN (e.g. urn:world:entity:…)" class="input-text" style="min-width:300px;">
        <button id="lineage-trace-btn" class="btn-primary">Trace Lineage</button>
      </div>
    </div>
    <div id="lineage-result" class="panel">
      <p class="empty">Enter an entity URN or pick one from Data Quality / Graph Explorer to trace full lineage.</p>
    </div>`;

  async function trace(id) {
    const out = view.querySelector("#lineage-result");
    if (!id) return;
    try {
      const d = await get(`/api/platform/lineage/${encodeURIComponent(id)}`);
      out.innerHTML = `
        <div class="lineage-pipeline">
          <div class="lineage-stage">
            <small>1. EXTERNAL SOURCES</small>
            <strong>${(d.external_ids || []).length} Bindings</strong>
            ${(d.external_ids || []).map((x) => `<div class="mono" style="font-size:11px;">${esc(x.source)}: ${esc(x.external_id)}</div>`).join("") || '<div class="empty">None</div>'}
          </div>
          <div class="lineage-arrow">→</div>
          <div class="lineage-stage">
            <small>2. IDENTITY RESOLUTION</small>
            <strong>${esc(d.entity_type)}</strong>
            <div class="mono" style="font-size:11px;">${esc(d.entity_id)}</div>
            <div style="font-size:11px;margin-top:4px;">Aliases: ${esc((d.aliases || []).join(", ") || "—")}</div>
          </div>
          <div class="lineage-arrow">→</div>
          <div class="lineage-stage">
            <small>3. EVENT LOG</small>
            <strong>${(d.events || []).length} Events</strong>
            <div style="font-size:11px;">Append-only ADR-0002</div>
          </div>
          <div class="lineage-arrow">→</div>
          <div class="lineage-stage">
            <small>4. READ PROJECTION</small>
            <strong>${d.projection?.location_uri ? "Located" : "Unlocated"}</strong>
            <div class="mono" style="font-size:11px;">${esc(d.projection?.location_uri || "—")}</div>
          </div>
        </div>
        <h4 style="margin-top:18px;">Event Transformation History</h4>
        <table class="data">
          <thead><tr><th>Event ID</th><th>Type</th><th>Occurred At</th><th>Payload</th></tr></thead>
          <tbody>
            ${(d.events || [])
              .map(
                (ev) => `<tr>
                  <td class="mono" style="font-size:11px;">${esc(ev.event_id)}</td>
                  <td>${badge("info", ev.event_type)}</td>
                  <td class="mono">${esc(ev.occurred_at)}</td>
                  <td class="mono" style="font-size:11px;">${esc(JSON.stringify(ev.payload).slice(0, 140))}</td>
                </tr>`
              )
              .join("")}
          </tbody>
        </table>`;
    } catch (err) {
      out.innerHTML = `<p class="error-text">${esc(err.message)}</p>`;
    }
  }

  view.querySelector("#lineage-trace-btn")?.addEventListener("click", () => {
    trace(view.querySelector("#lineage-id-input").value.trim());
  });
  if (initialId) await trace(initialId);
}
