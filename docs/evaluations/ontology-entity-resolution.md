# Ontology-aware entity-resolution evaluation

This evaluation is an experimental boundary around Semantic Foundry’s
production identity service. It does not change the resolver, event contracts,
assertion model, provenance model, PostgreSQL adapters, or SHACL shapes. The
purpose is to measure whether ontology-aware evidence improves entity
resolution, especially false-merge prevention, under a controlled protocol.

The implementation lives in
`foundry/evaluation/entity_resolution/`; the unified command is:

```bash
FOUNDRY_DATA_ROOT=/private/tmp/ontology-research-eval make entity-resolution-eval \
  ENTITY_RESOLUTION_ARGS='--dataset vehicle_reference_er_bench'
```

The default command runs five fixed seeds (`42,43,44,45,46`), writes a JSON
report, a flat CSV table, and two dependency-free SVG plots under
`build/entity-resolution/<dataset>/`. Use `--list-datasets` to inspect the
manifest inventory and optional adapter availability without downloading data.
Add `--leave-one-out` for the seven O7 leave-one-component-out runs and
`--robustness` for the nine deterministic perturbation scenarios. The committed
fixture execution is summarized in
[`ontology-entity-resolution-report.md`](ontology-entity-resolution-report.md).

## Existing implementation audited

The production code already provides several semantic safeguards that are
treated as measured mechanisms rather than assumed improvements:

| Existing mechanism | Production surface | Evaluation treatment |
| --- | --- | --- |
| Entity type boundary | `foundry/identity.py` | B0/B1/B2/B5 baseline behavior and O1 type compatibility |
| Authoritative vs candidate-only identifiers | `foundry/identity.py` | B0 exact authoritative identifiers; candidate-only IDs remain evidence |
| Review and conflict outcomes | `foundry/identity.py` | Predictions retain `MATCH`, `NON_MATCH`, `REVIEW`, `CONFLICT` |
| Cannot-link validation | `foundry/identity.py`, `foundry/merge.py` | O6 clustering safeguard and violation metric |
| Ontology-scoped candidate rules | `foundry/linking_rules.py` | B5/context adapter; candidates never become identity events |
| Assertion compatibility and provenance | `foundry/assertions.py`, `foundry/provenance.py` | Semantic fusion metric contract and evidence fields |
| Reference crosswalk review | `foundry/reference_resolution.py` | Candidate-only mappings; no automatic identity assertion |
| SHACL and canonical validation | `tools/validate.py`, `foundry/production_validation.py` | Reported separately from identity correctness |
| Splink FEBRL4 evaluation | `tools/evaluate_splink.py` | Existing detailed baseline remains the P0 reproduction path |

No production mechanism was promoted merely because it used ontology terms.

## Hypotheses and failure criteria

Each hypothesis is evaluated independently. A component is a candidate for
production only if its quality effect is measured at equivalent operating
points and its cost remains within the declared budget.

| ID | Experiment | Primary outcome | Failure criterion |
| --- | --- | --- | --- |
| H1 | O0 versus O1 on identical scored candidates and end-to-end candidates | false-positive rate and cannot-link violations | no precision gain, or recall loss without a supported false-merge reduction |
| H2 | O1 versus O2 with cross-vocabulary/taxonomy fixtures | pairwise recall and B³ F1 on heterogeneous classifications | no improvement over type-only control, or mapping errors create false matches |
| H3 | O2 versus O4 with relation/context features | ambiguous-pair precision and review workload | no improvement at fixed recall, or relational evidence propagates a wrong merge |
| H4 | O4 versus O5 with valid-time intervals and identifier reassignment | temporal false positives and recall | temporal logic does not reject reassignment, or rejects overlapping valid records |
| H5 | O5 versus O6 on transitive adversarial cases | over-merge rate and incorrect transitive co-memberships | any hard cannot-link violation, or no reduction at equivalent recall |
| H6 | O6 versus O7 on fused assertions | assertion correctness, provenance preservation, replay consistency | semantic validation passes only after filtering while assertion correctness is unchanged or worse |
| H7 | candidate-generation comparison at equal K/budget | candidate recall@K, reduction ratio, throughput, RSS | candidate recall drops below the declared target or cost exceeds budget |
| H8 | Pareto comparison across precision targets | recall versus p95 latency, review load, and memory | quality gain does not justify overhead at any supported operating point |

The framework reports a failed or unsupported hypothesis explicitly. It does
not turn a failed threshold or an empty/insufficient gold set into a positive
claim.

## Controlled configurations

### Conventional track

The catalog exposes the requested methods:

* B0: exact authoritative identifier adapter;
* B1: normalized exact-name matching;
* B2: deterministic Jaro-Winkler, token, and edit-similarity baseline;
* B3: adapter status for the existing Splink evaluator (`splink` is optional
  and is not installed in the project environment by default);
* B4: optional embedding retrieval adapter status;
* B5: graph-context matching without ontology reasoning.

B0/B1/B2/B5 are executable in the offline fixture. B3 remains the existing
`tools/evaluate_splink.py` path, whose FEBRL4 protocol is intentionally kept
separate because it uses Splink’s isolated environment and more detailed
training controls. B4 is not fabricated when no embedding model is present.

