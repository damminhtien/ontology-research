/** Feature 04: Ontology Studio IDE (Inspect modules, draft Turtle/SHACL, validate before publish). */
import { esc, get, post, badge, showToast } from "../api.js";

export async function renderOntologyStudio(view) {
  const data = await get("/api/platform/studio/schema");
  const modules = data.modules || [];

  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot cyan"></span> ONTOLOGY ENGINEERING</div>
        <h2>Ontology Studio</h2>
        <p class="view-sub">Inspect module axioms, edit Turtle &amp; SHACL drafts, and run syntax + conformance checks before release.</p>
      </div>
      <div class="row">
        <a href="#/impact" class="btn-subtle" style="text-decoration:none;">Impact Analysis</a>
        <a href="#/versions" class="btn-subtle" style="text-decoration:none;">Versions</a>
      </div>
    </div>

    <div class="grid-2" style="grid-template-columns: 1fr 2fr;">
      <aside class="panel">
        <h4>Ontology Modules (${modules.length})</h4>
        <div class="analytics-bars" id="studio-module-list">
          ${modules
            .map(
              (m, idx) => `
            <div class="sitrep-item studio-mod-item" data-idx="${idx}">
              <div class="sitrep-item-top"><strong>${esc(m.name)}</strong><span class="badge info">${esc(m.version)}</span></div>
              <div class="sitrep-item-meta"><span>${m.classes} classes · ${m.properties} props</span></div>
            </div>`
            )
            .join("")}
        </div>
      </aside>
      <section class="panel">
        <div class="row section-heading">
          <h4 id="studio-active-title">${esc(modules[0]?.name || "Draft")}</h4>
          <button id="studio-validate-btn" class="btn-primary">✓ Validate Draft &amp; SHACL</button>
        </div>
        <textarea id="studio-editor" class="studio-code-editor" spellcheck="false">${esc(modules[0]?.turtle || "")}</textarea>
        <div id="studio-validation-out" style="margin-top:12px;"></div>
      </section>
    </div>`;

  const editor = view.querySelector("#studio-editor");
  const titleEl = view.querySelector("#studio-active-title");

  view.querySelectorAll(".studio-mod-item").forEach((el) => {
    el.addEventListener("click", () => {
      const m = modules[Number(el.dataset.idx)];
      if (!m) return;
      titleEl.textContent = `${m.name} (${m.version})`;
      editor.value = m.turtle || "";
    });
  });

  view.querySelector("#studio-validate-btn")?.addEventListener("click", async () => {
    const out = view.querySelector("#studio-validation-out");
    try {
      const res = await post("/api/platform/studio/validate-draft", {
        turtle: editor.value,
        validate_shacl: true,
      });
      if (!res.syntax_valid) {
        out.innerHTML = `<div class="panel">${badge("error", "SYNTAX ERROR")} <pre class="crawl-output">${esc(res.error)}</pre></div>`;
        return;
      }
      out.innerHTML = `
        <div class="panel">
          <div class="row section-heading">
            ${badge(res.conforms ? "ok" : "error", res.conforms ? "SHACL CONFORMANT" : "SHACL VIOLATIONS")}
            <span class="mono">${res.triples} triples · ${res.classes} classes · ${res.properties} props · ${res.duration_ms}ms</span>
          </div>
          <pre class="crawl-output" style="margin-top:8px;">${esc(res.summary)}</pre>
        </div>`;
      showToast("Draft validated", res.conforms ? "ok" : "warn");
    } catch (err) {
      showToast(`Validation error: ${err.message}`, "error");
    }
  });
}
