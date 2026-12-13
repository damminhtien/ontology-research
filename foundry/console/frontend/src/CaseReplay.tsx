import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import CaseMap from "./CaseMap";
import type { CaseSummary, Study } from "./caseTypes";
import { buildScene, type Scene } from "./replayGraph";
import "./case-replay.css";

type Props = {
  study: Study;
  cases: CaseSummary[];
  index: number;
  seek: (index: number) => void;
  evidence: (ids: string[]) => ReactNode;
};

const playbackIcons = {
  play: "M7 4L20 12 7 20Z", pause: "M6 5h4v14H6zM14 5h4v14h-4z",
  back: "M5 5h2v14H5zM19 5L8 12l11 7z", next: "M17 5h2v14h-2zM5 5l11 7-11 7z",
};

function SymbolIcon({name}: {name: keyof typeof playbackIcons}) {
  return <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24">
    <path d={playbackIcons[name]} fill="currentColor" />
  </svg>;
}

function Network({scene, focus, onFocus}: {scene: Scene; focus: string; onFocus: (id: string) => void}) {
  const {columns, links, nodes} = scene;
  if (!nodes.size) return <p className="rp-empty">Chưa có nguồn nào xác định được thời điểm công bố trước mốc này. Bỏ lọc để xem tư liệu hồi cứu.</p>;
  const points = new Map<string, [number, number]>();
  const largest = Math.max(...columns.map(c => c.length));
  const compact = new Set(columns.filter(col => col.length > 5).flat());
  columns.forEach((col, i) => col.forEach((node, j) => {
    const spread = Math.min(100 / col.length, 33);
    points.set(node.id, [(i+.5)*100/columns.length, 50 + (j-(col.length-1)/2)*spread]);
  }));
  const touches = (a: string, b: string) => a === focus || b === focus;
  const adjacent = new Set(links.filter(l => touches(l.from,l.to)).flatMap(l => [l.from,l.to]));
  const node = nodes.get(focus);
  return <>
    <div className="rp-scroll" key={columns.length + ":" + largest}>
    <div className="rp-network" style={{minHeight: largest * (compact.size ? 37 : 65)}}>
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {links.map(({from,to,label}) => {
          const [a,b] = points.get(from)!;
          const [c,d] = points.get(to)!;
          const mid = a === c ? a + 62 / columns.length : (a+c)/2;
          return <path key={from+to+label} d={`M${a},${b} C${mid},${b} ${mid},${d} ${c},${d}`}
            vectorEffect="non-scaling-stroke" stroke={nodes.get(from)?.group === "source" ? "#38c7d9" : "#ad97f5"}
            opacity={!focus || touches(from,to) ? 1 : .14} strokeWidth={touches(from,to) ? 2.8 : 1.6} fill="none" />;
        })}
      </svg>
      {[...nodes.values()].map(n => {
        const [x,y] = points.get(n.id)!;
        return <button key={n.id} title={n.name} aria-pressed={focus === n.id}
          style={{left:x+"%", top:y+"%", width: 79 / columns.length + "%"}}
          className={`rp-node ${n.group} ${compact.has(n) ? "compact" : ""} ${focus && !adjacent.has(n.id) ? "faint" : ""}`}
          onClick={() => onFocus(focus === n.id ? "" : n.id)}>
          <small>{n.type}</small><span>{n.name}</span>
        </button>;
      })}
    </div>
    </div>
    <div className="rp-explain" aria-live="polite">
      {node ? <>
        <button aria-label="Bỏ chọn nút" onClick={() => onFocus("")}>×</button>
        {links.filter(l => touches(l.from,l.to)).map(l =>
          <div key={l.from+l.to+l.label}>
            {nodes.get(l.from)?.name} <b>→ {l.label} →</b> {nodes.get(l.to)?.name}
          </div>)}
      </> : <span>Chọn một nút để xem chiều quan hệ và các bản ghi liên quan.</span>}
    </div>
  </>;
}

