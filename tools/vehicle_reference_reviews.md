# Vehicle Reference adjudication

`evaluate_vehicle_reference_reviews.py prepare` freezes the candidate sample,
archive hashes, ITU and input snapshot hashes, and event-log checkpoint into an
output directory. It refuses to overwrite an existing queue. The default
resolution snapshot is `snap-20261130T153335Z-46080584`. FAA and ICAO fuzzy
samples use seed 42 and 300 rows each. AIS and ICAO alias groups are censuses.

```sh
make vehicle-reference-reviews REFERENCE_REVIEW_ARGS='prepare --output-dir /path/to/new-directory'
make vehicle-reference-reviews REFERENCE_REVIEW_ARGS='score --output-dir /path/to/new-directory --report /path/to/report.json'
```

The output directory contains `crosswalk-review.jsonl`, `vessel-review.jsonl`,
`vessel-private.jsonl`, and a checksum manifest. Give the crosswalk queue to
reviewers independently. Give vessel reviewers only `vessel-review.jsonl`,
which excludes predictions. Store raw evidence, vessel IDs and completed
reviews outside Git. The local report is an aggregate.

Write one JSON object per line in `crosswalk-decisions.jsonl`. Each decision
identifies the queue's `case_id`, a unique `reviewer_id`, and `role` as
`reviewer` or `arbitrator`. Include `decision` (`correct`, `incorrect`, or
`unresolved`) and `reason`. Resolved decisions require `relation` and an
`evidence` array with `side` (`source` or `target`), `url`, `locator` and
`version`. The source side must cite ITU, FAA or ICAO for the matching group.
The target side must cite the target definition. Aviation evidence must cite an
authority beyond Wikidata, Wikipedia or a GitHub mirror. The tool validates
citation fields and domains. Reviewers must verify the contents themselves.

An AIS `correct` vote uses relation `equivalent`; broader, narrower, overlap,
and different meanings are incorrect. FAA uses `same_model` for a correct
manufacturer, model and series. ICAO uses `includes_model` when the target
model is within the designator. Both use `different` for an incorrect match.
An unresolved vote has a null relation. Two distinct reviewers must agree on
both the decision and the relation. A third reviewer may arbitrate disagreement.

For each vessel write evidence records in `vessel-evidence.jsonl`. Supply
`case_id`, `imo`, `authority` (`emsa`, `dnv`, or `lloyds_register`), `url`,
`locator`, `version`, `raw_type`, `recorded_on` in ISO date format, and `names`
containing names supported by that record. An inclusive, independently sourced
`effective_from` and `effective_to` can establish temporal coverage. Otherwise,
two records with matching types must bracket the observation and each be at
most 365 days away. A record dated on the observation date also qualifies.
Set `conversion_conflict` to true when evidence documents a conflicting type or
conversion. Unknown type labels and unresolved identity remain excluded.

The predefined registry label table and AIS grouping are in
`tools/vehicle_reference_review.py`. Generic AIS groups are evaluated at the
cargo, tanker, and passenger level. Reserved codes and the articulated tug and
barge code remain unknown. Source-asserted cargo hazard categories do not enter
the physical-vessel comparison.

Run `score` after every review batch. It verifies frozen input hashes, validates
review records, and reports unresolved counts separately. It uses a one-sided
95% exact hypergeometric lower bound for each sampled crosswalk stratum, with
unresolved items treated as unsuccessful for the bound. Each census reports its
observed proportion. The 99% target status remains insufficient while items
are unresolved. The vessel 98% target requires at least 150 independently
verified in-scope vessels. A checksum-valid IMO is a candidate identifier, so
reviewers must still verify the IMO and vessel name against the cited registry.
