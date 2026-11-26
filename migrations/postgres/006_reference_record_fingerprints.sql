ALTER TABLE reference_source_records
    ADD COLUMN IF NOT EXISTS record_sha256 text;
