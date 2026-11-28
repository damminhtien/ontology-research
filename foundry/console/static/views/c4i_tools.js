/** C4I Tactical Engine: IFF classification, CPA/Intercept math, Radar Horizon check,
 * Geofence intrusion detection, C2 Tasking Orders, Multi-INT alerts, and AAR Briefing export.
 */
import { esc } from "../api.js";

const STORAGE_IFF = "foundry.c4i.iff";
const STORAGE_ORDERS = "foundry.c4i.orders";
const STORAGE_DRAWINGS = "foundry.c4i.drawings";

export const IFF_META = {
  FRIENDLY: { label: "FRIENDLY", color: "#38bdf8", code: "FRD" },
  NEUTRAL: { label: "NEUTRAL", color: "#34d399", code: "NEU" },
  SUSPECT: { label: "SUSPECT", color: "#fbbf24", code: "SUS" },
  HOSTILE: { label: "HOSTILE", color: "#f43f5e", code: "HOS" },
};

export const WATCHBOX_ZONES = [
  {
    id: "wb-truongsa",
    name: "Trường Sa Watchbox (Restricted)",
    severity: "CRITICAL",
    bounds: [
      [7.8, 111.0],
      [11.2, 115.0],
    ],
  },
  {
    id: "wb-hoangsa",
    name: "Hoàng Sa ADIZ / Maritime Zone",
    severity: "WARNING",
    bounds: [
      [15.4, 111.0],
      [17.4, 113.2],
    ],
  },
  {
    id: "wb-camranh",
    name: "Cam Ranh Naval Approach",
    severity: "INFO",
    bounds: [
      [11.5, 108.8],
      [12.5, 110.0],
    ],
  },
];

export function loadIffMap() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_IFF) || "{}");
  } catch {
    return {};
  }
}

export function saveIffStatus(entityId, status) {
  const map = loadIffMap();
  map[entityId] = status;
  localStorage.setItem(STORAGE_IFF, JSON.stringify(map));
  return map;
}

export function getEntityIff(feature, iffMap) {
  const props = feature.properties || {};
  const id = props.entity_id || props.name;
  if (id && iffMap[id]) return iffMap[id];
  if (props.location_conflict) return "SUSPECT";
  return "FRIENDLY";
}

export function loadC2Orders() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_ORDERS) || "[]");
  } catch {
    return [];
  }
}

export function createC2Order({ targetId, targetName, orderType, priority, notes }) {
  const orders = loadC2Orders();
  const order = {
    id: `ORD-${Date.now().toString(36).toUpperCase()}`,
    targetId,
    targetName,
    orderType,
    priority,
    notes: notes || "",
    status: "DISPATCHED",
    issuedAt: new Date().toISOString(),
  };
  orders.unshift(order);
  localStorage.setItem(STORAGE_ORDERS, JSON.stringify(orders.slice(0, 50)));
  return order;
}

export function updateC2OrderStatus(orderId, status) {
  const orders = loadC2Orders().map((o) => (o.id === orderId ? { ...o, status } : o));
  localStorage.setItem(STORAGE_ORDERS, JSON.stringify(orders));
  return orders;
}

export function loadTacticalDrawings() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_DRAWINGS) || "[]");
  } catch {
    return [];
  }
}

export function saveTacticalDrawing(drawing) {
  const list = loadTacticalDrawings();
  list.push(drawing);
  localStorage.setItem(STORAGE_DRAWINGS, JSON.stringify(list));
  return list;
}

export function clearTacticalDrawings() {
  localStorage.removeItem(STORAGE_DRAWINGS);
}

