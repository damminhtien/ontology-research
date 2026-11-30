/** Fetch helpers for the console API. */

export async function get(path, token) {
  const res = await fetch(path, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? ""));
  }
  return res.json();
}

export async function put(path, body, token) {
  const res = await fetch(path, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
  });
  const payload = await res.json().catch(() => ({ detail: res.statusText }));
  if (!res.ok) {
    throw new Error(typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail ?? ""));
  }
  return payload;
}

export async function post(path, body, token) {
  const res = await fetch(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
  });
  const payload = await res.json().catch(() => ({ detail: res.statusText }));
  if (!res.ok) {
    throw new Error(typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail ?? ""));
  }
  return payload;
}

export function esc(text) {
  const el = document.createElement("span");
  el.textContent = text ?? "";
  return el.innerHTML;
}

export function badge(status, label) {
  const cls = { ok: "ok", warn: "warn", error: "error", info: "info" }[status] ?? "info";
  return `<span class="badge ${cls}">${esc(label ?? status)}</span>`;
}

export function severityBadge(severity) {
  const map = { NONE: ["info", "NONE"], PATCH: ["ok", "PATCH"], MINOR: ["warn", "MINOR"], MAJOR: ["error", "MAJOR"] };
  const [cls, label] = map[severity] ?? ["info", severity];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

export function showToast(message, type = "info", duration = 3500) {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const toast = document.createElement("div");
  toast.className = `toast toast-${type}`;
  toast.innerHTML = `<span class="toast-icon">${type === "ok" ? "✓" : type === "error" ? "✕" : "ℹ"}</span><span class="toast-msg">${esc(message)}</span>`;
  container.appendChild(toast);
  setTimeout(() => {
    toast.classList.add("fade-out");
    setTimeout(() => toast.remove(), 400);
  }, duration);
}

export async function copyToClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    showToast("Copied to clipboard!", "ok", 2000);
    return true;
  } catch {
    showToast("Failed to copy", "warn", 2000);
    return false;
  }
}

export function formatCoords(lat, lon) {
  if (lat == null || lon == null) return "—";
  const ns = lat >= 0 ? "N" : "S";
  const ew = lon >= 0 ? "E" : "W";
  return `${Math.abs(lat).toFixed(4)}°${ns}, ${Math.abs(lon).toFixed(4)}°${ew}`;
}
