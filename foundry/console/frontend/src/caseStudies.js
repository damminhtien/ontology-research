// Show the timezone supplied by the source, even on a machine in another zone.
export function displayTime(value) {
  if (!value) return "";
  const [date, time] = value.split("T");
  const day = date.split("-").reverse().join("/");
  if (!time) return day;
  const offset = time.endsWith("Z") ? "" : time.slice(-6).replace(/:00$/, "");
  return `${day} · ${time.slice(0, 5)} UTC${offset}`;
}

/** @param {import("./caseTypes").Study["reviews"]} reviews */
export function reviewsAt(reviews, cutoff) {
  return Object.entries(reviews)
    .filter(([,review]) => !cutoff || Date.parse(review.recorded) <= Date.parse(cutoff))
    .sort(([,a],[,b]) => a.recorded.localeCompare(b.recorded));
}

function normalize(value) {
  return value.toLocaleLowerCase("vi").normalize("NFD").replace(/\p{M}/gu, "").replaceAll("đ", "d");
}

export function filterSources(sources, records, search) {
  const needle = normalize(search.trim());
  return Object.entries(sources).flatMap(([id, source]) => {
    const matching = Object.entries(records).filter(([, row]) =>
      row.source === id && normalize([
        source.name, source.types.join(" "), row.key, row.origin, row.description, row.url,
        ...Object.values(row.values),
      ].join(" ")).includes(needle)
    );
    return matching.length ? [{ id, keys: matching.map(([key]) => key) }] : [];
  });
}

/** @param {import("./caseTypes").Study["edges"]} edges */
export function neighbours(edges, selected) {
  return edges.flatMap((edge) => {
    if (edge.from === selected) return [{ ...edge, id: edge.to, incoming: false }];
    if (edge.to === selected) return [{ ...edge, id: edge.from, incoming: true }];
    return [];
  });
}