export function haversineKm(lat1, lon1, lat2, lon2) {
  const R = 6371.0;
  const dLat = ((lat2 - lat1) * Math.PI) / 180;
  const dLon = ((lon2 - lon1) * Math.PI) / 180;
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos((lat1 * Math.PI) / 180) * Math.cos((lat2 * Math.PI) / 180) * Math.sin(dLon / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

export function bearingDeg(lat1, lon1, lat2, lon2) {
  const y = Math.sin(((lon2 - lon1) * Math.PI) / 180) * Math.cos((lat2 * Math.PI) / 180);
  const x =
    Math.cos((lat1 * Math.PI) / 180) * Math.sin((lat2 * Math.PI) / 180) -
    Math.sin((lat1 * Math.PI) / 180) *
      Math.cos((lat2 * Math.PI) / 180) *
      Math.cos(((lon2 - lon1) * Math.PI) / 180);
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

/** Compute Closest Point of Approach (CPA) & Intercept ETA between two point targets. */
export function computeCpaAndIntercept(f1, f2) {
  const [lon1, lat1] = f1.geometry.coordinates;
  const [lon2, lat2] = f2.geometry.coordinates;
  const distKm = haversineKm(lat1, lon1, lat2, lon2);
  const distNm = distKm / 1.852;
  const brg = bearingDeg(lat1, lon1, lat2, lon2);

  const spd1 = Math.max(f1.properties?._speed ?? 14, 1);
  const spd2 = Math.max(f2.properties?._speed ?? 12, 1);
  const hdg1 = ((f1.properties?._heading ?? 0) * Math.PI) / 180;
  const hdg2 = ((f2.properties?._heading ?? 0) * Math.PI) / 180;

  // Relative velocity in NM/hr (approx local flat tangent)
  const vx = spd2 * Math.sin(hdg2) - spd1 * Math.sin(hdg1);
  const vy = spd2 * Math.cos(hdg2) - spd1 * Math.cos(hdg1);
  const dx = (lon2 - lon1) * 60 * Math.cos((lat1 * Math.PI) / 180);
  const dy = (lat2 - lat1) * 60;

  const vSq = vx * vx + vy * vy;
  let tcpaHrs = 0;
  if (vSq > 0.01) {
    tcpaHrs = Math.max(0, -(dx * vx + dy * vy) / vSq);
  }
  const cpaX = dx + vx * tcpaHrs;
  const cpaY = dy + vy * tcpaHrs;
  const cpaNm = Math.hypot(cpaX, cpaY);
  const interceptEtaHrs = distNm / spd1;

  return {
    name1: f1.properties?.name || f1.properties?.entity_id,
    name2: f2.properties?.name || f2.properties?.entity_id,
    distNm,
    distKm,
    bearing: brg,
    cpaNm,
    tcpaMin: tcpaHrs * 60,
    interceptEtaHrs,
  };
}

/** Evaluate Radar Horizon / Coverage against coastal radar stations. */
export function evaluateRadarHorizon(lat, lon, radarStations) {
  let nearest = null;
  let minKm = Infinity;
  const covering = [];

  radarStations.forEach((st) => {
    const dKm = haversineKm(lat, lon, st.lat, st.lon);
    if (dKm < minKm) {
      minKm = dKm;
      nearest = st;
    }
    if (dKm <= st.rangeKm) {
      covering.push({ name: st.name, distKm: dKm, rangeKm: st.rangeKm });
    }
  });

  return {
    covered: covering.length > 0,
    covering,
    nearestName: nearest?.name || "None",
    nearestKm: minKm,
  };
}

/** Detect targets inside C4I Watchbox Geofences + generate Multi-INT alerts. */
export function evaluateGeofencesAndInt(features, iffMap) {
  const alerts = [];
  features.forEach((f) => {
    if (f.geometry?.type !== "Point" || !Array.isArray(f.geometry.coordinates)) return;
    const [lon, lat] = f.geometry.coordinates;
    const props = f.properties || {};
    const name = props.name || props.entity_id;
    const iff = getEntityIff(f, iffMap);

    if (props.location_conflict) {
      alerts.push({
        severity: "CRITICAL",
        channel: "GEO-FUSION",
        title: `Location conflict on ${name}`,
        detail: `${(props.source_ids || []).join(", ")} disagree`,
        lat,
        lon,
      });
    }

    if (iff === "HOSTILE" || iff === "SUSPECT") {
      alerts.push({
        severity: iff === "HOSTILE" ? "CRITICAL" : "WARNING",
        channel: "IFF-TRACK",
        title: `${iff} target tracked: ${name}`,
        detail: `HDG ${Math.round(props._heading ?? 0)}° · ${props._speed ?? 12} kt`,
        lat,
        lon,
      });
    }

    WATCHBOX_ZONES.forEach((wb) => {
      const [[sLat, wLon], [nLat, eLon]] = wb.bounds;
      if (lat >= sLat && lat <= nLat && lon >= wLon && lon <= eLon) {
        alerts.push({
          severity: wb.severity,
          channel: "GEOFENCE",
          title: `${name} inside ${wb.name}`,
          detail: `${lat.toFixed(3)}°, ${lon.toFixed(3)}°`,
          lat,
          lon,
        });
      }
    });
  });
  return alerts;
}

/** Build downloadable C4I After-Action Review / COP Briefing Markdown. */
export function buildC4iBriefingMarkdown({ posture, features, iffMap, alerts, orders }) {
  const counts = { FRIENDLY: 0, NEUTRAL: 0, SUSPECT: 0, HOSTILE: 0 };
  features.forEach((f) => {
    const iff = getEntityIff(f, iffMap);
    counts[iff] = (counts[iff] || 0) + 1;
  });

  const lines = [
    `# C4I COMMON OPERATIONAL PICTURE (COP) BRIEFING`,
    `- **Generated (UTC)**: ${new Date().toISOString()}`,
    `- **Command Posture**: ${posture}`,
    `- **Total Tracked Assets**: ${features.length}`,
    `- **IFF Breakdown**: Friendly=${counts.FRIENDLY}, Neutral=${counts.NEUTRAL}, Suspect=${counts.SUSPECT}, Hostile=${counts.HOSTILE}`,
    ``,
    `## Active Geofence & Multi-INT Alerts (${alerts.length})`,
    ...alerts.slice(0, 20).map((a) => `- **[${a.severity}] [${a.channel}]** ${a.title} — ${a.detail}`),
    ``,
    `## C2 Tasking Orders (${orders.length})`,
    ...orders.slice(0, 20).map((o) => `- **${o.id}** [${o.status}] ${o.orderType} → ${o.targetName} (${o.priority})`),
  ];
  return lines.join("\n");
}

export function renderAlertsHtml(alerts) {
  if (!alerts.length) {
    return `<p class="empty" style="padding:10px;">All watchboxes clear. No active alerts.</p>`;
  }
  return alerts
    .slice(0, 30)
    .map(
      (a) => `
      <div class="c4i-alert-row sev-${esc(a.severity.toLowerCase())}" data-lat="${a.lat}" data-lon="${a.lon}">
        <div class="c4i-alert-top">
          <span class="badge ${a.severity === "CRITICAL" ? "error" : a.severity === "WARNING" ? "warn" : "info"}">${esc(a.severity)}</span>
          <span class="mono" style="font-size:10px;opacity:0.75;">${esc(a.channel)}</span>
        </div>
        <div class="c4i-alert-title">${esc(a.title)}</div>
        <div class="c4i-alert-detail">${esc(a.detail)}</div>
      </div>`
    )
    .join("");
}
