export function ontologyTermName(iri) {
  const value = String(iri ?? "");
  const separator = Math.max(value.lastIndexOf("#"), value.lastIndexOf("/"), value.lastIndexOf(":"));
  return separator < 0 ? value : value.slice(separator + 1) || value;
}

export function buildOntologyFlow(model) {
  const classes = model?.classes && typeof model.classes === "object" ? model.classes : {};
  const iris = Object.keys(classes).sort((left, right) => {
    const leftName = ontologyTermName(left);
    const rightName = ontologyTermName(right);
    return leftName.localeCompare(rightName) || left.localeCompare(right);
  });
  const classSet = new Set(iris);
  const parents = new Map();
  const children = new Map(iris.map((iri) => [iri, []]));
  const edges = [];

  for (const iri of iris) {
    const knownParents = [...new Set(classes[iri]?.parents || [])]
      .filter((parent) => classSet.has(parent))
      .sort();
    parents.set(iri, knownParents);
    for (const parent of knownParents) {
      children.get(parent).push(iri);
      edges.push({
        id: `hierarchy:${parent}->${iri}`,
        source: parent,
        target: iri,
        type: "smoothstep",
      });
    }
  }

  const roots = iris.filter((iri) => parents.get(iri).length === 0);
  const depth = new Map(iris.map((iri) => [iri, 0]));
  const pendingParents = new Map(iris.map((iri) => [iri, parents.get(iri).length]));
  const queue = [...roots];
  const ordered = [];

  while (queue.length) {
    const parent = queue.shift();
    ordered.push(parent);
    for (const child of children.get(parent)) {
      depth.set(child, Math.max(depth.get(child), depth.get(parent) + 1));
      const remaining = pendingParents.get(child) - 1;
      pendingParents.set(child, remaining);
      if (remaining === 0) queue.push(child);
    }
  }

  // Keep malformed or cyclic components visible instead of dropping ontology terms.
  for (const iri of iris) {
    if (!ordered.includes(iri)) ordered.push(iri);
  }

  const levels = new Map();
  for (const iri of ordered) {
    const level = depth.get(iri);
    if (!levels.has(level)) levels.set(level, []);
    levels.get(level).push(iri);
  }

  const nodes = [...levels.entries()].flatMap(([level, levelIris]) =>
    levelIris.map((iri, index) => {
      const term = classes[iri];
      const name = ontologyTermName(iri);
      return {
        id: iri,
        type: "ontologyClass",
        position: { x: level * 360, y: index * 142 },
        data: {
          iri,
          name,
          label: term?.label || name,
          propertyCount: Array.isArray(term?.properties) ? term.properties.length : 0,
          parentCount: (term?.parents || []).length,
          externalParentCount: (term?.parents || []).filter((parent) => !classSet.has(parent)).length,
        },
      };
    }),
  );

  return { nodes, edges, rootCount: roots.length };
}

export function searchOntologyTerms(model, query, kind = "all", limit = 12) {
  const needle = String(query ?? "").trim().toLocaleLowerCase();
  if (!needle) return { items: [], total: 0 };

  const classes = model?.classes && typeof model.classes === "object" ? model.classes : {};
  const terms = [];

  if (kind === "all" || kind === "class") {
    for (const [iri, detail] of Object.entries(classes)) {
      const name = ontologyTermName(iri);
      const label = detail?.label || name;
      const haystack = [name, label, detail?.comment, iri].join(" ").toLocaleLowerCase();
      if (haystack.includes(needle)) terms.push({ iri, name, label, kind: "class" });
    }
  }

  if (kind === "all" || kind === "property") {
    for (const property of model?.properties || []) {
      const iri = property?.iri;
      if (typeof iri !== "string") continue;
      const name = ontologyTermName(iri);
      const label = property.label || name;
      const haystack = [
        name,
        label,
        property.kind,
        ontologyTermName(property.domain),
        ontologyTermName(property.range),
        iri,
      ].join(" ").toLocaleLowerCase();
      if (haystack.includes(needle)) terms.push({ iri, name, label, kind: "property" });
    }
  }

  terms.sort((left, right) => left.name.localeCompare(right.name) || left.kind.localeCompare(right.kind));
  return { items: terms.slice(0, limit), total: terms.length };
}
