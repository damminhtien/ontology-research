CREATE TABLE IF NOT EXISTS read_current_positions (
    assertion_id text PRIMARY KEY,
    entity_id text NOT NULL,
    valid_from timestamptz NOT NULL,
    latitude double precision NOT NULL CHECK (latitude BETWEEN -90 AND 90),
    longitude double precision NOT NULL CHECK (longitude BETWEEN -180 AND 180)
);
CREATE INDEX IF NOT EXISTS idx_read_current_positions_entity_time
    ON read_current_positions (entity_id, valid_from);
CREATE INDEX IF NOT EXISTS idx_read_current_positions_coordinates
    ON read_current_positions (latitude, longitude, entity_id);

WITH candidate AS (
    SELECT a.assertion_id, a.subject_id AS entity_id, a.valid_from,
           split_part(a.object->>'value', ':', 4)::double precision AS latitude,
           split_part(a.object->>'value', ':', 5)::double precision AS longitude
    FROM read_assertions AS a
    JOIN read_entities AS e ON e.entity_id = a.subject_id AND e.merged_into IS NULL
    WHERE a.predicate_iri = 'https://w3id.org/semantic-foundry/core#locatedAt'
      AND a.status = 'asserted' AND a.subject_status = 'resolved'
      AND jsonb_array_length(a.source_ids) > 0
      AND a.object->>'kind' = 'location'
      AND a.object->>'value' ~
          '^urn:osint:crs84:-?[0-9]+(\.[0-9]+)?:-?[0-9]+(\.[0-9]+)?$'
      AND CASE
            WHEN a.object->>'value' ~
                 '^urn:osint:crs84:-?[0-9]+(\.[0-9]+)?:-?[0-9]+(\.[0-9]+)?$'
            THEN split_part(a.object->>'value', ':', 4)::numeric BETWEEN -90 AND 90
            ELSE FALSE
          END
      AND CASE
            WHEN a.object->>'value' ~
                 '^urn:osint:crs84:-?[0-9]+(\.[0-9]+)?:-?[0-9]+(\.[0-9]+)?$'
            THEN split_part(a.object->>'value', ':', 5)::numeric BETWEEN -180 AND 180
            ELSE FALSE
          END
), latest_past AS (
    SELECT entity_id, max(valid_from) AS valid_from
    FROM candidate
    WHERE valid_from <= now()
    GROUP BY entity_id
)
INSERT INTO read_current_positions(assertion_id, entity_id, valid_from, latitude, longitude)
SELECT c.assertion_id, c.entity_id, c.valid_from, c.latitude, c.longitude
FROM candidate AS c
LEFT JOIN latest_past AS p USING (entity_id)
WHERE c.valid_from > now() OR c.valid_from = p.valid_from;
