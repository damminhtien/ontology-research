import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { HashRouter, Link, Navigate, NavLink, Route, Routes, useLocation } from "react-router-dom";
import type { ComponentType, ReactElement } from "react";

type LegacyViewElement = HTMLDivElement & { _cleanup?: () => void };

type RendererModule = Record<string, (view: LegacyViewElement, params?: URLSearchParams) => Promise<void> | void>;

declare global {
  interface Window {
    d3?: typeof import("d3");
    THREE?: typeof import("three");
    ForceGraph3D?: typeof import("3d-force-graph").default;
  }
}

type ConsoleRoute = {
  path: string;
  section: string;
  label: string;
  title: string;
  load?: () => Promise<RendererModule>;
  renderer?: string;
  component?: ComponentType;
};

const OntologyExplorerPage = lazy(() => import("./OntologyExplorerPage"));
const CaseStudiesPage = lazy(() => import("./CaseStudiesPage"));

const consoleRoutes: ConsoleRoute[] = [
  { path: "dashboard", section: "Overview", label: "Dashboard", title: "Dashboard", load: () => import("../../static/views/dashboard.js"), renderer: "renderDashboard" },
  { path: "case-studies", section: "Overview", label: "Hồ sơ tình huống", title: "Hồ sơ tình huống", component: CaseStudiesPage },
  { path: "catalog", section: "Data Management", label: "📦 Data Catalog", title: "Data Catalog & Lake Explorer", load: () => import("../../static/views/catalog.js"), renderer: "renderCatalog" },
  { path: "quality", section: "Data Management", label: "🩺 Data Quality", title: "Data Quality Center", load: () => import("../../static/views/quality.js"), renderer: "renderQuality" },
  { path: "lineage", section: "Data Management", label: "🧬 Data Lineage", title: "Data Lineage Explorer", load: () => import("../../static/views/lineage.js"), renderer: "renderLineage" },
  { path: "crawler", section: "Data Management", label: "Crawl Control", title: "Crawl Control", load: () => import("../../static/views/crawler.js"), renderer: "renderCrawler" },
  { path: "ontology-studio", section: "Ontology", label: "📐 Ontology Studio", title: "Ontology Studio", load: () => import("../../static/views/ontology_studio.js"), renderer: "renderOntologyStudio" },
  { path: "mapping", section: "Ontology", label: "🔗 Mapping Studio", title: "Ontology Mapping Studio", load: () => import("../../static/views/mapping.js"), renderer: "renderMapping" },
  { path: "explorer", section: "Ontology", label: "Ontology Explorer", title: "Ontology Explorer", component: OntologyExplorerPage },
  { path: "versions", section: "Ontology", label: "Versions", title: "Versions & Releases", load: () => import("../../static/views/versions.js"), renderer: "renderVersions" },
  { path: "impact", section: "Ontology", label: "Impact", title: "Impact Analysis", load: () => import("../../static/views/impact.js"), renderer: "renderImpact" },
  { path: "graph-explorer", section: "Knowledge", label: "🕸️ Graph Explorer", title: "Knowledge Graph Explorer", load: () => import("../../static/views/graph_explorer.js"), renderer: "renderGraphExplorer" },
  { path: "resolution", section: "Knowledge", label: "⚖️ Entity Resolution", title: "Entity Resolution Workbench", load: () => import("../../static/views/resolution.js"), renderer: "renderResolution" },
  { path: "curation", section: "Knowledge", label: "✍️ Knowledge Curation", title: "Knowledge Curation Studio", load: () => import("../../static/views/curation.js"), renderer: "renderCuration" },
  { path: "temporal", section: "Knowledge", label: "⏳ Temporal Explorer", title: "Temporal Knowledge Explorer", load: () => import("../../static/views/temporal.js"), renderer: "renderTemporal" },
  { path: "query-builder", section: "Knowledge", label: "🔍 Query Builder", title: "Semantic Query Builder", load: () => import("../../static/views/query_builder.js"), renderer: "renderQueryBuilder" },
  { path: "intelligence", section: "Knowledge", label: "Entity 360°", title: "Entity 360°", load: () => import("../../static/views/intelligence.js"), renderer: "renderIntelligence" },
  { path: "semantic", section: "Knowledge", label: "Semantic Query", title: "Semantic Query", load: () => import("../../static/views/semantic.js"), renderer: "renderSemanticQuery" },
  { path: "map", section: "Knowledge", label: "🗺️ Map", title: "Geospatial Map", load: () => import("../../static/views/map.js"), renderer: "renderMap" },
  { path: "universe", section: "Knowledge", label: "🪐 3D Universe", title: "3D Universe & Knowledge Graph", load: () => import("../../static/views/universe.js"), renderer: "renderUniverse" },
  { path: "monitor", section: "Operations", label: "Data Monitor", title: "Data Monitor", load: () => import("../../static/views/monitor.js"), renderer: "renderMonitor" },
  { path: "projection", section: "Operations", label: "Projection", title: "Projection", load: () => import("../../static/views/projection.js"), renderer: "renderProjection" },
  { path: "admin", section: "Operations", label: "🛡️ Admin Portal", title: "Admin Portal & Control Center", load: () => import("../../static/views/admin.js"), renderer: "renderAdmin" },
];

