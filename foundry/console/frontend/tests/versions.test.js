import assert from "node:assert/strict";
import test from "node:test";
import { getModuleReleases } from "../../static/views/release_data.js";

test("selects release history from the API module map", () => {
  const coreRelease = {
    module_iri: "https://example.org/ontology/core",
    version: "2.1.0",
  };
  const aviationRelease = {
    module_iri: "https://example.org/ontology/aviation",
    version: "0.3.0",
  };

  const releases = getModuleReleases(
    {
      [coreRelease.module_iri]: [coreRelease],
      [aviationRelease.module_iri]: [aviationRelease],
    },
    "core",
  );

  assert.deepEqual(releases, [coreRelease]);
});

test("returns no releases for a module absent from the registry", () => {
  assert.deepEqual(getModuleReleases({}, "unknown"), []);
});
