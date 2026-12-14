export const LOCAL_OSM_MIN_ZOOM = 6;

export function getMapFitBoundsOptions() {
  return { padding: 48, maxZoom: 8, duration: 0 };
}

export function fitMapToBounds(map, bounds) {
  map.fitBounds(bounds, getMapFitBoundsOptions());
  if (map.getZoom() < LOCAL_OSM_MIN_ZOOM) {
    map.jumpTo({ zoom: LOCAL_OSM_MIN_ZOOM });
  }
}

export function prepareGeospatialFeatures(payload) {
  if (!Array.isArray(payload?.features)) return [];

  return payload.features.filter((feature) => {
    const coordinates = feature?.geometry?.coordinates;
    return feature?.type === "Feature"
      && feature.geometry?.type === "Point"
      && Array.isArray(coordinates)
      && Number.isFinite(coordinates[0])
      && Number.isFinite(coordinates[1])
      && coordinates[0] >= -180
      && coordinates[0] <= 180
      && coordinates[1] >= -90
      && coordinates[1] <= 90;
  });
}

export function filterGeospatialFeatures(features, { query = "", entityType = "" } = {}) {
  const normalizedQuery = String(query).trim().toLocaleLowerCase();

  return features.filter((feature) => {
    const properties = feature.properties ?? {};
    if (entityType && properties.entity_type !== entityType) return false;
    if (!normalizedQuery) return true;

    const searchableValues = [
      properties.name,
      properties.entity_id,
      properties.entity_type,
      properties.category,
      properties.location_uri,
      properties.observed_at,
      properties.recorded_at,
      properties.identity_reports === undefined || properties.identity_reports === null
        ? ""
        : JSON.stringify(properties.identity_reports),
      ...(Array.isArray(properties.source_ids) ? properties.source_ids : []),
      ...(Array.isArray(properties.assertion_ids) ? properties.assertion_ids : []),
    ];

    return searchableValues.some((value) => String(value ?? "").toLocaleLowerCase().includes(normalizedQuery));
  });
}

export function featureKey(feature) {
  if (feature.id !== undefined && feature.id !== null) return String(feature.id);

  const properties = feature.properties ?? {};
  return String(properties.entity_id ?? "") + "|" + String(properties.location_uri ?? "");
}
