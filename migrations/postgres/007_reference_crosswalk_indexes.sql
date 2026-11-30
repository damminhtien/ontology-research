CREATE INDEX IF NOT EXISTS idx_reference_crosswalk_subject
    ON reference_assertions (subject_id)
    WHERE predicate_iri = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type'
      AND object_id = 'https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#Crosswalk';

CREATE INDEX IF NOT EXISTS idx_reference_crosswalk_status
    ON reference_assertions (literal_value, subject_id)
    WHERE predicate_iri = 'https://damminhtien.github.io/ontology-research/ontology/middle/vehicle#matchStatus';
