CREATE STATISTICS IF NOT EXISTS reference_assertions_predicate_status_mcv (mcv)
ON predicate_iri, literal_value
FROM reference_assertions;

ANALYZE reference_assertions;
