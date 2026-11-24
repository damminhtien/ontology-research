CREATE TABLE IF NOT EXISTS reference_snapshot_state (
    source_id text PRIMARY KEY,
    snapshot_id text NOT NULL,
    source_version text NOT NULL,
    content_sha256 text NOT NULL,
    promoted_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS reference_source_records (
    source_id text NOT NULL,
    source_record_key text NOT NULL,
    snapshot_id text NOT NULL,
    record_type text NOT NULL CHECK (record_type IN ('concept', 'entity', 'assertion')),
    source_version text NOT NULL,
    license_id text NOT NULL,
    license_url text,
    retrieved_at timestamptz NOT NULL,
    PRIMARY KEY (source_id, source_record_key)
);
CREATE INDEX IF NOT EXISTS idx_reference_source_records_snapshot
    ON reference_source_records (source_id, snapshot_id);

CREATE TABLE IF NOT EXISTS reference_concepts (
    source_id text NOT NULL,
    source_record_key text NOT NULL,
    concept_id text NOT NULL,
    scheme_id text NOT NULL,
    code text NOT NULL,
    labels jsonb NOT NULL,
    broader_ids text[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (source_id, source_record_key),
    FOREIGN KEY (source_id, source_record_key)
        REFERENCES reference_source_records (source_id, source_record_key) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_reference_concepts_scheme_code
    ON reference_concepts (scheme_id, code, source_id);
CREATE INDEX IF NOT EXISTS idx_reference_concepts_id
    ON reference_concepts (concept_id);

CREATE TABLE IF NOT EXISTS reference_entities (
    source_id text NOT NULL,
    source_record_key text NOT NULL,
    entity_id text NOT NULL,
    entity_kind text NOT NULL,
    names jsonb NOT NULL,
    external_ids jsonb NOT NULL,
    relations jsonb NOT NULL,
    PRIMARY KEY (source_id, source_record_key),
    FOREIGN KEY (source_id, source_record_key)
        REFERENCES reference_source_records (source_id, source_record_key) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_reference_entities_model_id
    ON reference_entities (entity_id, entity_kind);
CREATE INDEX IF NOT EXISTS idx_reference_entities_kind_source
    ON reference_entities (entity_kind, source_id);

CREATE TABLE IF NOT EXISTS reference_entity_identifiers (
    source_id text NOT NULL,
    source_record_key text NOT NULL,
    entity_id text NOT NULL,
    scheme_id text NOT NULL,
    identifier text NOT NULL,
    PRIMARY KEY (source_id, source_record_key, scheme_id, identifier),
    FOREIGN KEY (source_id, source_record_key)
        REFERENCES reference_entities (source_id, source_record_key) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_reference_entity_identifiers_scheme_code
    ON reference_entity_identifiers (scheme_id, identifier, entity_id);

CREATE TABLE IF NOT EXISTS reference_entity_relations (
    source_id text NOT NULL,
    source_record_key text NOT NULL,
    subject_id text NOT NULL,
    predicate_iri text NOT NULL,
    target_id text NOT NULL,
    PRIMARY KEY (source_id, source_record_key, predicate_iri, target_id),
    FOREIGN KEY (source_id, source_record_key)
        REFERENCES reference_entities (source_id, source_record_key) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_reference_relations_subject_predicate
    ON reference_entity_relations (subject_id, predicate_iri);
CREATE INDEX IF NOT EXISTS idx_reference_relations_target_predicate
    ON reference_entity_relations (target_id, predicate_iri);

CREATE TABLE IF NOT EXISTS reference_assertions (
    source_id text NOT NULL,
    source_record_key text NOT NULL,
    subject_id text NOT NULL,
    predicate_iri text NOT NULL,
    object_kind text NOT NULL CHECK (object_kind IN ('entity', 'literal')),
    object_id text,
    literal_value text,
    datatype_iri text,
    language text,
    unit_iri text,
    valid_from text,
    valid_until text,
    evidence_locator text,
    evidence_text text,
    qualifiers jsonb NOT NULL,
    PRIMARY KEY (source_id, source_record_key),
    FOREIGN KEY (source_id, source_record_key)
        REFERENCES reference_source_records (source_id, source_record_key) ON DELETE CASCADE,
    CHECK ((object_kind = 'entity' AND object_id IS NOT NULL AND literal_value IS NULL)
        OR (object_kind = 'literal' AND object_id IS NULL AND literal_value IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_reference_assertions_subject_predicate
    ON reference_assertions (subject_id, predicate_iri, source_id);
CREATE INDEX IF NOT EXISTS idx_reference_assertions_object_predicate
    ON reference_assertions (object_id, predicate_iri) WHERE object_id IS NOT NULL;