### Ontology ablation track

O0 uses the conventional B2 feature set. O1 through O7 add cumulative
components:

1. entity type compatibility;
2. taxonomy and cross-vocabulary concept alignment;
3. property domain/range compatibility;
4. relationship and contextual consistency;
5. temporal interval compatibility;
6. constraint-aware clustering;
7. evidence quality and fusion/validation bookkeeping.

The scorer renormalizes active feature weights. Missing ontology assertions
produce neutral evidence (`0.5`), not a hard negative. Only explicit
disjointness and independently evidenced cannot-links are hard constraints.
The API accepts a fixed candidate set so matching-only comparisons can be
performed separately from end-to-end candidate-generation comparisons.

Leave-one-out removes one O7 scoring component at a time while retaining common
hard integrity safeguards. Robustness scenarios perturb only feature inputs or
ontology mappings and preserve independent labels, clusters, and split
assignments.

## Dataset manifests

Every requested benchmark has a versioned manifest under
`benchmarks/entity_resolution/manifests/`. Manifests record the source URL,
publisher, retrieval date, license status, schema, source statistics, official
split semantics, preprocessing rules, and limitations. Raw external datasets
are not committed.

Current local status:

| Dataset | Status | Notes |
| --- | --- | --- |
| FEBRL4 | integrated | local checksum-pinned Splink files; entity-disjoint 60/20/20 loader |
| WDC Products | manifest-only | official benchmark metadata verified; data/license redistribution needs review |
| Geographic Settlements | manifest-only | Leipzig source and CC statement recorded; exact archive checksum still required |
| OpenEA D-W-15K-V2 | manifest-only | OpenEA v2 source and GPL statement recorded; archive not local |
| OpenEA D-W-100K-V2 | manifest-only | same limitation at larger scale |
| DBP2.0 | manifest-only | exact official archive/version still needs pinning |
| OpenSanctions pairs | access-requires-token | grouped data is monthly and token-gated; no raw data committed |
| VehicleReference-ER-Bench | offline fixture | 27 source records, 17 independent labels, 19 gold clusters |
| WDC Block | manifest-only | paper/source identified; exact release and checksum still required |

The small vehicle fixture intentionally separates manually verified gold labels
from synthetic adversarial labels. It includes multilingual aliases, identical
names for distinct vessels, family/model/variant distinctions, incompatible
types, temporal identifier reassignment, contradictory context, and a
transitive false-merge case. The label rationale is independent of the
identifier or ontology field that a method may use.

## Metrics and uncertainty

The JSON report includes candidate recall, recall@K, reduction ratio,
candidate throughput, pairwise precision/recall/F1/F0.5/AUPRC, fixed-precision
recall, precision-coverage curves, review/conflict counts, B³ and pairwise
cluster metrics, exact partition recovery, over/under-merge rates, largest
contaminated cluster, cannot-link violations, and transitive false merges.
The contract also includes Hits@1/5/10, mean reciprocal rank, open-world
alignment precision/recall, unmatched-entity rejection, and interpolated
p50/p95/p99 latency summaries for future graph-alignment and scalability runs.

Semantic fusion metrics are available as a separate contract and report gold
assertion correctness, relationship propagation errors, contradiction
detection, provenance preservation, and deterministic replay consistency.
SHACL conformance is never substituted for any of these measures.

Thresholds are tuned on validation only under a precision constraint, then
locked before test. Five fixed seeds are run where the method is stochastic or
seed-parameterized. The report stores mean, standard deviation, and a
deterministic bootstrap 95% interval. Small fixtures are still reported with
their sample size; their intervals are not publication-scale evidence.

The robustness suite covers missing attributes, typographical errors,
multilingual aliases, ambiguous names, identifier corruption, conflicting
source records, incomplete ontology coverage, incorrect mappings, and increasing
candidate density.

## Reproduction and provenance

The report records:

* the source Git commit SHA;
* an SHA-256 fingerprint of ontology and SHACL inputs;
* dataset manifest content and fixture checksums;
* configuration, precision targets, split policy, and random seeds;
* Python/package versions, interpreter path, platform, machine, and CPU count.

For the existing FEBRL4/Splink reproduction, use the already audited path:

```bash
make splink-fetch
make splink-test
make splink-eval
```

Its controlled name-only comparison and source revision are documented in
`docs/guides/splink-evaluation.md` and
`benchmarks/evaluations/febrl4_sources.json`. The new loader provides a common
dataset contract for future cross-dataset adapters but does not silently
replace Splink’s established protocol.

## Threats to validity

The offline vehicle fixture is intentionally small and contains constructed
adversarial cases. It can prove implementation invariants and expose failure
modes, but cannot establish effect sizes for the requested external domains.
FEBRL4 is synthetic and largely closed-world; WDC Products and Geographic
Settlements have different cluster and source semantics; OpenEA measures graph
alignment rather than ordinary open-world ER; and OpenSanctions labels are
monthly, access-controlled, and include unsure judgments. These datasets must
therefore be reported separately rather than pooled into one headline F1.

The current result is an executable framework and a bounded offline result,
not evidence that ontology improves entity resolution in general. External
results remain blocked until their official archives, licenses, checksums, and
split files are locally pinned.
