export function buildCatalogAssetQuery(filters, { limit, offset, sortBy, sortDir }) {
  const params = new URLSearchParams();
  const values = {
    ...filters,
    limit: String(limit),
    offset: String(offset),
    sort_by: sortBy,
    sort_dir: sortDir,
  };
  for (const [key, value] of Object.entries(values)) {
    if (value !== null && value !== undefined && value !== "") {
      params.set(key, String(value));
    }
  }
  return params;
}
