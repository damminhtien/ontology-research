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
The validated cross-vocabulary fixture that makes O1–O7 identifiable is
documented in
[`ontology-cross-vocabulary-benchmark.md`](ontology-cross-vocabulary-benchmark.md).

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
| WDC Products | integrated | official `80pair` archive, large development, 100% unseen test; raw archive stays outside Git |
| Geographic Settlements | integrated | Leipzig archive, checksum-pinned loader, entity-disjoint 60/20/20 framework split |
| OpenEA D-W-15K-V2 | integrated | checksum-pinned OpenEA v2 loader and five official folds; raw archive stays outside Git |
| OpenEA D-W-100K-V2 | integrated | checksum-pinned OpenEA v2 loader, five official folds, and executed scale report |
| DBP2.0 | integrated | official Figshare archive, three settings, explicit linked/unlinked splits, and open-world report |
| OpenSanctions pairs | access-requires-token | grouped data is monthly and token-gated; no raw data committed |
| VehicleReference-ER-Bench | offline fixture | 27 source records, 17 independent labels, 19 gold clusters |
| VehicleReference cross-vocabulary v1 | offline identifiable fixture | 462 records, 300 split-aware labels, 11 accepted mappings, 2-review catalog; engineering validation only |
| WDC Block | integrated | official small/train_l archive, full-table blocker, checksum-pinned report |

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
p50/p95/p99 latency summaries. OpenEA D-W-15K-V2 and D-W-100K-V2 use the
closed-world alignment subset; DBP2.0 uses the explicit unlinked lists for
open-world rejection.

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
FEBRL4 is synthetic and largely closed-world; WDC Products, WDC Block, and
Geographic Settlements have different cluster and candidate-generation
semantics; OpenEA measures graph alignment rather than ordinary open-world ER;
DBP2.0 adds dangling entities; and OpenSanctions labels are monthly,
access-controlled, and include unsure judgments. These datasets must therefore
be reported separately rather than pooled into one headline F1.

The current result is an executable framework and bounded results on the local
fixture, FEBRL4, WDC Products, Geographic Settlements, WDC Block, OpenEA
D-W-15K-V2 and D-W-100K-V2, and DBP2.0.
These external results are still dataset-specific observations, not evidence
that ontology improves entity resolution in general. WDC labels are treated
as silver and use the publisher's sampled pair universe; GeoSet uses a
framework-defined entity-disjoint split and records one deterministic
singleton-overlap normalization. WDC Block is a full-table blocking benchmark
with a separate candidate-recall/reduction protocol. OpenEA is a closed-world
graph-alignment benchmark: B2/B5/O0 are measurable, while O1-O7 remain not identifiable until
a validated DBpedia-Wikidata ontology mapping is supplied. Both 15K and 100K
results are therefore scale controls, not ontology ablation evidence. DBP2.0
is an open-world relation-only control: its runner is integrated, but its
candidate recall is very low because the release provides no validated
cross-vocabulary semantic mapping. OpenSanctions remains blocked by its
token-gated monthly release.

## Hard-dataset execution

Raw archives remain outside Git. Download and verify the official releases into
an external directory, then point the CLI at the extracted files:

```bash
mkdir -p /private/tmp/ontology-research-hard-datasets/wdc80pair
curl -L --fail --silent --show-error \
  https://data.dws.informatik.uni-mannheim.de/largescaleproductcorpus/data/wdc-products/80pair.zip \
  -o /private/tmp/ontology-research-hard-datasets/wdc80pair/80pair.zip
echo 'b2044939cee5ea6f12148a2f3551508de3cb77660dfc91767c44daaf9d8a9c4a  80pair.zip' \
  | shasum -a 256 -c -
unzip -q -o /private/tmp/ontology-research-hard-datasets/wdc80pair/80pair.zip \
  -d /private/tmp/ontology-research-hard-datasets/wdc80pair

mkdir -p /private/tmp/ontology-research-hard-datasets/geographic_settlements
curl -L --fail --silent --show-error \
  https://dbs.uni-leipzig.de/files/datasets/geographicalSettelments.zip \
  -o /private/tmp/ontology-research-hard-datasets/geographic_settlements/geographicalSettelments.zip
echo '76a5b8d261607f6c77a9cd79eaf4b0bb60e8b4ebfad3802b4bd01a02d97cc02e  geographicalSettelments.zip' \
  | shasum -a 256 -c -
unzip -q -o /private/tmp/ontology-research-hard-datasets/geographic_settlements/geographicalSettelments.zip \
  -d /private/tmp/ontology-research-hard-datasets/geographic_settlements
```

