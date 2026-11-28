/** Feature 06: Entity Resolution Workbench (Side-by-side compare, evidence, merge/cannot-link). */
import { esc, get, post, badge, showToast } from "../api.js";

export async function renderResolution(view) {
  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot cyan"></span> ENTITY RESOLUTION</div>
        <h2>Entity Resolution Workbench</h2>
        <p class="view-sub">Compare candidate entities side-by-side with matching evidence, external IDs, and execute merge or cannot-link.</p>
      </div>
      <a href="#/admin" class="btn-subtle" style="text-decoration:none;">Open Full Admin Queue ↗</a>
    </div>

    <div class="panel">
      <div class="grid-2">
        <div class="form-group">
          <label>Left Entity (Survivor Candidate)</label>
          <input id="res-left" placeholder="urn:world:entity:…" class="input-text">
        </div>
        <div class="form-group">
          <label>Right Entity (Duplicate Candidate)</label>
          <input id="res-right" placeholder="urn:world:entity:…" class="input-text">
        </div>
      </div>
      <div class="row" style="margin-top:10px;gap:10px;">
        <button id="res-compare-btn" class="btn-primary">⚖️ Compare Side-by-Side</button>
        <button id="res-load-sample" class="btn-subtle">Load First 2 Entities</button>
      </div>
    </div>

    <div id="res-compare-output" style="margin-top:16px;"></div>`;

  view.querySelector("#res-load-sample")?.addEventListener("click", async () => {
    try {
      const data = await get("/api/admin/entities/search?q=&limit=2");
      if ((data.items || []).length >= 2) {
        view.querySelector("#res-left").value = data.items[0].entity_id;
        view.querySelector("#res-right").value = data.items[1].entity_id;
      } else {
        showToast("Need at least 2 entities in log", "warn");
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  view.querySelector("#res-compare-btn")?.addEventListener("click", async () => {
    const left = view.querySelector("#res-left").value.trim();
    const right = view.querySelector("#res-right").value.trim();
    const out = view.querySelector("#res-compare-output");
    if (!left || !right) return;
    try {
      const cmp = await get(`/api/platform/resolution/compare?left=${encodeURIComponent(left)}&right=${encodeURIComponent(right)}`);
      const ev = cmp.matching_evidence || {};
      out.innerHTML = `
        <div class="panel" style="margin-bottom:14px;">
          <div class="row section-heading">
            <h4>Matching Evidence</h4>
            ${badge(ev.score >= 0.7 ? "ok" : "warn", `Score ${(ev.score * 100).toFixed(0)}%`)}
          </div>
          <p class="view-sub">Same Type: <strong>${ev.same_entity_type}</strong> · Shared Aliases: <strong>${esc((ev.shared_aliases || []).join(", ") || "None")}</strong></p>
        </div>
        <div class="grid-2">
          ${["left", "right"]
            .map((side) => {
              const e = cmp[side];
              return `<div class="panel">
                <h4>${side === "left" ? "Left (Keeper)" : "Right (Candidate)"}</h4>
                <table class="data">
                  <tbody>
                    <tr><td>ID</td><td class="mono" style="font-size:11px;">${esc(e.entity_id)}</td></tr>
                    <tr><td>Type</td><td class="mono">${esc(e.entity_type)}</td></tr>
                    <tr><td>Aliases</td><td>${esc((e.aliases || []).join(", ") || "—")}</td></tr>
                    <tr><td>Location</td><td class="mono">${esc(e.location_uri || "—")}</td></tr>
                  </tbody>
                </table>
              </div>`;
            })
            .join("")}
        </div>
        <div class="row" style="margin-top:12px;gap:10px;">
          <button id="res-merge-btn" class="btn-primary">Merge Right → Left</button>
        </div>`;

      out.querySelector("#res-merge-btn")?.addEventListener("click", async () => {
        try {
          await post("/api/admin/merge", {
            survivor_id: cmp.left.entity_id,
            duplicate_id: cmp.right.entity_id,
            reason: "Merged via Entity Resolution Workbench",
            actor: "console-operator",
          });
          showToast("Entities merged successfully", "ok");
        } catch (err) {
          showToast(`Merge failed: ${err.message}`, "error");
        }
      });
    } catch (err) {
      out.innerHTML = `<p class="error-text">${esc(err.message)}</p>`;
    }
  });
}
