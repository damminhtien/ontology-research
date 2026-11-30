# Vehicle Reference competency questions

This Phase 0 workload adds ten questions to the 41 existing CQs. Each row in
the [shared CQ contract](competency_questions.md) maps to one query and one
expected-result spec. The fixture and queries run offline on a graph containing
the ontology modules plus `benchmarks/datasets/vehicle_reference/`.

The graph uses the planned Vehicle Reference vocabulary so Phase 1 can develop
classes and shapes against these queries. These fixtures are a CQ contract;
they are not ontology declarations or source production records. Values marked
synthetic exercise history, conflict, unresolved and negative behavior.

| ID | Input cases | Gold-result behavior | Provenance required | SLO target | Negative case |
|---|---|---|---|---|---|
| VR-01 | AIS scheme + code `80`; aircraft designator scheme + code `A320`; AIS code `999` | `80` returns the AIS tanker concept; `A320` returns the aircraft type-designator concept; unknown code has unbound concept, label and source | Scheme IRI, code lexical value and source IRI | < 50 ms | `999` and a code in the wrong scheme produce no concept |
| VR-02 | Wikidata family Q6475 | Returns model Q18784360 as a member of Airbus A320 family | Wikidata QIDs for family and model | < 100 ms | Unrelated family produces no model row |
| VR-03 | Wikidata model Q18784360 | Returns manufacturer Q67 with its source label | Wikidata statement P176 and entity IDs | < 100 ms | Model with no maker assertion produces no row |
| VR-04 | Model Q18784360 and specification kind `length` | Returns source assertions with raw value, unit, source and locator. This CQ reads source-reported claims and does not rate their factual accuracy | Wikidata revision and statement ID for the source claim; synthetic source and locator for mutations | < 500 ms | A specification assertion missing evidence locator is excluded |
| VR-05 | Titanic Q25173 and the AIS-only fixture vessel | Query returns Olympic-class Q767166 for Titanic. The AIS-only vessel has no result row | Wikidata source for Titanic and class; synthetic label for AIS-only case | < 100 ms | AIS functional type alone does not return a design class |
| VR-06 | Crosswalk from OpenFlights A320 code to Wikidata A320 model | Returns a candidate and its basis plus both source records. A same-label decoy stays unresolved | OpenFlights code and Wikidata model QID, with mapping basis/status | < 100 ms | Same label alone cannot return an accepted model mapping |
| VR-07 | Classification history for the AIS-only fixture vessel | Returns code `70` valid on `[2026-11-20, 2026-11-21)`, code `80` from `2026-11-21` onward, and only code `80` at the first interval's exclusive end | Assertion ID, source and locator for each history record | < 500 ms | At the exclusive end of the first interval, the `70` assertion is not active |
| VR-08 | Wikidata A320 model, AIS type concept `80`, synthetic aircraft instance | Returns three distinct resources and roles: `VehicleModel`, `skos:Concept` and `Aircraft` | Wikidata ID for model; source code for type concept; explicit synthetic marker for instance | < 50 ms | Shared display text cannot collapse the three resources |
| VR-09 | All unresolved vehicle references | Returns the unresolved `Airbus A320` source reference | Synthetic source record key and unresolved status | < 50 ms | The resolved control record is omitted |
| VR-10 | Length assertions for model Q18784360 | Returns unequal normalized values whose valid-time intervals overlap, retaining both raw values, units and sources | Assertion, source and evidence locator on each value | < 500 ms | `35.75 m` and `3575 cm` normalize equally; the next-day value starts at the prior interval's exclusive end |

The latency figures are design targets for later API benchmarking. This offline
fixture validates result correctness; it does not measure request p95.

## Pinned source samples

`benchmarks/datasets/vehicle_reference/sources.json` records retrieval date,
source version or record revision, locator, license statement and SHA-256 for
every local sample. `README.md` in the fixture folder explains the separate
data notice and identifies synthetic RDF additions.

| Sample | Pinned records |
|---|---|
| Wikidata structured data, CC0 | Q18784360 rev. 2480618600; Q25173 rev. 2565084695; Q6475 rev. 2570109437; Q67 rev. 2560719646; Q767166 rev. 2485626243; Q11573 rev. 2571732324; Q174728 rev. 2572533228 |
| ITU-R M.1371-6 (02/2026) | AIS type 70 and 80 labels from Table 51, p. 113 |
| OpenFlights `planes.dat` at commit `3b0e4d82e0f1c660c706c92bc00dec608a7d8eab` | Third field `A320` on source line 15, under the ODbL/DBCL notice |

Wikidata structured data is CC0. ITU-R M.1371-6 is available as a free
download. The small OpenFlights excerpt has its own ODbL/DBCL attribution and
share-alike notice, separate from the repository software license. The sample
copies only the aircraft designator field. Its source is recorded as
OpenFlights and as a candidate mapping in the fixture.

## Acceptance

- All 10 IDs are `Required` in the shared CQ contract and have one SPARQL file
  and one expected-result JSON spec.
- Tests read only local fixtures. They verify each pinned source checksum and
  exercise negative mutations for unknown and wrong-scheme codes, missing
  family/manufacturer matches, missing evidence, classification inference,
  same-label identity, unresolved references and temporal/unit boundaries.
- Legacy and Vehicle Reference queries execute on isolated graphs.
- All 41 legacy expected rows remain unchanged.
- RDFLib, Jena ARQ and Oxigraph return the expected variables and rows for all
  51 required CQs.
- `make check` and `git diff --check` pass.
- `make oxigraph-cq` with a local Jena installation confirms the same 51
  expected rows on RDFLib, Oxigraph and Jena ARQ using cached dependencies and
  local fixtures. It does not download source data or run scale benchmarks.
