ALTER TABLE projection_events
    ADD COLUMN IF NOT EXISTS event_time timestamptz,
    ADD COLUMN IF NOT EXISTS applied_at timestamptz;

CREATE INDEX IF NOT EXISTS idx_projection_events_applied_sequence
    ON projection_events (sequence DESC NULLS LAST)
    WHERE applied AND event_time IS NOT NULL AND applied_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS projection_source_freshness (
    source_id text PRIMARY KEY,
    last_event_time timestamptz NOT NULL
);

INSERT INTO projection_source_freshness (source_id, last_event_time)
SELECT source.source_id, max(NULLIF(assertion.recorded_at, '')::timestamptz)
FROM read_assertions AS assertion
CROSS JOIN LATERAL jsonb_array_elements_text(assertion.source_ids) AS source(source_id)
WHERE NULLIF(assertion.recorded_at, '') IS NOT NULL
GROUP BY source.source_id
ON CONFLICT (source_id) DO UPDATE
SET last_event_time = GREATEST(
    projection_source_freshness.last_event_time,
    EXCLUDED.last_event_time
);
