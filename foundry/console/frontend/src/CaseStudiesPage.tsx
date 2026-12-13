import { lazy, Suspense, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { CaseSummary, Frame, Study } from "./caseTypes";
import { displayTime, filterSources, neighbours, reviewsAt } from "./caseStudies.js";
import { displayValue, entityTypes, metrics, relations, statusNames, timeRoles } from "./caseFields";
import CaseSeascape from "./CaseSeascape";
import { stepIndex } from "./replayGraph";
import "./case-studies.css";

const endpoint = "/api/case-studies";
const CaseReplay = lazy(() => import("./CaseReplay"));
const tableStatus: Record<string, string> = {
  unmatched: "Chưa khớp", review_required: "Chờ duyệt", corroborated: "Đã duyệt",
};
const tabs = [
  ["timeline", "Diễn biến", "clock"],
  ["map", "Bản đồ", "map"],
  ["reviews", "Đối chiếu", "compare"],
  ["entities", "Thực thể", "graph"],
  ["sources", "Nguồn dữ liệu", "database"],
] as const;

const paths = {
  map: "M3 6l6-3 6 3 6-3v15l-6 3-6-3-6 3ZM9 3v15M15 6v15",
  book: "M3 4h6l3 2 3-2h6v15h-6l-3 2-3-2H3z M12 6v15",
  clock: "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0 M12 6v6l4 2",
  compare: "M8 4 4 8l4 4M4 8h16M16 12l4 4-4 4M4 16h16",
  graph: "M9 4h6v5H9zM2 16h6v5H2zM16 16h6v5h-6zM12 9v3M5 16v-4h14v4",
  database: "M3 6a9 3 0 1 0 18 0 9 3 0 1 0-18 0 M3 6v12a9 3 0 0 0 18 0V6 M3 12a9 3 0 0 0 18 0",
  download: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  external: "M13 4h7v7m0-7L9 15M9 5H4v15h15v-5",
  next: "m9 6 6 6-6 6",
  calendar: "M4 5h16v16H4zM4 10h16M8 3v4M16 3v4",
  file: "M5 3h9l5 5v13H5zM14 3v6h5M9 13h6M9 17h4",
  check: "m5 12 4 4L19 6",
};

function Icon({ name }: { name: keyof typeof paths }) {
  return <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>;
}

function External({url, label}: {url: string; label: string}) {
  return <a href={url} target="_blank" rel="noopener noreferrer">{label} <Icon name="external" /></a>;
}

function EvidenceList({study, ids, timing}: {study: Study; ids: string[]; timing?: Frame["timing"]}) {
  return <div className="cs-evidence">
    {ids.map(id => {
      const item = study.records[id];
      const source = study.sources[item.source];
      const note = timing?.[id] === "later" ? "Công bố sau mốc" :
        timing?.[id] === "unknown" ? "Chưa rõ giờ công bố" : "";
      return <details key={id}>
        <summary>
          <Icon name="file" />
          <span>{source.name}<small>{[note, item.origin, item.key].filter(Boolean).join(" · ")}</small></span>
          <Icon name="next" />
        </summary>
        <div className="cs-record">
          {item.description && <p>{item.description}</p>}
          <dl>
            {item.entities.length > 0 && <><dt>Đối tượng</dt><dd>{item.entities.map(key => study.entities[key]?.name ?? key).join(", ")}</dd></>}
            {item.date && <><dt>Ngày chụp</dt><dd>{displayTime(item.date)}</dd></>}
            {item.time && <><dt>{timeRoles[item.basis] ?? "Quan sát"}</dt><dd>{displayTime(item.time)}</dd></>}
            {item.recorded && <><dt>Về bờ</dt><dd>{displayTime(item.recorded)}</dd></>}
            {item.issued && item.basis !== "publication" && <><dt>Ngày công bố</dt><dd>{displayTime(item.issued)}</dd></>}
            {Object.entries(item.values).map(([name,value]) =>
              <div key={name}><dt>{metrics[name] ?? name}</dt><dd>{displayValue(value)}</dd></div>)}
            {item.status && <><dt>Đánh giá</dt><dd>{statusNames[item.status]}</dd></>}
          </dl>
          <code>{item.iri}</code>
          {item.url && <External url={item.url} label="Mở tài liệu" />}
        </div>
      </details>;
    })}
  </div>;
}

function Timeline({study, selected, setSelected}: {study: Study; selected: number; setSelected: (i: number) => void}) {
  const item = study.timeline[selected];
  return <div className="cs-grid">
    <div className="cs-panel cs-sequence">
      <div className="cs-heading"><h2>Dòng thời gian</h2><span>{study.timeline.length} mốc · {study.zone}</span></div>
      <div className="cs-steps">
        {study.timeline.map((step, i) => <button key={i} aria-pressed={selected === i}
          onClick={() => setSelected(i)}>
          <i /><span><small>{step.date}</small>{step.title}</span><Icon name="next" />
        </button>)}
      </div>
    </div>
    <article className="cs-panel cs-detail" key={selected} aria-live="polite">
      <div className="cs-meta"><Icon name="calendar" />{item.date} · {study.zone}</div>
      <h2>{item.title}</h2>
      <p>{item.description}</p>
      <h3>Bằng chứng liên quan <span>{item.records.length}</span></h3>
      <EvidenceList study={study} ids={item.records} />
      {item.reading && <aside><h3>Đọc thêm</h3><External {...item.reading} /><p>{item.reading.note}</p></aside>}
    </article>
  </div>;
}

function Comparisons({study}: {study: Study}) {
  const [shift, setShift] = useState(0);
  const replay = !!study.tables[0].clock;
  return <div className="cs-grid cs-wide">
    <div className="cs-panel">
      <h2>Kết quả đối chiếu</h2>
      {study.finding && <p>{study.finding}</p>}
      {replay && <>
        <p>Giờ nhận hồ sơ ngày 18/09 · {study.zone}</p>
        <div className="cs-shifts">
          {study.tables.map((table, i) => <button key={i} aria-pressed={shift === i} onClick={() => setShift(i)}>{table.clock}</button>)}
        </div>
      </>}
      {(replay ? [study.tables[shift]] : study.tables).map(table =>
        <div className="cs-scroll" key={table.title}>
          <table>
            <caption>{table.title}</caption>
            <thead><tr>{table.headers.map(h => <th key={h}>{h}</th>)}</tr></thead>
            <tbody>{table.rows.map((row,i) => <tr key={i}>{row.map((cell,j) =>
              <td key={j}>{tableStatus[cell] ?? displayValue(cell)}</td>)}</tr>)}</tbody>
          </table>
          {!!table.candidates?.length && <>
            <h3>Ứng viên cùng tên gọi {table.candidates[0].alias}</h3>
            {table.candidates.map(c => <p key={c.code}>{c.code} · {c.team}</p>)}
          </>}
        </div>)}
      <aside><h3>Giới hạn dữ liệu</h3><p>{study.limits}</p></aside>
    </div>
    <div className="cs-panel cs-reviews">
      <h2>Đánh giá từ đồ thị</h2>
      {reviewsAt(study.reviews, study.tables[shift].cutoff).map(([id,review]) =>
        <details key={id}>
          <summary>
            <span><small className={review.status}>{statusNames[review.status]} {displayTime(review.recorded)}</small>{review.name}</span>
            <Icon name="next" />
          </summary>
          {review.finding && <p>{review.finding}</p>}
          <p>{review.method}</p>
          <EvidenceList study={study} ids={review.records} />
        </details>)}
    </div>
  </div>;
}

function Entities({study}: {study: Study}) {
  const [focus, setFocus] = useState(study.focus);
  const entity = study.entities[focus];
  const linked = neighbours(study.edges, focus);
  const records = Object.keys(study.records).filter(id => study.records[id].entities.includes(focus));
  return <div className="cs-grid cs-wide">
    <div className="cs-panel cs-graph">
      <label htmlFor="case-entity">Khám phá quan hệ</label>
      <select id="case-entity" value={focus} onChange={e => setFocus(e.target.value)}>
        {Object.entries(study.entities).sort(([,a],[,b]) => a.name.localeCompare(b.name, "vi"))
          .map(([id,entry]) => <option key={id} value={id}>{entry.name} · {entityTypes[entry.type]}</option>)}
      </select>
      <div className="cs-node"><Icon name="graph" />{entity.name}</div>
      <div className="cs-branches">
        {linked.map(edge => <button key={edge.relation + edge.id} onClick={() => setFocus(edge.id)}>
          <span><small>{edge.incoming ? "← " : "→ "}{relations[edge.relation] ?? edge.relation}</small>
            {study.entities[edge.id].name}
            {edge.recorded && <small>Đã duyệt · {displayTime(edge.recorded)}</small>}
          </span><Icon name="next" />
        </button>)}
      </div>
      {!linked.length && <p>Thực thể này chỉ được mô tả qua các bản ghi nguồn.</p>}
    </div>
    <article className="cs-panel cs-detail" key={focus}>
      <div className="cs-meta">{entityTypes[entity.type]} · {entity.type}</div>
      <h2>{entity.name}</h2>
      {entity.code && <p>Mã định danh · {entity.code}</p>}
      {!!entity.aliases.length && <p>Tên khác · {entity.aliases.join(", ")}</p>}
      <code>{entity.iri}</code>
      {!!entity.sources.length && <><h3>Nguồn mô tả</h3>
        <p>{entity.sources.map(id => study.sources[id].name).join(" · ")}</p></>}
      <h3>Bản ghi trực tiếp <span>{records.length}</span></h3>
      <EvidenceList study={study} ids={records} />
      {!records.length && <p>Không có quan sát trực tiếp cho thực thể này.</p>}
    </article>
  </div>;
}

function Sources({study}: {study: Study}) {
  const [query, setQuery] = useState("");
  const sources = filterSources(study.sources, study.records, query);
  const readings = study.timeline.flatMap(step => step.reading ?? []);
  return <div className="cs-panel">
    <div className="cs-heading">
      <h2>{sources.length} nguồn trong đồ thị</h2>
      <input type="search" data-role="search" aria-label="Tìm nguồn hoặc bản ghi" placeholder="Tìm nguồn, mã, nội dung…"
        value={query} onChange={e => setQuery(e.target.value)} />
    </div>
    {!sources.length && <p>Không có bản ghi phù hợp. <button onClick={() => setQuery("")}>Xóa bộ lọc</button></p>}
    <div className="cs-catalog">
      {sources.map(({id,keys}) => <div key={id}>
        <h3>{study.sources[id].types.join(" · ")}</h3>
        <EvidenceList study={study} ids={keys} />
      </div>)}
    </div>
    {!!readings.length && !query && <aside>
      <h3>Tài liệu bổ sung ngoài đồ thị</h3>
      {readings.map(item => <p key={item.url}><External {...item} /> · {item.note}</p>)}
    </aside>}
  </div>;
}

function useResource<T>(path: string) {
  const [value, setValue] = useState<T>();
  const [error, setError] = useState(false);
  const [version, retry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError(false);
    fetch(path, {signal: controller.signal}).then(response => {
      if (!response.ok) throw new Error(String(response.status));
      return response.json();
    }).then(data => { if (!controller.signal.aborted) setValue(data); })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [path, version]);
  const state = error ? <p role="alert">Không tải được dữ liệu. <button onClick={() => retry(v => v+1)}>Thử lại</button></p>
    : <p role="status">Đang tải hồ sơ…</p>;
  return {value, state};
}

function CaseDetail({id, tab, cases}: {id: string; tab: string; cases: CaseSummary[]}) {
  const {value: study, state} = useResource<Study>(`${endpoint}/${id}`);
  const [params, setParams] = useSearchParams();
  if (!study) return state;
  const index = stepIndex(params.get("step"), study.timeline.length);
  const seek = (i: number) => setParams({case: id, tab, step: String(i + 1)}, {replace: true});
  return <>
    {tab !== "map" && <header className="cs-hero">
      <CaseSeascape id={id} />
      <div>
        <div className="cs-meta">
          <span className={study.simulated ? "simulation" : ""}>{study.simulated ? "Mô phỏng" : "Sự kiện có thật"}</span>
          <Icon name="calendar" />{study.period}
        </div>
        <h1>{study.title}</h1>
        <p>{study.summary}</p>
        <div className="cs-counts">
          <span><Icon name="database" />{Object.keys(study.sources).length} nguồn</span>
          <span><Icon name="graph" />{Object.keys(study.entities).length} thực thể</span>
          <span><Icon name="file" />{Object.keys(study.records).length} bản ghi</span>
        </div>
      </div>
    </header>}
    <nav className="cs-tabs" aria-label="Nội dung hồ sơ">
      {tabs.map(([key,title,icon]) => <Link key={key} to={`?case=${id}&tab=${key}&step=${index + 1}`}
        aria-current={key === tab ? "page" : undefined}><Icon name={icon} />{title}</Link>)}
    </nav>
    {tab === "timeline" && <Timeline study={study} selected={index} setSelected={seek} />}
    {tab === "map" && <Suspense fallback={<p role="status">Đang tải bản đồ…</p>}>
      <CaseReplay study={study} cases={cases} index={index} seek={seek}
        evidence={ids => <EvidenceList study={study} ids={ids} timing={study.timeline[index].frame.timing} />} />
    </Suspense>}
    {tab === "reviews" && <Comparisons study={study} />}
    {tab === "entities" && <Entities study={study} />}
    {tab === "sources" && <Sources study={study} />}
  </>;
}

export default function CaseStudiesPage() {
  const {value: studies, state} = useResource<CaseSummary[]>(endpoint);
  const [params] = useSearchParams();
  const selected = params.has("case") ? studies?.find(item => item.id === params.get("case")) : studies?.[0];
  const tab = tabs.find(([key]) => key === params.get("tab"))?.[0] ?? "timeline";
  return <div className="cs" lang="vi">
    <div className="cs-bar">
      <strong><Icon name="book" />Hồ sơ tình huống</strong>
      {selected && <a href={`${endpoint}/${selected.id}/rdf`} download><Icon name="download" />Tải RDF</a>}
    </div>
    {studies && selected ? <>
      <nav className="cs-picker" aria-label="Chọn tình huống">
        {studies.map((item,i) => <Link key={item.id} to={`?case=${item.id}&tab=${tab}`}
          aria-current={item.id === selected.id ? "page" : undefined}>
          <b>0{i+1}</b><span>{item.name}<small>{item.category}</small></span>
          {item.id === selected.id && <Icon name="check" />}
        </Link>)}
      </nav>
      <CaseDetail key={selected.id} id={selected.id} tab={tab} cases={studies} />
    </> : studies ? <p role="alert">Không tìm thấy hồ sơ. <Link to="/case-studies">Xem danh sách</Link></p> : state}
  </div>;
}
