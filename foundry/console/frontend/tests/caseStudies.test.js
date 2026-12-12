import assert from "node:assert/strict";
import test from "node:test";
import { displayTime, filterSources, neighbours, reviewsAt } from "../src/caseStudies.js";

test("a later TS-17 decision is hidden until the selected cutoff", () => {
  const morning = { recorded: "2025-09-18T10:00:00+07:00" };
  const afternoon = { recorded: "2025-09-18T14:05:00+07:00" };
  const reviews = { afternoon, morning };
  assert.deepEqual(reviewsAt(reviews, "2025-09-18T13:40:00+07:00"), [["morning", morning]]);
  assert.deepEqual(reviewsAt(reviews, afternoon.recorded), [["morning", morning], ["afternoon", afternoon]]);
  assert.deepEqual(reviewsAt({ note: { recorded: "" } }, undefined).length, 1);
});

test("source timestamps keep their own timezone and date-only precision", () => {
  assert.equal(displayTime("2024-02-22"), "22/02/2024");
  assert.equal(displayTime("2024-02-22T21:55:30.328613+00:00"), "22/02/2024 · 21:55 UTC+00");
  assert.equal(displayTime("2025-09-18T09:12:00+07:00"), "18/09/2025 · 09:12 UTC+07");
});

test("Vietnamese search returns just the matching source records", () => {
  const sources = { paper: { name: "Báo Điện tử Chính phủ", types: ["ObservationSource"] } };
  const records = {
    first: { source: "paper", key: "vgp/firstPickup", values: { firstGroup: "43" } },
    last: { source: "paper", key: "vgp/portCheck", values: { survivors: "78" } },
  };
  const filter = q => filterSources(sources, records, q);
  assert.deepEqual(filter("BAO DIEN TU")[0].keys, ["first", "last"]);
  assert.deepEqual(filter("portcheck")[0].keys, ["last"]);
  assert.deepEqual(filter("43")[0].keys, ["first"]);
  assert.deepEqual(filter("unknown"), []);
});

test("incoming and outgoing edges stay distinct even with similar names", () => {
  const edges = [{from: "a", to: "b"}, {from: "b", to: "c"}, {from: "a", to: "c"}];
  assert.deepEqual(neighbours(edges, "b").map(n => [n.id, n.incoming]), [["a", true], ["c", false]]);
});
