import assert from "node:assert/strict";
import test from "node:test";

import { renderMapping } from "../../static/views/mapping.js";
import { renderQueryBuilder } from "../../static/views/query_builder.js";
import { renderCatalog } from "../../static/views/catalog.js";
import { fitMapToBounds, getMapFitBoundsOptions, LOCAL_OSM_MIN_ZOOM } from "../../static/views/map_data.js";
import { buildOntologyFlow, ontologyTermName, searchOntologyTerms } from "../src/ontologyExplorerGraph.js";

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function createDocumentStub() {
  return {
    createElement() {
      let text = "";
      return {
        set textContent(value) {
          text = String(value ?? "");
        },
        get innerHTML() {
          return escapeHtml(text);
        },
      };
    },
  };
}

function createView(selectors) {
  const elements = new Map(
    selectors.map((selector) => [selector, {
      addEventListener(event, handler) {
        this.handlers ??= new Map();
        this.handlers.set(event, handler);
      },
      disabled: false,
      textContent: "",
      value: "",
    }]),
  );
  return {
    _cleanup: undefined,
    html: "",
    set innerHTML(value) {
      this.html = value;
    },
    querySelector(selector) {
      return elements.get(selector);
    },
    elements,
  };
}

test("Ontology Explorer creates one graph node per class and preserves multiple inheritance", () => {
  const model = {
    classes: {
      "urn:test:Entity": { label: "Entity", parents: [], properties: [] },
      "urn:test:Vessel": { label: "Vessel", parents: ["urn:test:Entity"], properties: [{ name: "operatedBy" }] },
      "urn:test:Organization": { label: "Organization", parents: ["urn:test:Entity"], properties: [] },
      "urn:test:CoastalVessel": {
        label: "Coastal vessel",
        parents: ["urn:test:Organization", "urn:test:Vessel", "urn:external:Feature"],
        properties: [],
      },
    },
    properties: [],
  };

  const graph = buildOntologyFlow(model);
  const coastalVessel = graph.nodes.find((node) => node.id === "urn:test:CoastalVessel");

  assert.equal(graph.rootCount, 1);
  assert.equal(graph.nodes.length, 4);
  assert.equal(new Set(graph.nodes.map((node) => node.id)).size, 4);
  assert.equal(graph.edges.length, 4);
  assert.equal(coastalVessel.position.x, 720);
  assert.equal(coastalVessel.data.externalParentCount, 1);
  assert.equal(ontologyTermName("https://example.test/ontology#Vessel"), "Vessel");
});

test("Ontology Explorer searches class labels and property domain/range terms", () => {
  const model = {
    classes: {
      "urn:test:Organization": { label: "Operating organization", comment: "A legal person.", parents: [] },
    },
    properties: [
      {
        iri: "urn:test:operates",
        label: "operates asset",
        kind: "object",
        domain: "urn:test:Organization",
        range: "urn:test:Vessel",
      },
    ],
  };

  const results = searchOntologyTerms(model, "organization");
  assert.equal(results.total, 2);
  assert.deepEqual(
    results.items.map((term) => term.kind).sort(),
    ["class", "property"],
  );
  assert.deepEqual(searchOntologyTerms(model, "organization", "property").items.map((term) => term.name), ["operates"]);
  assert.deepEqual(searchOntologyTerms(model, "missing"), { items: [], total: 0 });
});

test("Mapping Studio does not invent a template when the API has none", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ templates: [] }) });
  try {
    const view = createView([]);
    await renderMapping(view);
    assert.match(view.html, /No source mapping templates are available from the API/);
    assert.doesNotMatch(view.html, /core:Entity|CSB-8001|574001234/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("Mapping Studio starts with an empty records editor for an API template", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = createDocumentStub();
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({
      templates: [{
        name: "Source contract",
        target_class: "maritime:Vessel",
        suggested_mappings: [{ source: "name", property: "core:name", transform: "trim" }],
      }],
    }),
  });
  try {
    const view = createView([
      "#map-target-class",
      "#map-rules-box",
      "#map-tpl-select",
      "#map-sample-json",
      "#map-dryrun-btn",
      "#map-dryrun-out",
    ]);
    await renderMapping(view);
    assert.match(view.html, /<textarea[^>]*placeholder="Paste source JSON"[^>]*><\/textarea>/);
    assert.doesNotMatch(view.html, /CSB-8001|574001234|11\.99|109\.21/);
    assert.match(view.html, /maritime:Vessel/);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.document = originalDocument;
  }
});

