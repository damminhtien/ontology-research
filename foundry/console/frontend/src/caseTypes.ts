export type Place = {
  name: string;
  coordinates: [number, number];
  precision: "reported" | "area" | "reference" | "simulation";
  note: string;
  url?: string;
  source?: string;
};

export type CaseSummary = {
  id: string;
  name: string;
  simulated: boolean;
  category: string;
  period: string;
  anchor: Place;
};

type Evidence = {
  iri: string;
  key: string;
  kind: "observation" | "reference";
  status: string;
  source: string;
  description: string;
  url: string;
  origin: string;
  time: string;
  issued: string;
  basis: string;
  recorded: string;
  date: string;
  values: Record<string, string>;
  entities: string[];
};

export type Review = {
  name: string;
  status: string;
  finding: string;
  method: string;
  recorded: string;
  records: string[];
};

type Edge = {from: string; to: string; relation: string; recorded?: string};
export type Frame = {
  timing: Record<string, "available" | "later" | "unknown">;
  links: {record: string; entity: string; relation: string}[];
  relations: Edge[];
};

export type Study = CaseSummary & {
  title: string;
  summary: string;
  finding?: string;
  zone: string;
  focus: string;
  limits: string;
  triples: number;
  places: Record<string, Place>;
  timeline: {
    at: string;
    places: string[];
    frame: Frame;
    title: string;
    date: string;
    description: string;
    records: string[];
    reading?: {label: string; url: string; note: string};
  }[];
  records: Record<string, Evidence>;
  sources: Record<string, {name: string; types: string[]; issued: string; iri: string}>;
  reviews: Record<string, Review>;
  tables: {
    title: string;
    clock?: string;
    cutoff?: string;
    candidates?: {team: string; code: string; alias: string}[];
    headers: string[];
    rows: (string | number)[][];
  }[];
  entities: Record<string, {
    name: string; type: string; aliases: string[]; code: string; iri: string; sources: string[];
  }>;
  edges: Edge[];
};