const routeByPath = new Map(consoleRoutes.map((route) => [route.path, route]));
const navSections = ["Overview", "Data Management", "Ontology", "Knowledge", "Operations"];
const D3_ROUTES = new Set(["graph-explorer", "projection", "admin"]);

async function loadRouteWithRuntime(route: ConsoleRoute) {
  if (!route.load || !route.renderer) {
    throw new Error(`Legacy view configuration is incomplete for ${route.path}`);
  }
  const tasks: Promise<unknown>[] = [route.load()];
  if (D3_ROUTES.has(route.path)) {
    tasks.push(import("d3").then((d3) => { window.d3 = d3; }));
  }
  if (route.path === "universe") {
    tasks.push(Promise.all([import("3d-force-graph"), import("three")]).then(([graph, three]) => {
      window.ForceGraph3D = graph.default;
      window.THREE = three;
    }));
  }
  const [module] = await Promise.all(tasks);
  return module as RendererModule;
}

function getOverviewHealth() {
  return fetch("/api/overview").then(async (response) => {
    if (!response.ok) throw new Error(`API responded ${response.status}`);
    return response.json() as Promise<{
      version_check: { passed: boolean };
      dag_check: { passed: boolean };
      cq: { failed: number };
    }>;
  });
}

function LegacyRoute({ route }: { route: ConsoleRoute }) {
  const location = useLocation();
  const viewRef = useRef<HTMLDivElement>(null);
  const [failure, setFailure] = useState("");
  const [isLoading, setIsLoading] = useState(true);

  useEffect(() => {
    let isDisposed = false;
    let cleanup: (() => void) | undefined;
    const view = viewRef.current as LegacyViewElement | null;

    if (!view) return undefined;
    setFailure("");
    setIsLoading(true);
    view.replaceChildren();

    void (async () => {
      try {
        const module = await loadRouteWithRuntime(route);
        if (isDisposed) return;
        const renderer = module[route.renderer!];
        if (!renderer) throw new Error(`View renderer ${route.renderer} is unavailable`);
        await renderer(view, new URLSearchParams(location.search));
        cleanup = view._cleanup;
        if (isDisposed) cleanup?.();
        else setIsLoading(false);
      } catch (error) {
        if (isDisposed) return;
        const message = error instanceof Error ? error.message : String(error);
        setFailure(message);
        setIsLoading(false);
      }
    })();

    return () => {
      isDisposed = true;
      cleanup?.();
    };
  }, [location.search, location.pathname, route]);

  return (
    <div ref={viewRef} className="console-view" aria-busy={isLoading}>
      {failure ? <p className="error-text">Failed to load view: {failure}</p> : null}
    </div>
  );
}