test("Query Builder waits for an explicit run and disables export until results arrive", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  let fetchCalls = 0;
  let resolveFetch;
  globalThis.fetch = () => {
    fetchCalls += 1;
    return new Promise((resolve) => { resolveFetch = resolve; });
  };
  try {
    const view = createView([
      "#qb-run-btn",
      "#qb-export-btn",
      "#qb-status",
      "#qb-total",
      "#qb-sparql",
      "#qb-results",
      "#qb-type",
      "#qb-name",
      "#qb-source",
    ]);
    await renderQueryBuilder(view);
    const runButton = view.elements.get("#qb-run-btn");
    const exportButton = view.elements.get("#qb-export-btn");
    assert.equal(fetchCalls, 0);
    assert.equal(exportButton.disabled, true);
    assert.match(view.html, /No query has been run/);

    const execution = runButton.handlers.get("click")();
    assert.equal(runButton.disabled, true);
    assert.equal(exportButton.disabled, true);
    assert.match(view.elements.get("#qb-status").textContent, /Loading matching entities/);
    resolveFetch({
      ok: true,
      json: async () => ({ total: 0, items: [], sparql_preview: "SELECT * {}" }),
    });
    await execution;

    assert.equal(fetchCalls, 1);
    assert.equal(runButton.disabled, false);
    assert.equal(exportButton.disabled, false);
    assert.equal(view.elements.get("#qb-total").textContent, 0);
    assert.equal(view.elements.get("#qb-sparql").textContent, "SELECT * {}");
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.document = originalDocument;
  }
});

test("Map fit stays inside its canvas and clamps to the local OSM zoom floor", () => {
  assert.deepEqual(getMapFitBoundsOptions(), { padding: 48, maxZoom: 8, duration: 0 });
  assert.equal(LOCAL_OSM_MIN_ZOOM, 6);

  const camera = {
    zoom: 4.5,
    fitBounds(bounds, options) {
      this.bounds = bounds;
      this.options = options;
    },
    getZoom() {
      return this.zoom;
    },
    jumpTo({ zoom }) {
      this.zoom = zoom;
    },
  };
  const bounds = [[100, 5], [120, 23]];
  fitMapToBounds(camera, bounds);

  assert.equal(camera.zoom, LOCAL_OSM_MIN_ZOOM);
  assert.deepEqual(camera.bounds, bounds);
  assert.deepEqual(camera.options, getMapFitBoundsOptions());
});

test("Catalog coverage does not claim canonical absence when scope is unavailable", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  const originalSessionStorage = globalThis.sessionStorage;
  globalThis.document = createDocumentStub();
  globalThis.sessionStorage = { getItem: () => "" };
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({
      api_version: "v1",
      eligible_classes: 49,
      eligible_properties: 126,
      declared_mapped_classes: [],
      declared_mapped_properties: [],
      observed_classes: [],
      observed_properties: [],
      unknown_semantic_types: [],
      unknown_semantic_properties: [],
      unknown_semantic_terms_truncated: false,
      observed_class_counts: null,
      observed_property_counts: null,
      canonical_counts_status: "not_authorized_or_unavailable",
      rdf_scan: { status: "complete", files_scanned: 4, bytes_scanned: 19600 },
      rdf_dataset_count: 4,
      field_mappings: [],
      field_mapping_count: 0,
      field_mappings_truncated: false,
      unmapped_fields: [],
      unmapped_field_count: 0,
      unmapped_fields_truncated: false,
      coverage_asset_count: 4,
      required_property_coverage: { status: "unknown" },
      unused_class_count: 49,
      unused_property_count: 126,
    }),
  });

  try {
    const view = createView([
      "#cat-body",
      "#cat-save-token",
      "#cat-tab-inventory",
      "#cat-tab-sources",
      "#cat-tab-storage",
      "#cat-tab-coverage",
      "#cat-refresh-btn",
      "#cat-provenance-token",
    ]);
    view.elements.get("#cat-body").innerHTML = "";
    await renderCatalog(view, new URLSearchParams("tab=coverage"));
    const html = view.elements.get("#cat-body").innerHTML;
    assert.match(html, /Canonical counts are unavailable/);
    assert.match(html, /scanned RDF assets only/);
    assert.match(html, /Classes Without Declared Mapping/);
    assert.doesNotMatch(html, /No unknown observed classes|Unused Classes/);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.document = originalDocument;
    globalThis.sessionStorage = originalSessionStorage;
  }
});