export default function CaseReplay({study, cases, index, seek, evidence}: Props) {
  const [running, setRunning] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [knownOnly, setKnownOnly] = useState(false);
  const [focus, setFocus] = useState("");
  const ticks = useRef<HTMLDivElement>(null);
  const last = study.timeline.length - 1;
  const step = study.timeline[index];
  const scene = buildScene(study, index, knownOnly);
  const end = index === last;
  const selected = scene.nodes.has(focus) ? focus : "";
  const pause = () => setRunning(false);
  function jump(i: number) {
    pause();
    setFocus("");
    seek(i);
  }
  function play() {
    setFocus("");
    if (end) seek(0);
    setRunning(!running);
  }
  useEffect(() => {
    const list = ticks.current!;
    const tick = list.children[index] as HTMLElement;
    list.scrollLeft = tick.offsetLeft - (list.clientWidth - tick.clientWidth) / 2;
  }, [index]);
  useEffect(() => {
    if (!running) return;
    if (end) {
      setRunning(false);
      return;
    }
    const timer = window.setTimeout(() => seek(index + 1), 4000 / speed);
    return () => window.clearTimeout(timer);
  }, [running, index, end, speed, seek]);
  useEffect(() => {
    function stopHidden() { if (document.hidden) pause(); }
    document.addEventListener("visibilitychange", stopHidden);
    return () => document.removeEventListener("visibilitychange", stopHidden);
  }, []);

  const neighbours = scene.links.filter(l => l.from === selected || l.to === selected);
  const direct = neighbours.flatMap(l => l.records);
  const through = new Set(neighbours.flatMap(l => [l.from,l.to]));
  const keys = !selected ? scene.visible : [...new Set(direct.length ? direct :
    scene.links.filter(l => through.has(l.to)).flatMap(l => l.records))];
  const timings = step.frame.timing;
  const later = step.records.filter(k => timings[k] === "later").length;
  const unknown = step.records.filter(k => timings[k] === "unknown").length;
  const action = running ? "Tạm dừng" : end ? "Phát lại từ đầu" : "Phát diễn biến";

  return <div className="rp">
    <div className="rp-title">
      <div><span className={study.simulated ? "sim" : ""}>{study.simulated ? "Mô phỏng" : "Hồi cứu"}</span>
        {study.period} · {study.zone}</div>
      <h1>{study.title}</h1>
    </div>
    <div className="rp-panels">
      <CaseMap study={study} cases={cases} index={index} pause={pause} />
      <div className="rp-graph">
        <div className="rp-heading">
          <h2>Đồ thị liên kết</h2>
          <span>{scene.columns[0]?.length ?? 0} nguồn · {scene.links.length} liên kết</span>
        </div>
        <Network scene={scene} focus={selected} onFocus={id => {pause(); setFocus(id);}} />
      </div>
    </div>
    <div className="rp-player">
      <div className="rp-transport">
        <button aria-label="Mốc trước" disabled={index===0} onClick={() => jump(index-1)}><SymbolIcon name="back" /></button>
        <button className="rp-play" aria-label={action} title={action} onClick={play}><SymbolIcon name={running ? "pause" : "play"} /></button>
        <button aria-label="Mốc tiếp theo" disabled={end} onClick={() => jump(index+1)}><SymbolIcon name="next" /></button>
        <span>Mốc {index+1}/{last+1}</span>
        <input type="range" aria-label="Mốc diễn biến" min={0} max={last} value={index}
          aria-valuetext={step.date+" · "+step.title} onChange={e => jump(e.target.valueAsNumber)} />
        <select aria-label="Tốc độ phát" value={speed} onChange={e => setSpeed(Number(e.target.value))}>
          {[0.5,1,2,4].map(v => <option key={v} value={v}>{v}×</option>)}
        </select>
      </div>
      <div className="rp-ticks" ref={ticks}>
        {study.timeline.map((entry,i) => <button key={entry.at} title={entry.title} aria-pressed={i===index}
          onClick={() => jump(i)}>{entry.date}</button>)}
      </div>
    </div>
    <article className="rp-notes" onClick={pause}>
      <div aria-live="polite">
        <b>{step.date} · {study.zone}</b>
        <h2>{step.title}</h2>
        <p>{step.description}</p>
      </div>
      <div>
        <div className="rp-filter">
          <h2>Bằng chứng · {keys.length}</h2>
          {!study.simulated && <label><input type="checkbox" checked={knownOnly}
            onChange={e => {setFocus(""); setKnownOnly(e.target.checked);}} /> Chỉ nguồn đã công bố</label>}
        </div>
        {!study.simulated && <small>{step.records.length} bản ghi hồi cứu · {later} công bố sau mốc · {unknown} chưa rõ giờ công bố</small>}
        {!keys.length && <p>Không có bản ghi phù hợp.</p>}
        <div key={index}>{evidence(keys)}</div>
      </div>
    </article>
  </div>;
}