The selected WDC configuration is intentionally difficult: 80% corner cases,
large development sets, and a test split whose 500 product entities are unseen
in development. The loader uses only the official 4,500 test pairs as the
pairwise universe; it does not treat every unobserved offer pair as a negative.
GeoSet has no publisher train/validation/test split, so the loader creates a
stable-hash 60/20/20 split by normalized gold cluster and evaluates only
cross-source candidate pairs. The publisher's cluster membership is retained
only as silver truth, never as a feature.

Example runs:

```bash
.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset wdc_products \
  --data-directory /private/tmp/ontology-research-hard-datasets/wdc80pair \
  --output benchmarks/entity_resolution/reports/wdc-products-80cc-100un-v1.json \
  --csv-output benchmarks/entity_resolution/reports/wdc-products-80cc-100un-v1.csv \
  --pareto-svg docs/evaluations/figures/wdc-products-80cc-100un-v1-pareto.svg \
  --pr-svg docs/evaluations/figures/wdc-products-80cc-100un-v1-pr.svg

.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset geographic_settlements \
  --data-directory /private/tmp/ontology-research-hard-datasets/geographic_settlements \
  --output benchmarks/entity_resolution/reports/geographic-settlements-v1.json \
  --csv-output benchmarks/entity_resolution/reports/geographic-settlements-v1.csv \
  --pareto-svg docs/evaluations/figures/geographic-settlements-v1-pareto.svg \
  --pr-svg docs/evaluations/figures/geographic-settlements-v1-pr.svg

.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset wdc_block \
  --data-directory /private/tmp/ontology-research-wdc-block \
  --wdc-block-max-posting-size 200 \
  --wdc-block-k 50 \
  --bootstrap-resamples 2000 \
  --output benchmarks/entity_resolution/reports/wdc-block-small-train-l.json \
  --csv-output benchmarks/entity_resolution/reports/wdc-block-small-train-l.csv \
  --wdc-block-svg docs/evaluations/figures/wdc-block-small-train-l-blocking.svg

.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset openea_d_w_15k_v2 \
  --data-directory /private/tmp/ontology-research-openea-v2/OpenEA_dataset_v2.0/D_W_15K_V2 \
  --alignment-max-posting-size 1000 \
  --alignment-max-candidates 1000 \
  --alignment-top-k 10 \
  --bootstrap-resamples 2000 \
  --output benchmarks/entity_resolution/reports/openea-d-w-15k-v2.json \
  --csv-output benchmarks/entity_resolution/reports/openea-d-w-15k-v2.csv \
  --alignment-svg docs/evaluations/figures/openea-d-w-15k-v2-alignment.svg

.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset openea_d_w_100k_v2 \
  --data-directory /private/tmp/ontology-research-openea-v2-100k/OpenEA_dataset_v2.0/D_W_100K_V2 \
  --alignment-max-posting-size 1000 \
  --alignment-max-candidates 1000 \
  --alignment-top-k 10 \
  --bootstrap-resamples 2000 \
  --output benchmarks/entity_resolution/reports/openea-d-w-100k-v2.json \
  --csv-output benchmarks/entity_resolution/reports/openea-d-w-100k-v2.csv \
  --alignment-svg docs/evaluations/figures/openea-d-w-100k-v2-alignment.svg

.venv/bin/python tools/evaluate_entity_resolution.py \
  --dataset dbp2_v0 \
  --data-directory /private/tmp/ontology-research-dbp2/DBP2.0 \
  --dbp2-max-posting-size 1000 \
  --dbp2-max-candidates 50 \
  --alignment-top-k 10 \
  --bootstrap-resamples 2000 \
  --output benchmarks/entity_resolution/reports/dbp2-v0.json \
  --csv-output benchmarks/entity_resolution/reports/dbp2-v0.csv \
  --dbp2-svg docs/evaluations/figures/dbp2-v0-alignment.svg
```

The first executed hard-dataset results are recorded in
[`ontology-entity-resolution-hard-datasets-report.md`](ontology-entity-resolution-hard-datasets-report.md).
The OpenEA runs use the verified external archive, all five official folds,
bounded candidate-generation caps, and 2,000 bootstrap resamples. Their raw
archive remains outside Git; the generated JSON, CSV, and SVG artifacts are
versioned in the repository. The 100K run is the scale result: it measured
961.972 seconds and 1,424.16 MiB peak RSS on the recorded macOS arm64 host.
The DBP2.0 run evaluates all three settings in both directions with explicit
unlinked truth; it measured 13.115 seconds in the runner and 1,335.81 MiB peak
RSS under the recorded relation-signature caps.
