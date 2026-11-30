/** Feature 07: Knowledge Curation Studio (Schema-guided entity & assertion authoring). */
import { esc, post, showToast } from "../api.js";

export async function renderCuration(view) {
  let localSession = false;
  try {
    const session = await post("/api/crawler/session", {});
    localSession = session.authenticated === true;
  } catch {
    localSession = false;
  }
  const token = localSession ? "" : sessionStorage.getItem("foundry.admin.token") || "";

  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot green"></span> KNOWLEDGE CURATION</div>
        <h2>Knowledge Curation Studio</h2>
        <p class="view-sub">Create ontology-compliant entities and attach evidence-backed assertions via the append-only event log.</p>
        <p class="view-sub" id="cur-auth-status" role="status">${localSession ? "Local browser session active." : token ? "Using the admin token saved for this browser session." : "Open Admin Portal to establish a local session or save the admin token."}</p>
      </div>
    </div>

    <div class="panel" style="max-width:760px;">
      <div class="grid-2">
        <div class="form-group">
          <label>Entity Name</label>
          <input id="cur-name" placeholder="e.g. CSB-8002 Patrol Vessel" class="input-text">
        </div>
        <div class="form-group">
          <label>Ontology Class / Type</label>
          <select id="cur-type" class="input-select">
            <option value="Platform">Platform</option>
            <option value="Vessel">maritime:Vessel</option>
            <option value="Organization">Organization</option>
            <option value="Facility">Facility</option>
            <option value="Location">Location</option>
          </select>
        </div>
        <div class="form-group">
          <label>Predicate</label>
          <input id="cur-pred" value="core:operatedBy" class="input-text">
        </div>
        <div class="form-group">
          <label>Object Value / Target</label>
          <input id="cur-obj" placeholder="e.g. Vietnam Coast Guard" class="input-text">
        </div>
        <div class="form-group">
          <label>Source ID</label>
          <input id="cur-src" value="human-curation" class="input-text">
        </div>
        <div class="form-group">
          <label>Valid From (ISO-8601)</label>
          <input id="cur-valid" value="${new Date().toISOString().slice(0, 19)}Z" class="input-text">
        </div>
      </div>
      <div class="form-group" style="margin-top:8px;">
        <label>Evidence / Citation</label>
        <input id="cur-evidence" placeholder="Source document URI, AIS log reference, or analyst note…" class="input-text">
      </div>
      <button id="cur-submit" class="btn-primary" style="margin-top:12px;">✍️ Commit Curated Knowledge</button>
      <pre id="cur-output" class="crawl-output" style="margin-top:14px;display:none;"></pre>
    </div>`;

  view.querySelector("#cur-submit")?.addEventListener("click", async () => {
    const entity_name = view.querySelector("#cur-name").value.trim();
    const object_value = view.querySelector("#cur-obj").value.trim();
    if (!entity_name || !object_value) {
      showToast("Entity Name and Object Value are required", "warn");
      return;
    }
    try {
      const res = await post("/api/platform/curation/assert", {
        entity_name,
        entity_type: view.querySelector("#cur-type").value,
        predicate: view.querySelector("#cur-pred").value.trim(),
        object_value,
        source_id: view.querySelector("#cur-src").value.trim(),
        valid_from: view.querySelector("#cur-valid").value.trim(),
        evidence: view.querySelector("#cur-evidence").value.trim(),
      }, token);
      const out = view.querySelector("#cur-output");
      out.style.display = "block";
      out.textContent = JSON.stringify({
        event_type: "EntityCreated",
        event_id: res.event_id,
        entity_id: res.entity_id,
        status: res.status,
      }, null, 2);
      showToast(`EntityCreated event ${res.event_id} committed`, "ok");
    } catch (err) {
      showToast(`Curation failed: ${err.message}`, "error");
    }
  });
}
