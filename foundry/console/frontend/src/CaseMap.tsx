import { geoGraticule, geoMercator, geoPath } from "d3";
import { useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { feature } from "topojson-client";
import type { Topology } from "topojson-specification";
import land from "world-atlas/land-50m.json";
import type { CaseSummary, Place, Study } from "./caseTypes";

// Project once in logical map units. No tile service, remote requests or ship tracks.
const projection = geoMercator().center([114, 13]).translate([0, 0]).scale(180 / Math.PI)
  .precision(0.003).clipExtent([[-45, -40], [45, 40]]);
const path = geoPath(projection);
const landPath = path(feature(land as unknown as Topology, "land")) ?? "";
const grid = path(geoGraticule().extent([[74, -20], [154, 45]]).step([2,2])()) ?? "";
const names: [string, number, number][] = [
  ["VIỆT NAM", 106.6, 15.7], ["LUZON", 121.3, 17.4], ["PALAWAN", 118.6, 9.4],
  ["HẢI NAM", 109.65, 19.18],
];
const types = {
  reference: "Địa danh", reported: "Vị trí được báo cáo", area: "Vùng minh họa", simulation: "Mô phỏng",
};
const origin: [number, number] = [0, 0];

function Attribution({place, study}: {place: Place; study: Study}) {
  const record = Object.values(study.records).find(r => r.source === place.source);
  const url = place.url ?? record?.url;
  return <div className="rp-location">
    <b>{types[place.precision]}</b> · {place.note}{" "}
    {url && <a href={url} target="_blank" rel="noopener noreferrer">Nguồn ↗</a>}
  </div>;
}

type View = { zoom: number; x: number; y: number };
const initial: View = {zoom: 1, x: 0, y: 0};

export default function CaseMap({study, cases, index, pause}: {
  study: Study; cases: CaseSummary[]; index: number; pause: () => void;
}) {
  const step = study.timeline[index];
  const [view, setView] = useState(initial);
  const [overview, setOverview] = useState(true);
  const [active, setActive] = useState("");
  const chart = useRef<HTMLDivElement>(null);
  const [{width, height}, setSize] = useState({width: 600, height: 320});
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) => setSize(entry.contentRect));
    observer.observe(chart.current!);
    return () => observer.disconnect();
  }, []);
  const drag = useRef<{x: number; y: number; view: View} | null>(null);
  const points = step.places.map(key => study.places[key]);
  const selected = step.places.includes(active) ? study.places[active] : points[0];
  const coords = points.map(p => projection(p.coordinates)!);
  const center = overview ? origin : coords.reduce((sum,p) =>
    [sum[0] + p[0] / points.length, sum[1] + p[1] / points.length], [0,0]);
  const scale = Math.min(width / 19, height / 13) * (overview ? 1 : 2) * view.zoom;
  const x = width / 2 + view.x - center[0]*scale;
  const y = height / 2 + view.y - center[1]*scale;
  const zoom = (by: number) => setView(old => {
    const next = Math.max(1, Math.min(4, old.zoom * by));
    return {zoom: next, x: old.x * next/old.zoom, y: old.y * next/old.zoom};
  });

  function position(coordinates: Place["coordinates"]) {
    const [lon, lat] = projection(coordinates)!;
    return {left: x + lon*scale, top: y + lat*scale};
  }

  return <div className="rp-map">
    <div className="rp-heading">
      <h2>Biển Đông</h2>
      <button aria-pressed={!overview} onClick={() => {setOverview(!overview); setView(initial);}}>
        {overview ? "Xem gần" : "Cả 3 hồ sơ"}
      </button>
    </div>
    <div className="rp-chart" ref={chart}>
      <svg role="img" aria-label={points.map(p => p.name).join(", ")}
        onPointerDown={e => {
          pause();
          e.currentTarget.setPointerCapture(e.pointerId);
          drag.current = {view, x: e.clientX, y: e.clientY};
        }}
        onPointerMove={e => {
          if (!drag.current) return;
          const start = drag.current;
          const dx = start.view.x + e.clientX - start.x;
          const dy = start.view.y + e.clientY - start.y;
          setView({...start.view, x: Math.max(-12*scale, Math.min(12*scale,dx)), y: Math.max(-9*scale,Math.min(9*scale,dy))});
        }}
        onLostPointerCapture={() => {drag.current = null;}}>
        <g transform={`translate(${x} ${y}) scale(${scale})`}>
          <path d={landPath} fill="none" stroke="#1d6275" strokeOpacity=".45" strokeWidth={8/scale} />
          <path d={landPath} fill="#244856" stroke="#568692" strokeWidth={1/scale} />
          <path d={grid} fill="none" stroke="#8cceea" strokeOpacity=".16" strokeWidth={.7/scale} />
        </g>
        {names.map(([name,lon,lat]) => {
          const {left,top} = position([lon,lat]);
          if (top < 16 || top > height-10 || left < 34 || left > width-34) return null;
          if (top < 116 && left > width-80) return null;
          return <text key={name} x={left} y={top} textAnchor="middle">{name}</text>;
        })}
      </svg>
      {overview && cases.filter(c => c.id !== study.id).map(c =>
        <Link key={c.id} className={`rp-pin rp-inactive rp-other-${c.anchor.precision}`} style={position(c.anchor.coordinates)}
          to={`?case=${c.id}&tab=map`} title={c.category}>
          <span>{c.name}{c.simulated ? " · Mô phỏng" : ""}</span>
        </Link>)}
      {points.map((place, i) => {
        const below = i > 0 || place.precision === "area" || (study.simulated && index === 0);
        return <button className={`rp-pin rp-${place.precision} ${below ? "below" : ""}`}
          key={step.places[i]} style={position(place.coordinates)} aria-pressed={place === selected}
          onClick={() => {pause(); setActive(step.places[i]); setOverview(false); setView(initial);}}>
          <span>{place.name}<small>{step.date}</small></span>
        </button>;
      })}
      <div className="rp-zoom">
        <button aria-label="Phóng to bản đồ" disabled={view.zoom >= 4}
          onClick={() => overview ? setOverview(false) : zoom(1.5)}>+</button>
        <button aria-label="Thu nhỏ bản đồ" disabled={overview}
          onClick={() => view.zoom <= 1 ? setOverview(true) : zoom(1/1.5)}>−</button>
        <button aria-label="Đặt lại bản đồ" onClick={() => {setOverview(true); setView(initial);}}>⌖</button>
      </div>
      <div className="rp-north" aria-label="Hướng bắc">▲<br />B</div>
      <a className="rp-credit" href="https://github.com/topojson/world-atlas" target="_blank" rel="noopener noreferrer">Natural Earth · 1:50m</a>
    </div>
    <Attribution study={study} place={selected} />
  </div>;
}
