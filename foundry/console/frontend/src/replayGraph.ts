import type { Study } from "./caseTypes";
import { entityTypes, relations } from "./caseFields.ts";

const evidenceLabels: Record<string,string> = {
  describes: "mô tả", listed: "ghi trong danh bạ", attributedTo: "dẫn thông tin từ",
  enteredCode: "ghi mã trong nhật ký", recipientCode: "ghi mã trên phiếu",
};

type Node = { id: string; name: string; type: string; group: "source" | "entity" | "related" };
type Link = { from: string; to: string; label: string; records: string[] };
export type Scene = ReturnType<typeof buildScene>;

/** The retrospective view includes later publications, but never unapproved TS-17 claims. */
export function buildScene(study: Study, index: number, knownOnly: boolean) {
  const {frame, records} = study.timeline[index];
  const visible = records.filter(id => !knownOnly || frame.timing[id] === "available");
  const nodes = new Map<string, Node>();
  const links: Link[] = [];
  function addEntity(id: string, group: "entity" | "related") {
    const entity = study.entities[id];
    if (!nodes.has(id)) nodes.set(id, {id, name: entity.name, type: entityTypes[entity.type], group});
  }

  for (const {record, entity, relation} of frame.links) {
    if (!visible.includes(record)) continue;
    const source = study.records[record].source;
    const id = "source:" + source;
    nodes.set(id, {id, name: study.sources[source].name, type: "Nguồn", group: "source"});
    addEntity(entity, "entity");
    const label = evidenceLabels[relation];
    const same = links.find(e => e.from === id && e.to === entity && e.label === label);
    if (same) same.records.push(record);
    else links.push({from: id, to: entity, label, records: [record]});
  }

  const direct = new Set(nodes.keys());
  for (const {from,to,relation} of frame.relations) {
    if (!direct.has(from) && !direct.has(to)) continue;
    // A filtered record cannot reintroduce its subject through an adjacent edge.
    if (knownOnly && frame.links.some(l => (l.entity === from || l.entity === to) && !direct.has(l.entity))) continue;
    addEntity(from, "related");
    addEntity(to, "related");
    links.push({from, to, label: relations[relation], records: []});
  }
  const columns = (["source","entity","related"] as const)
    .map(group => [...nodes.values()].filter(n => n.group === group))
    .filter(col => col.length);
  return {nodes, links, columns, visible};
}

export function stepIndex(raw: string | null, length: number) {
  const index = Number(raw) - 1;
  return Number.isInteger(index) && index >= 0 && index < length ? index : 0;
}
