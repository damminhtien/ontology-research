import { useEffect, useMemo, useRef, useState } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Panel,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
  type NodeTypes,
} from "@xyflow/react";
import "@xyflow/react/style.css";
import { get } from "../../static/api.js";
import { buildOntologyFlow, ontologyTermName, searchOntologyTerms } from "./ontologyExplorerGraph.js";
import "./ontology-explorer.css";

type TermKind = "class" | "property";
type TermSelection = { iri: string; name: string; kind: TermKind };
type OntologyClass = {
  label?: string | null;
  comment?: string | null;
  parents?: string[];
};
type OntologyProperty = {
  iri: string;
  label?: string | null;
  kind?: string;
  domain?: string;
  range?: string;
};
type OntologyModel = {
  modules: string[];
  classes: Record<string, OntologyClass>;
  properties: OntologyProperty[];
};
type OntologyTermDetail = {
  iri: string;
  name: string;
  kind: TermKind;
  label?: string | null;
  comment?: string | null;
  parents?: string[];
  kind_of_property?: string;
  domain?: string;
  range?: string;
  blast_radius?: Record<string, string[]>;
};
type OntologyNodeData = {
  iri: string;
  name: string;
  label: string;
  propertyCount: number;
  parentCount: number;
  externalParentCount: number;
};
type OntologyNode = Node<OntologyNodeData, "ontologyClass">;

const nodeTypes: NodeTypes = { ontologyClass: OntologyClassNode };

function OntologyClassNode({ data, selected }: NodeProps<OntologyNode>) {
  return (
    <div className={`oe-class-node${selected ? " is-selected" : ""}`} title={data.iri}>
      <Handle type="target" position={Position.Left} isConnectable={false} />
      <div className="oe-node-kicker"><span className="oe-node-symbol">C</span> CLASS</div>
      <strong>{data.label}</strong>
      <span className="oe-node-name">{data.name}</span>
      <span className="oe-node-meta">
        {data.propertyCount} {data.propertyCount === 1 ? "property" : "properties"}
        {data.externalParentCount
          ? ` · ${data.externalParentCount} external ${data.externalParentCount === 1 ? "parent" : "parents"}`
          : ""}
      </span>
      <Handle type="source" position={Position.Right} isConnectable={false} />
    </div>
  );
}

function ExplorerCanvas({
  nodes,
  edges,
  classCount,
  focusIri,
  focusRequest,
  onSelect,
}: {
  nodes: OntologyNode[];
  edges: Edge[];
  classCount: number;
  focusIri: string;
  focusRequest: number;
  onSelect: (iri: string) => void;
}) {
  const { getNode, setCenter } = useReactFlow<OntologyNode, Edge>();
  const flowContainerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!nodes.length || !focusIri) return;
    const centerFocusedNode = () => {
      const node = getNode(focusIri);
      if (!node) return;
      const width = node.measured?.width ?? node.width ?? 258;
      const height = node.measured?.height ?? node.height ?? 108;
      void setCenter(node.position.x + width / 2, node.position.y + height / 2, {
        zoom: 0.85,
        duration: 240,
      });
    };
    let frame = window.requestAnimationFrame(centerFocusedNode);
    const observer = new ResizeObserver(() => {
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(centerFocusedNode);
    });
    if (flowContainerRef.current) observer.observe(flowContainerRef.current);
    return () => {
      window.cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [focusIri, focusRequest, getNode, nodes.length, setCenter]);

  return (
    <div ref={flowContainerRef} className="oe-flow-shell">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        onNodeClick={(_event, node) => onSelect(node.id)}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        zoomOnDoubleClick={false}
        minZoom={0.12}
        maxZoom={1.8}
        defaultEdgeOptions={{
          type: "smoothstep",
          markerEnd: { type: MarkerType.ArrowClosed, color: "#52657a" },
          style: { stroke: "#52657a", strokeWidth: 1.5 },
        }}
        proOptions={{ hideAttribution: false }}
        attributionPosition="bottom-left"
        aria-label="Ontology class hierarchy"
      >
        <Background variant={BackgroundVariant.Dots} gap={22} size={1} color="#263646" />
        <Controls showInteractive={false} position="bottom-left" />
        <MiniMap
          pannable
          zoomable
          position="bottom-right"
          nodeColor="#36a9c4"
          maskColor="rgba(7, 13, 20, 0.72)"
        />
        <Panel position="top-left" className="oe-canvas-caption">
          <span className="oe-canvas-indicator" />
          <span>{classCount} classes · inheritance links</span>
        </Panel>
      </ReactFlow>
    </div>
  );
}

