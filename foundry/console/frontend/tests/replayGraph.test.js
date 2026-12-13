import assert from "node:assert/strict";
import test from "node:test";
import { buildScene, stepIndex } from "../src/replayGraph.ts";

const study = {
  records: {a: {source: "press"}, b: {source: "press"}, c: {source: "photo"}},
  sources: {press: {name: "Bản tin"}, photo: {name: "Ảnh"}},
  entities: {
    trip: {name: "Chuyến đi", type: "Activity"},
    port: {name: "Bến", type: "Location"},
    vessel: {name: "Tàu A", type: "Vessel"},
  },
  timeline: [{
    records: ["a", "b", "c"],
    frame: {
      timing: {a: "available", b: "later", c: "unknown"},
      links: [
        {record: "a", entity: "trip", relation: "describes"},
        {record: "b", entity: "trip", relation: "describes"},
        {record: "c", entity: "vessel", relation: "describes"},
      ],
      relations: [
        {from: "trip", to: "port", relation: "locatedAt"},
        {from: "vessel", to: "trip", relation: "participatesIn"},
      ],
    },
  }],
};

test("one source edge keeps both records and the graph preserves direction", () => {
  const {links, columns, visible} = buildScene(study, 0, false);
  assert.deepEqual(visible, ["a", "b", "c"]);
  assert.deepEqual(columns.map(col => col.length), [2, 2, 1]);
  assert.equal(links.length, 4);
  assert.deepEqual(links[0], {
    from: "source:press", to: "trip", label: "mô tả", records: ["a", "b"],
  });
  assert.equal(links[3].from, "vessel");
  assert.equal(links[3].to, "trip");
});

test("at-time filter excludes late records and prevents hidden subjects reappearing via edges", () => {
  const {links, nodes, visible} = buildScene(study, 0, true);
  assert.deepEqual(visible, ["a"]);
  assert.deepEqual([...nodes.keys()], ["source:press", "trip", "port"]);
  assert.equal(links.length, 2);
  assert.deepEqual(links[0].records, ["a"]);
  assert.equal(links[1].to, "port");
});

test("URL steps are one-based and invalid positions start at the first event", () => {
  assert.equal(stepIndex("7", 7), 6);
  for (const value of [null, "", "0", "-1", "1.5", "other", "8"]) {
    assert.equal(stepIndex(value, 7), 0);
  }
});
