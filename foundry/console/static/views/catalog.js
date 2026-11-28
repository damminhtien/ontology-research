/** Feature 01: Data Catalog & Lake Explorer. */
import { esc, get, badge, showToast } from "../api.js";

function fmtBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  let val = Number(bytes);
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

export async function renderCatalog(view) {
  const data = await get("/api/platform/catalog");
  const s = data.summary || {};

  view.innerHTML = `
    <div class="platform-header panel">
      <div>
        <div class="live-indicator"><span class="pulse-dot green"></span> DATA MANAGEMENT</div>
        <h2>Data Catalog &amp; Lake Explorer</h2>
        <p class="view-sub">Manage canonical event logs, Parquet lake partitions, sources, schemas, and snapshot checksums.</p>
      </div>
      <div class="row">
        <input id="catalog-search" type="search" placeholder="Search dataset, partition, source…" class="input-text">
        <button id="catalog-export" class="btn-primary">⬇ Export Snapshot</button>
      </div>
    </div>

    <div class="cards">
      <div class="card"><h4>Entities</h4><div class="value mono">${s.total_entities ?? 0}</div><div class="sub">Projected canonical</div></div>
      <div class="card"><h4>Assertions</h4><div class="value mono">${s.total_assertions ?? 0}</div><div class="sub">${s.total_locations ?? 0} located</div></div>
      <div class="card"><h4>Raw Event Log</h4><div class="value mono">${fmtBytes(s.raw_bytes)}</div><div class="sub">JSONL append-only</div></div>
      <div class="card"><h4>Parquet Lake</h4><div class="value mono">${fmtBytes(s.parquet_bytes)}</div><div class="sub">zstd compressed</div></div>
      <div class="card"><h4>Snapshot Checksum</h4><div class="value mono" style="font-size:15px;">${esc(s.snapshot_checksum || "—")}</div><div class="sub">Integrity hash</div></div>
    </div>

    <section class="panel" style="margin-top:16px;">
      <h3 class="section-title" style="margin-top:0;">Registered Datasets</h3>
      <table class="data">
        <thead><tr><th>Dataset</th><th>Format</th><th>Records</th><th>Size</th><th>Path</th><th>Status</th></tr></thead>
        <tbody>
          ${(data.datasets || [])
            .map(
              (d) => `<tr>
                <td><strong>${esc(d.name)}</strong></td>
                <td class="mono">${esc(d.format)}</td>
                <td class="mono">${d.records}</td>
                <td class="mono">${fmtBytes(d.bytes)}</td>
                <td class="mono" style="font-size:11px;">${esc(d.path)}</td>
                <td>${badge(d.status === "active" ? "ok" : "warn", d.status)}</td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </section>

    <div class="grid-2" style="margin-top:16px;">
      <section class="panel">
        <h3 class="section-title" style="margin-top:0;">Data Sources (${(data.sources || []).length})</h3>
        <table class="data">
          <thead><tr><th>Source ID</th><th>Located Records</th><th>Latest Observation</th></tr></thead>
          <tbody>
            ${
              (data.sources || []).length
                ? data.sources
                    .map(
                      (src) => `<tr>
                        <td class="mono">${esc(src.source_id)}</td>
                        <td class="mono">${src.records}</td>
                        <td class="mono">${esc(src.latest_observed_at || "—")}</td>
                      </tr>`
                    )
                    .join("")
                : `<tr><td colspan="3" class="empty">No source-backed positions projected yet.</td></tr>`
            }
          </tbody>
        </table>
      </section>

      <section class="panel">
        <h3 class="section-title" style="margin-top:0;">Parquet Partitions (${(data.partitions || []).length})</h3>
        <div class="table-wrap" style="max-height:260px;">
          <table class="data">
            <thead><tr><th>Partition</th><th>File</th><th>Rows</th><th>Size</th></tr></thead>
            <tbody id="catalog-partitions-body">
              ${
                (data.partitions || []).length
                  ? data.partitions
                      .map(
                        (p) => `<tr>
                          <td class="mono">${esc(p.partition)}</td>
                          <td class="mono" style="font-size:11px;">${esc(p.path)}</td>
                          <td class="mono">${p.rows}</td>
                          <td class="mono">${fmtBytes(p.bytes)}</td>
                        </tr>`
                      )
                      .join("")
                  : `<tr><td colspan="4" class="empty">No Parquet partitions written yet.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </section>
    </div>`;

  view.querySelector("#catalog-export")?.addEventListener("click", () => {
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `data-catalog-snapshot-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
    showToast("Catalog snapshot exported", "ok");
  });
}
