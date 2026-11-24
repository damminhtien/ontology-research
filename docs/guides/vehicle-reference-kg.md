# Maritime Vehicle Reference KG

Phase 3 builds the first source-backed reference snapshots for maritime
classification. It adds source adapters and Parquet snapshots on the Phase 1
ontology and Phase 2 reference contracts.

## Build a bounded snapshot

```bash
.venv/bin/python tools/build_maritime_reference.py \
  --source all \
  --page-size 500 \
  --max-records 500
```

The default root is `$FOUNDRY_REFERENCE_ROOT` or
`~/Data/ontology-research/data/reference`. `--max-records` is a separate cap
for each Wikidata taxonomy: ship types and ship classes. The command does not
fetch individual vessels. To parse an already downloaded ITU document, pass
`--ais-source-path /path/to/M.1371-6.docx`; the parser still records the
canonical ITU source URL and exact bytes.

After fetching, rebuild the normalized snapshot from the newest complete raw
Wikidata batch without network access with
`.venv/bin/python tools/build_maritime_reference.py --source wikidata --from-raw`.

## Source mappings

| Source record | Reference contract | Meaning retained |
|---|---|---|
| AIS Table 51 values `01`–`99` | `ReferenceConcept` | Scheme-scoped vessel functional classifications |
| AIS field value `0` | `ReferenceConcept` | “Not available or no ship”; it is not a vessel model |
| Table 51 headings | `ReferenceConcept` in a separate group scheme | Broader classification headings, not AIS field codes |
| Wikidata ship type, Q2235308 | `ReferenceConcept` | Source-identified type concept; P279 parents become broader IDs |
| Wikidata ship class, Q559026 | `ReferenceEntity(entity_kind="design_class")` | Design-class reference entity; P279 and P176 are preserved relations |
| Wikidata manufacturer referenced by P176 | `ReferenceEntity(entity_kind="manufacturer")` | Manufacturer ID and labels when available |

Every row keeps a stable source record key, source version, retrieval time and
license metadata. A code such as AIS `80` stays a classification concept. It
does not assert a tanker subtype, vessel model or class for any individual
vessel. Crosswalk decisions require the Phase 5 matching policy and evidence.

## Raw snapshots and licensing

Exact ITU DOCX and Wikidata SPARQL JSON response bytes are written to
`<reference-root>/raw/sources/`. The versioned manifest records source URL,
content type, source version, retrieval time, license fields and SHA-256.
Repeated requests with the same bytes and request metadata are idempotent.
`read_raw_snapshot()` verifies the stored hash before returning bytes.

Wikidata structured data is CC0 under the [Wikidata licensing policy](https://www.wikidata.org/wiki/Wikidata:Licensing).
For ITU, the snapshot records `NOASSERTION` and links to the [ITU terms of use](https://www.itu.int/en/about/Pages/terms-of-use.aspx); a downloadable recommendation is not treated as permission to redistribute it.

The initial implementation fetches a bounded reference slice. Completeness,
cross-source mappings, specifications from additional trusted sources and
individual vessel enrichment remain separate work items; unresolved mappings
stay unresolved.