function RouteContent({ route, search }: { route: ConsoleRoute; search: string }) {
  const Page = route.component;
  if (Page) {
    return (
      <Suspense fallback={<div className="console-view" role="status">Loading {route.title}…</div>}>
        <Page />
      </Suspense>
    );
  }
  return <LegacyRoute key={`${route.path}:${search}`} route={route} />;
}

function ConsoleContent() {
  const location = useLocation();
  const [healthMessage, setHealthMessage] = useState("loading…");
  const [healthClass, setHealthClass] = useState("info");
  const path = location.pathname.replace(/^\/+|\/+$/g, "");

  const groupedRoutes = useMemo(() => navSections.map((section) => ({
    section,
    routes: consoleRoutes.filter((route) => route.section === section),
  })), []);

  useEffect(() => {
    let isActive = true;
    const updateHealth = async () => {
      try {
        const data = await getOverviewHealth();
        if (!isActive) return;
        const issues = [
          data.version_check.passed ? null : "versions",
          data.dag_check.passed ? null : "dag",
          data.cq.failed > 0 ? `${data.cq.failed} cq` : null,
        ].filter((item): item is string => Boolean(item));
        setHealthClass(issues.length ? "error" : "ok");
        setHealthMessage(issues.length ? `issues: ${issues.join(", ")}` : "all checks passed");
      } catch (error) {
        if (!isActive) return;
        setHealthClass("warn");
        setHealthMessage(error instanceof Error ? error.message : String(error));
      }
    };

    void updateHealth();
    const timer = window.setInterval(updateHealth, 30_000);
    return () => {
      isActive = false;
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    const focusSearch = (event: KeyboardEvent) => {
      const target = event.target;
      if (
        event.key !== "/" ||
        (target instanceof HTMLElement &&
          (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)))
      ) return;
      const search = document.querySelector<HTMLInputElement>('input[data-role="search"]');
      if (search) {
        event.preventDefault();
        search.focus();
      }
    };
    document.addEventListener("keydown", focusSearch);
    return () => document.removeEventListener("keydown", focusSearch);
  }, []);

  const activeRoute = routeByPath.get(path);

  return (
    <div id="app">
      <aside className="sidebar">
        <Link to="/dashboard" className="brand" aria-label="Semantic Foundry home">
          <span className="brand-badge">SF</span>
          <span>Semantic<br /><strong>Foundry</strong></span>
        </Link>
        <nav id="nav" aria-label="Main navigation">
          {groupedRoutes.map(({ section, routes }) => (
            <section className="nav-section" key={section} aria-label={section}>
              <div className="nav-section-label">{section}</div>
              {routes.map((route) => (
                <NavLink
                  to={`/${route.path}`}
                  data-view={route.path}
                  key={route.path}
                  className={({ isActive }) => [
                    isActive ? "active" : "",
                    route.path === "map" || route.path === "universe" ? "nav-highlight" : "",
                    route.path === "admin" ? "nav-admin" : "",
                  ].filter(Boolean).join(" ")}
                >
                  {route.label}
                </NavLink>
              ))}
            </section>
          ))}
        </nav>
        <div className="sidebar-status">
          <div id="health-badge" className={`badge ${healthClass}`}>{healthMessage}</div>
          <div className="sidebar-note"><span className="pulse-dot" /> Semantic Foundry</div>
        </div>
      </aside>
      <main id="view" aria-label={activeRoute?.title ?? "Console view"}>
        <Routes>
          {consoleRoutes.map((route) => (
            <Route path={`/${route.path}`} key={route.path} element={<RouteContent route={route} search={location.search} />} />
          ))}
          <Route path="*" element={<Navigate to="/dashboard" replace />} />
        </Routes>
      </main>
      <div id="toast-container" className="toast-container" aria-live="polite" />
    </div>
  );
}

export function ConsoleApp(): ReactElement {
  return (
    <HashRouter>
      <ConsoleContent />
    </HashRouter>
  );
}
