import assert from "node:assert/strict";
import test from "node:test";

import {
  featureKey,
  filterGeospatialFeatures,
  prepareGeospatialFeatures,
} from "../../static/views/map_data.js";

const observation = {
  type: "Feature",
  id: "entity-1|location-1",
  properties: {
    entity_id: "entity-1",
    name: "Example observation",
    entity_type: "Vessel",
    location_uri: "https://example.test/location/1",
    source_ids: ["source-1"],
    identity_reports: [{ mmsi: "9139218" }],
  },
  geometry: { type: "Point", coordinates: [110.5, 15.25] },
};

test("prepares only valid source points without filling missing telemetry", () => {
  const result = prepareGeospatialFeatures({
    features: [
      observation,
      { ...observation, geometry: { type: "LineString", coordinates: [] } },
      { ...observation, geometry: { type: "Point", coordinates: [181, 15] } },
    ],
  });

  assert.deepEqual(result, [observation]);
  assert.equal(result[0], observation);
  assert.equal(result[0].properties.heading_deg, undefined);
  assert.equal(result[0].properties.speed_knots, undefined);
});

test("filters only by recorded entity type and source metadata", () => {
  const features = [
    observation,
    {
      ...observation,
      id: "entity-2|location-2",
      properties: {
        ...observation.properties,
        entity_id: "entity-2",
        entity_type: undefined,
        name: "Vessel report",
        source_ids: ["source-2"],
        identity_reports: [],
      },
    },
  ];

  assert.deepEqual(filterGeospatialFeatures(features, { entityType: "Vessel" }), [observation]);
  assert.deepEqual(filterGeospatialFeatures(features, { query: "source-1" }), [observation]);
  assert.deepEqual(filterGeospatialFeatures(features, { query: "9139218" }), [observation]);
  assert.equal(featureKey(features[1]), "entity-2|location-2");
});