export default function OntologyExplorerPage() {
  const [model, setModel] = useState<OntologyModel | null>(null);
  const [loadError, setLoadError] = useState("");
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState("");
  const [termKind, setTermKind] = useState<"all" | TermKind>("all");
  const [selectedTerm, setSelectedTerm] = useState<TermSelection | null>(null);
  const [focusIri, setFocusIri] = useState("");
  const [focusRequest, setFocusRequest] = useState(0);
  const [detail, setDetail] = useState<Record<string, any> | null>(null);
  const [detailError, setDetailError] = useState("");
  const [detailLoading, setDetailLoading] = useState(false);
  const [copyStatus, setCopyStatus] = useState("");
  const [retryToken, setRetryToken] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadError("");
    void get("/api/ontology/model")
      .then((data: OntologyModel) => {
        if (!active) return;
        setModel(data);
        const iris = Object.keys(data.classes || {});
        const initial = iris.find((iri) => ontologyTermName(iri) === "Entity")
          || iris.find((iri) => !(data.classes[iri]?.parents || []).some((parent) => parent in data.classes))
          || iris.sort()[0];
        if (initial) {
          setSelectedTerm({ iri: initial, name: ontologyTermName(initial), kind: "class" });
          setFocusIri(initial);
          setFocusRequest((value) => value + 1);
        }
      })
      .catch((error: unknown) => {
        if (!active) return;
        setLoadError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => { active = false; };
  }, [retryToken]);

  useEffect(() => {
    if (!selectedTerm) return undefined;
    let active = true;
    setDetail(null);
    setDetailError("");
    setDetailLoading(true);
    setCopyStatus("");
    const path = `/api/ontology/terms/${encodeURIComponent(selectedTerm.name)}?iri=${encodeURIComponent(selectedTerm.iri)}`;
    void get(path)
      .then((data: OntologyTermDetail) => {
        if (active) setDetail(data);
      })
      .catch((error: unknown) => {
        if (active) setDetailError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (active) setDetailLoading(false);
      });

    return () => { active = false; };
  }, [selectedTerm]);

  const graph = useMemo(() => buildOntologyFlow(model), [model]);
  const nodes = useMemo(
    () => graph.nodes.map((node) => ({ ...node, selected: node.id === selectedTerm?.iri })) as OntologyNode[],
    [graph.nodes, selectedTerm?.iri],
  );
  const edges = useMemo(
    () => graph.edges.map((edge) => ({
      ...edge,
      markerEnd: { type: MarkerType.ArrowClosed, color: "#52657a" },
      style: { stroke: "#52657a", strokeWidth: 1.5 },
    })),
    [graph.edges],
  );
  const search = useMemo(
    () => searchOntologyTerms(model, query, termKind),
    [model, query, termKind],
  );

  function selectTerm(term: { iri: string; name: string; kind: string }) {
    if (term.kind !== "class" && term.kind !== "property") return;
    setSelectedTerm({ iri: term.iri, name: term.name, kind: term.kind });
    if (term.kind === "class") {
      setFocusIri(term.iri);
      setFocusRequest((value) => value + 1);
    }
    setQuery("");
  }

  function selectNode(iri: string) {
    setSelectedTerm({ iri, name: ontologyTermName(iri), kind: "class" });
  }

  function selectClassByIri(iri: string) {
    if (model?.classes[iri]) {
      setSelectedTerm({ iri, name: ontologyTermName(iri), kind: "class" });
      setFocusIri(iri);
      setFocusRequest((value) => value + 1);
    }
  }

  function selectPropertyByIri(iri: string) {
    const property = model?.properties.find((candidate) => candidate.iri === iri);
    if (property) setSelectedTerm({ iri: property.iri, name: ontologyTermName(property.iri), kind: "property" });
  }

  async function copyIri() {
    if (!selectedTerm) return;
    try {
      await navigator.clipboard.writeText(selectedTerm.iri);
      setCopyStatus("IRI copied");
    } catch {
      setCopyStatus("Clipboard access unavailable");
    }
  }

  const classProperties = selectedTerm?.kind === "class"
    ? model?.properties.filter((property) => property.domain === selectedTerm.iri) ?? []
    : [];
  const blastRadius = detail?.blast_radius ?? {};
  const selectedProperty = selectedTerm?.kind === "property"
    ? model?.properties.find((property) => property.iri === selectedTerm.iri)
    : undefined;
  const classParents = selectedTerm?.kind === "class"
    ? model?.classes[selectedTerm.iri]?.parents ?? []
    : [];

  return (
    <div className="oe-page">
      <header className="oe-header">
        <div className="oe-heading-copy">
          <p className="oe-eyebrow">ONTOLOGY INTELLIGENCE</p>
          <h1>Ontology Explorer</h1>
          <p>Explore declared classes, inheritance, and property definitions from loaded ontology modules.</p>
        </div>
        {model ? (
          <div className="oe-stats" aria-label="Ontology model totals">
            <div><strong>{Object.keys(model.classes || {}).length}</strong><span>classes</span></div>
            <div><strong>{(model.properties || []).length}</strong><span>properties</span></div>
            <div><strong>{(model.modules || []).length}</strong><span>modules</span></div>
          </div>
        ) : null}
      </header>

      {loading ? (
        <section className="oe-state" role="status"><span className="oe-spinner" /> Loading ontology model…</section>
      ) : loadError ? (
        <section className="oe-state oe-state-error" role="alert">
          <strong>Ontology model unavailable</strong>
          <span>{loadError}</span>
          <button type="button" onClick={() => setRetryToken((value) => value + 1)}>Retry</button>
        </section>
      ) : !graph.nodes.length ? (
        <section className="oe-state" role="status">The ontology API returned no classes to display.</section>
      ) : (
        <>
          <section className="oe-toolbar" aria-label="Ontology search and filters">
            <div className="oe-search-wrap">
              <label className="oe-search-box">
                <span className="oe-search-icon" aria-hidden="true">⌕</span>
                <input
                  type="search"
                  value={query}
                  placeholder="Search classes, properties, labels, or IRIs"
                  aria-label="Search ontology terms"
                  aria-controls="oe-search-results"
                  onChange={(event) => setQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Escape") setQuery("");
                    if (event.key === "Enter" && search.items[0]) selectTerm(search.items[0]);
                  }}
                />
                {query ? <button type="button" aria-label="Clear search" onClick={() => setQuery("")}>×</button> : null}
              </label>
              {query.trim() ? (
                <div className="oe-search-results" id="oe-search-results" role="listbox" aria-label="Matching ontology terms">
                  {search.items.length ? search.items.map((term) => (
                    <button
                      type="button"
                      role="option"
                      aria-selected={term.iri === selectedTerm?.iri}
                      key={`${term.kind}:${term.iri}`}
                      onClick={() => selectTerm(term)}
                    >
                      <span className={`oe-term-mark oe-term-mark-${term.kind}`}>{term.kind === "class" ? "C" : "P"}</span>
                      <span className="oe-result-text"><strong>{term.label}</strong><small>{term.name}</small></span>
                      <span className="oe-result-kind">{term.kind}</span>
                    </button>
                  )) : <p className="oe-no-results">No terms match “{query.trim()}”.</p>}
                  {search.total > search.items.length ? <p className="oe-result-count">Showing {search.items.length} of {search.total} matches</p> : null}
                </div>
              ) : null}
            </div>
            <div className="oe-kind-filter" role="group" aria-label="Search term type">
              {(["all", "class", "property"] as const).map((kind) => (
                <button
                  type="button"
                  key={kind}
                  className={termKind === kind ? "is-active" : ""}
                  aria-pressed={termKind === kind}
                  onClick={() => setTermKind(kind)}
                >
                  {kind === "all" ? "All terms" : kind === "class" ? "Classes" : "Properties"}
                </button>
              ))}
            </div>
            <span className="oe-live-label"><span /> API-backed ontology model</span>
          </section>

          <div className="oe-workspace">
            <section className="oe-graph-panel" aria-label="Ontology class graph">
              <ReactFlowProvider>
                <ExplorerCanvas
                  nodes={nodes}
                  edges={edges}
                  classCount={nodes.length}
                  focusIri={focusIri}
                  focusRequest={focusRequest}
                  onSelect={selectNode}
                />
              </ReactFlowProvider>
            </section>

            <aside className="oe-inspector" aria-label="Selected ontology term">
              {!selectedTerm ? (
                <div className="oe-inspector-empty"><span className="oe-inspector-empty-icon">⌘</span><strong>Select a class or property</strong><p>Click a class in the graph or search for an ontology term.</p></div>
              ) : (
                <>
                  <div className="oe-inspector-heading">
                    <div className="oe-inspector-kind"><span className={`oe-term-mark oe-term-mark-${selectedTerm.kind}`}>{selectedTerm.kind === "class" ? "C" : "P"}</span>{selectedTerm.kind}</div>
                    <button type="button" className="oe-copy-button" onClick={copyIri} aria-label="Copy term IRI">{copyStatus || "Copy IRI"}</button>
                  </div>
                  {detailLoading ? <p className="oe-detail-state" role="status">Loading term details…</p> : null}
                  {detailError ? <p className="oe-detail-error" role="alert">{detailError}</p> : null}
                  {detail ? (
                    <div className="oe-detail-content">
                      <h2>{detail.label || detail.name || selectedTerm.name}</h2>
                      <code className="oe-iri">{detail.iri || selectedTerm.iri}</code>
                      {detail.comment ? <p className="oe-comment">{detail.comment}</p> : null}

                      {detail.kind === "class" ? (
                        <>
                          <section className="oe-detail-section">
                            <h3>Inheritance</h3>
                            {classParents.length ? (
                              <div className="oe-chip-list">{classParents.map((parentIri) => {
                                const parentName = ontologyTermName(parentIri);
                                return model?.classes[parentIri] ? (
                                  <button type="button" key={parentIri} onClick={() => selectClassByIri(parentIri)}>{parentName}</button>
                                ) : <code key={parentIri}>{parentName}</code>;
                              })}</div>
                            ) : <p className="oe-muted">No declared parent classes.</p>}
                          </section>
                          <section className="oe-detail-section">
                            <h3>Properties <span>{classProperties.length}</span></h3>
                            {classProperties.length ? (
                              <div className="oe-property-list">
                                {classProperties.map((property) => {
                                  const name = ontologyTermName(property.iri);
                                  return (
                                    <button type="button" key={property.iri} onClick={() => selectPropertyByIri(property.iri)}>
                                      <span><strong>{property.label || name}</strong><small>{property.kind || "property"}</small></span>
                                      <span className="oe-property-range">{ontologyTermName(String(property.range || "")) || "—"}</span>
                                    </button>
                                  );
                                })}
                              </div>
                            ) : <p className="oe-muted">No properties are attached to this class in the model.</p>}
                          </section>
                        </>
                      ) : (
                        <section className="oe-detail-section">
                          <h3>Property contract</h3>
                          <dl className="oe-contract-list">
                            <div><dt>Kind</dt><dd>{detail.kind_of_property || "unknown"}</dd></div>
                            <div><dt>Domain</dt><dd><ClassReference iri={selectedProperty?.domain} label={detail.domain} onSelect={selectClassByIri} model={model} /></dd></div>
                            <div><dt>Range</dt><dd><ClassReference iri={selectedProperty?.range} label={detail.range} onSelect={selectClassByIri} model={model} /></dd></div>
                          </dl>
                        </section>
                      )}

                      <section className="oe-detail-section oe-blast-section">
                        <h3>Blast radius</h3>
                        {Object.keys(blastRadius).length ? (
                          <div className="oe-blast-grid">{Object.entries(blastRadius).map(([area, entries]) => (
                            <div key={area}><strong>{Array.isArray(entries) ? entries.length : 0}</strong><span>{area}</span></div>
                          ))}</div>
                        ) : <p className="oe-muted">No downstream references were returned.</p>}
                      </section>
                    </div>
                  ) : null}
                </>
              )}
            </aside>
          </div>
        </>
      )}
    </div>
  );
}

function ClassReference({
  iri,
  label,
  onSelect,
  model,
}: {
  iri?: string;
  label?: string;
  onSelect: (iri: string) => void;
  model: OntologyModel | null;
}) {
  const name = label || (iri ? ontologyTermName(iri) : "");
  if (!name) return <span className="oe-muted">Not declared</span>;
  const isClass = Boolean(iri && model?.classes[iri]);
  return isClass ? (
    <button type="button" className="oe-inline-reference" onClick={() => onSelect(iri!)}>{name}</button>
  ) : <code>{name}</code>;
}
