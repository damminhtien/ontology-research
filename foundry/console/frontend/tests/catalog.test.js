import assert from "node:assert/strict";
import test from "node:test";
import { buildCatalogAssetQuery } from "../../static/views/catalog_query.js";

test("omits blank catalog filters without skipping later parameters", () => {
  const query = buildCatalogAssetQuery(
    {
      q: "",
      asset_type: "",
      data_layer: "",
      source_id: "ais",
      storage_backend: "",
      data_format: "parquet",
      schema_version: "",
      freshness_status: "",
      quality_status: "",
      min_records: "",
      max_records: "",
      min_size_bytes: "",
      max_size_bytes: "",
      updated_after: "",
      updated_before: "",
    },
    { limit: 50, offset: 0, sortBy: "name", sortDir: "asc" },
  );

  assert.equal(query.has("min_records"), false);
  assert.equal(query.has("min_size_bytes"), false);
  assert.equal(query.get("source_id"), "ais");
  assert.equal(query.get("data_format"), "parquet");
  assert.equal(query.get("limit"), "50");
  assert.equal(query.get("offset"), "0");
});

test("preserves zero-valued numeric catalog filters", () => {
  const query = buildCatalogAssetQuery(
    { min_records: "0", min_size_bytes: "0" },
    { limit: 50, offset: 0, sortBy: "name", sortDir: "asc" },
  );

  assert.equal(query.get("min_records"), "0");
  assert.equal(query.get("min_size_bytes"), "0");
});
