"""Tests for the console admin API (write ops, auth, audit trail — Phase 5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import CORE_ONTOLOGY, SHAPES_FILE

from foundry.console.app import create_app
from foundry.events import EventLog, make_event
from foundry.identity import IdentityService
from foundry.ingestion import IngestionPipeline
from foundry.namespaces import CORE_LOCATED_AT

TOKEN = "secret-admin-token"


def _seed_log(path: Path) -> tuple[str, str]:
    """Two distinct canonical entities (a plausible under-merge pair)."""
    pipeline = IngestionPipeline(
        identity=IdentityService(),
        log=EventLog(path),
        ontology_path=CORE_ONTOLOGY,
        shapes_path=SHAPES_FILE,
    )
    first = pipeline.ingest_entity(
        name="Org A",
        entity_type="Organization",
        external_source="wikidata",
        external_id="Q1",
        source_id="wikidata:Q1",
    )
    second = pipeline.ingest_entity(
        name="Org B",
        entity_type="Organization",
        external_source="wikidata",
        external_id="Q2",
        source_id="wikidata:Q2",
    )
    return first.canonical_id, second.canonical_id


@pytest.fixture()
def client(tmp_path, monkeypatch):
    log_path = tmp_path / "production.jsonl"
    survivor, duplicate = _seed_log(log_path)
    monkeypatch.setenv("FOUNDRY_CONSOLE_TOKEN", TOKEN)
    monkeypatch.setenv("FOUNDRY_ADMIN_LOG", str(log_path))
    monkeypatch.setenv("FOUNDRY_LAKE_ROOT", str(tmp_path / "lake"))
    from fastapi.testclient import TestClient

    return TestClient(create_app()), tmp_path, survivor, duplicate


def _auth(token=TOKEN):
    return {"Authorization": f"Bearer {token}"}


class TestAdminAuth:
    def test_disabled_without_token_config(self, client, monkeypatch):
        client_under, _tmp, _s, _d = client
        monkeypatch.delenv("FOUNDRY_CONSOLE_TOKEN")
        res = client_under.post("/api/admin/review")
        assert res.status_code == 503

    def test_missing_or_wrong_token_401(self, client):
        _client_under, _tmp, _s, _d = client
        c, _tmp2, _s2, _d2 = client
        assert c.post("/api/admin/review").status_code == 401
        bad = {"Authorization": "Bearer wrong"}
        assert c.post("/api/admin/review", headers=bad).status_code == 401

    def test_correct_token_passes(self, client):
        client_under, _tmp, _s, _d = client
        res = client_under.post("/api/admin/review", headers=_auth())
        assert res.status_code == 200
        assert res.json()["count"] == 0


class TestAdminMergeAudit:
    def test_merge_writes_audited_event_and_lake_row(self, client):
        client_under, tmp, survivor, duplicate = client
        res = client_under.post(
            "/api/admin/merge",
            headers=_auth(),
            json={
                "survivor_id": survivor,
                "duplicate_id": duplicate,
                "reason": "dup qid",
                "actor": "tien",
                "same_entity_evidence": {
                    "evidence_id": "test:reviewed-merge",
                    "source": "fixture",
                    "basis": "explicit-human-review",
                    "recorded_by": "pytest",
                },
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "merged" and body["actor"] == "tien"
        assert body["lake_rows"] == 1

        # audit trail: EntityMerged on the log with the actor recorded
        log_path = tmp / "production.jsonl"
        events = EventLog(log_path).read_all()
        merged = [e for e in events if e.event_type == "EntityMerged"]
        assert len(merged) == 1
        assert merged[0].payload["actor"] == "tien"

    def test_merge_rejection_is_422_without_writes(self, client):
        client_under, tmp, survivor, _dup = client
        res = client_under.post(
            "/api/admin/merge",
            headers=_auth(),
            json={"survivor_id": survivor, "duplicate_id": survivor, "reason": "self"},
        )
        assert res.status_code == 422
        events = EventLog(tmp / "production.jsonl").read_all()
        assert all(e.event_type != "EntityMerged" for e in events)


class TestAdminSplitAndReview:
    def test_split_undoes_console_merge(self, client):
        _client_under, tmp, survivor, duplicate = client
        c, _tmp2, _s2, _d2 = client
        c.post(
            "/api/admin/merge",
            headers=_auth(),
            json={
                "survivor_id": survivor,
                "duplicate_id": duplicate,
                "reason": "r",
                "actor": "tien",
                "same_entity_evidence": {
                    "evidence_id": "test:reviewed-merge",
                    "source": "fixture",
                    "basis": "explicit-human-review",
                    "recorded_by": "pytest",
                },
            },
        )
        res = c.post(
            "/api/admin/split",
            headers=_auth(),
            json={
                "survivor_id": survivor,
                "duplicate_id": duplicate,
                "reason": "undo",
                "actor": "tien",
            },
        )
        assert res.status_code == 200
        events = EventLog(tmp / "production.jsonl").read_all()
        assert [e.event_type for e in events][-1] == "EntitySplit"
        assert events[-1].payload["actor"] == "tien"

    def test_review_queue_lists_queued_facts(self, client, monkeypatch):
        from foundry.merge import rebuild_identity

        client_under, tmp, _survivor, _dup = client
        # a pipeline whose identity is rebuilt from the seeded log (like the
        # admin endpoints do) — otherwise the registry would be empty here
        log_path = tmp / "production.jsonl"
        pipeline = IngestionPipeline(
            identity=rebuild_identity(EventLog(log_path)),
            log=EventLog(log_path),
            ontology_path=CORE_ONTOLOGY,
            shapes_path=SHAPES_FILE,
        )
        # alias collision: one surface name, two same-type entities
        colliding = "urn:world:entity:" + "e" * 32
        pipeline._identity.register(
            entity_id=colliding, entity_type="Organization", aliases=["Org A"]
        )
        pipeline.ingest_location_observation(
            entity_name="Org A",
            entity_type="Organization",
            location_uri="urn:world:location:x",
            valid_from="2026-09-01T00:00:00Z",
            source_ids=["s"],
        )
        monkeypatch.setattr(
            EventLog,
            "read_all",
            lambda _log: pytest.fail("review queue must stream the event log"),
        )
        res = client_under.post("/api/admin/review", headers=_auth())
        body = res.json()
        assert body["count"] == 1
        assert body["items"][0]["reference_name"] == "Org A"


class TestAdminExtendedFeatures:
    def test_admin_history_uses_event_type_index(self, client, monkeypatch):
        c, _tmp, _s, _d = client

        monkeypatch.setattr(
            EventLog,
            "iter_all",
            lambda _log: pytest.fail("admin history must use the indexed event page"),
        )
        res = c.get("/api/admin/history", headers=_auth())
        assert res.status_code == 200
        data = res.json()
        assert data["total"] >= 2
        assert len(data["items"]) <= 50
        assert all(
            item["event_type"] in {"EntityCreated", "EntityMerged", "EntitySplit"}
            or item["event_type"] in {"ExternalIdBound", "ResolutionReviewQueued"}
            for item in data["items"]
        )

    def test_merge_preview(self, client):
        c, _tmp, survivor, duplicate = client
        res = c.post(
            "/api/admin/merge/preview",
            headers=_auth(),
            json={"survivor_id": survivor, "duplicate_id": duplicate},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["can_merge"] is True
        assert data["survivor"]["entity_id"] == survivor
        assert data["duplicate"]["entity_id"] == duplicate
        assert "moved_aliases" in data

    def test_entities_search(self, client):
        c, _tmp, survivor, _d = client
        res = c.get("/api/admin/entities/search?q=Org", headers=_auth())
        assert res.status_code == 200
        data = res.json()
        assert data["total"] >= 1
        ids = [item["entity_id"] for item in data["items"]]
        assert survivor in ids

    def test_review_resolve(self, client):
        c, tmp, _s, _d = client
        review = make_event(
            "ResolutionReviewQueued",
            {
                "reference_name": "Duplicate vessel name",
                "entity_type": "Platform",
                "external_source": "openwaters-vessel-key",
                "external_id": "574001234:source-key",
                "reason": "name similarity",
            },
        )
        EventLog(tmp / "production.jsonl").append(review)
        res = c.post(
            "/api/admin/review/resolve",
            headers=_auth(),
            json={
                "event_id": review.event_id,
                "action": "dismiss",
                "reason": "duplicate dismissed",
                "actor": "tester",
            },
        )
        assert res.status_code == 200
        assert res.json()["status"] == "resolved"
        assert c.post("/api/admin/review", headers=_auth()).json()["count"] == 0

    def test_maintenance_cache_and_replay(self, client):
        c, _tmp, _s, _d = client
        res1 = c.post("/api/admin/maintenance/cache-clear", headers=_auth())
        assert res1.status_code == 200
        assert res1.json()["status"] == "ok"

        res2 = c.post("/api/admin/maintenance/replay", headers=_auth())
        assert res2.status_code == 200
        assert res2.json()["status"] == "replayed"

    def test_events_stream_uses_recent_event_index(self, client, monkeypatch):
        c, _tmp, _s, _d = client

        monkeypatch.setattr(
            EventLog,
            "iter_all",
            lambda _log: pytest.fail("unfiltered event stream must use the recent index"),
        )
        res = c.get("/api/admin/events/stream?limit=10", headers=_auth())
        assert res.status_code == 200
        data = res.json()
        assert "items" in data
        assert data["total"] >= 1

    def test_event_search_streams_newest_matches_and_stops_after_limit(self, client, monkeypatch):
        c, tmp, _s, _d = client
        log = EventLog(tmp / "production.jsonl")
        log.extend(
            make_event("EntityCreated", {"search_marker": marker})
            for marker in ("needle-old", "needle-middle", "needle-new")
        )
        monkeypatch.setattr(
            EventLog,
            "iter_all",
            lambda _log: pytest.fail("audit search must use the indexed recent-event stream"),
        )

        bounded = c.get(
            "/api/admin/events/stream?limit=2&event_type=EntityCreated&search=needle",
            headers=_auth(),
        )
        assert bounded.status_code == 200
        bounded_data = bounded.json()
        assert [item["payload"]["search_marker"] for item in bounded_data["items"]] == [
            "needle-new",
            "needle-middle",
        ]
        assert bounded_data["total"] is None
        assert bounded_data["has_more"] is True

        exact = c.get(
            "/api/admin/events/stream?limit=2&event_type=EntityCreated&search=needle-old",
            headers=_auth(),
        )
        exact_data = exact.json()
        assert exact_data["total"] == 1
        assert exact_data["has_more"] is False

    def test_event_search_has_a_bounded_scan_budget(self, client, monkeypatch):
        c, _tmp, _s, _d = client
        from foundry.console.api import admin

        scanned = 0
        event = make_event("EntityCreated", {"search_marker": "no-match"})

        def recent_events(_log, *, event_types=None, batch_size=500):
            nonlocal scanned
            for _ in range(admin.ADMIN_EVENT_SEARCH_SCAN_LIMIT + 5):
                scanned += 1
                yield event

        monkeypatch.setattr(EventLog, "iter_recent_events", recent_events)
        response = c.get("/api/admin/events/stream?search=missing", headers=_auth())

        assert response.status_code == 200
        data = response.json()
        assert scanned == admin.ADMIN_EVENT_SEARCH_SCAN_LIMIT + 1
        assert data["total"] is None
        assert data["has_more"] is False
        assert data["truncated"] is True
        assert data["scan_limit"] == admin.ADMIN_EVENT_SEARCH_SCAN_LIMIT
        assert data["items"] == []

    def test_geospatial_features_are_source_backed(self, client):
        c, tmp, survivor, duplicate = client
        observed_at = datetime.now(UTC) - timedelta(minutes=1)
        observed_text = observed_at.isoformat().replace("+00:00", "Z")
        log = EventLog(tmp / "production.jsonl")
        log.extend(
            [
                make_event(
                    "AssertionMade",
                    {
                        "assertion_id": "urn:assert:source-position",
                        "subject_id": survivor,
                        "subject_ref": None,
                        "predicate_iri": CORE_LOCATED_AT,
                        "object": {
                            "kind": "location",
                            "value": "urn:osint:crs84:16.000000:110.000000",
                        },
                        "valid_from": observed_text,
                        "valid_until": None,
                        "recorded_at": observed_text,
                        "source_ids": ["urn:source:opensky"],
                        "evidence": [
                            {
                                "source_id": "urn:source:opensky",
                                "locator": "record:1",
                                "reported_identity": {
                                    "country": "Thailand",
                                    "callsign": "THA123",
                                },
                            }
                        ],
                    },
                ),
                make_event(
                    "AssertionMade",
                    {
                        "assertion_id": "urn:assert:without-source",
                        "subject_id": duplicate,
                        "subject_ref": None,
                        "predicate_iri": CORE_LOCATED_AT,
                        "object": {
                            "kind": "location",
                            "value": "urn:osint:crs84:15.000000:111.000000",
                        },
                        "valid_from": observed_text,
                        "valid_until": None,
                        "recorded_at": observed_text,
                        "source_ids": [],
                        "evidence": [],
                    },
                ),
            ]
        )
        res = c.get("/api/admin/geospatial/features", headers=_auth())
        assert res.status_code == 200
        data = res.json()
        assert data["type"] == "FeatureCollection"
        assert len(data["features"]) == 1
        feature = data["features"][0]
        assert feature["geometry"]["coordinates"] == [110.0, 16.0]
        assert feature["properties"]["source_ids"] == ["urn:source:opensky"]
        assert feature["properties"]["observed_at"] == observed_text
        assert feature["properties"]["entity_id"] == survivor
        assert feature["properties"]["identity_reports"] == [
            {
                "country": "Thailand",
                "callsign": "THA123",
                "source_id": "urn:source:opensky",
            }
        ]
        bounded = c.get(
            "/api/admin/geospatial/features?west=109&south=15&east=111&north=17",
            headers=_auth(),
        )
        assert bounded.status_code == 200
        assert bounded.json()["total"] == 1
        assert len(bounded.json()["features"]) == 1

        outside = c.get(
            "/api/admin/geospatial/features?west=109&south=17&east=111&north=20",
            headers=_auth(),
        )
        assert outside.status_code == 200
        assert outside.json()["total"] == 0

        incomplete_bounds = c.get("/api/admin/geospatial/features?west=109", headers=_auth())
        assert incomplete_bounds.status_code == 400

    def test_geospatial_identity_lookup_uses_exact_aircraft_identifier(self, client, monkeypatch):
        from foundry.console.api import admin
        from foundry.merge import rebuild_identity

        c, tmp, _survivor, _duplicate = client
        log_path = tmp / "production.jsonl"
        log = EventLog(log_path)
        pipeline = IngestionPipeline(
            identity=rebuild_identity(log),
            log=log,
            ontology_path=CORE_ONTOLOGY,
            shapes_path=SHAPES_FILE,
        )
        entity = pipeline.ingest_entity(
            name="Aircraft 88044d",
            entity_type="Platform",
            source_id="aircraft-position",
            record_id="88044d",
            external_source="icao24",
            external_id="88044d",
        )
        assert entity.accepted
        calls = []

        def lookup(namespace, external_id):
            calls.append((namespace, external_id))
            return {
                "kind": "aircraft",
                "display_name": "HS-ABM",
                "registration": "HS-ABM",
                "country": "Thailand",
                "source": {"id": "adsbdb"},
            }

        monkeypatch.setattr(admin, "cached_target_identity", lookup)
        response = c.get(
            "/api/admin/geospatial/identity",
            params={"entity_id": entity.canonical_id},
            headers=_auth(),
        )

        assert response.status_code == 200
        assert response.json()["identity"]["registration"] == "HS-ABM"
        assert calls == [("icao24", "88044d")]

    def test_geospatial_identity_lookup_resolves_openwaters_vessel_key(self, client, monkeypatch):
        from foundry.console.api import admin
        from foundry.merge import rebuild_identity

        c, tmp, _survivor, _duplicate = client
        log_path = tmp / "production.jsonl"
        log = EventLog(log_path)
        pipeline = IngestionPipeline(
            identity=rebuild_identity(log),
            log=log,
            ontology_path=CORE_ONTOLOGY,
            shapes_path=SHAPES_FILE,
        )
        entity = pipeline.ingest_entity(
            name="Vessel 574001234",
            entity_type="Platform",
            source_id="openwaters-vessels-vn-scs",
            record_id="574001234:imo-9876543",
            external_source="openwaters-vessel-key",
            external_id="574001234:imo-9876543",
        )
        assert entity.accepted
        calls = []

        def lookup(namespace, external_id):
            calls.append((namespace, external_id))
            return {
                "kind": "vessel",
                "display_name": "NAM THINH 26",
                "name": "NAM THINH 26",
                "country_code": "VN",
                "source": {"id": "openwaters-ais"},
            }

        monkeypatch.setattr(admin, "cached_target_identity", lookup)
        response = c.get(
            "/api/admin/geospatial/identity",
            params={"entity_id": entity.canonical_id},
            headers=_auth(),
        )

        assert response.status_code == 200
        assert response.json()["identity"]["name"] == "NAM THINH 26"
        assert calls == [("openwaters-vessel-key", "574001234:imo-9876543")]

    def test_graph_3d(self, client):
        c, _tmp, _s, _d = client
        res = c.get("/api/admin/graph/3d", headers=_auth())
        assert res.status_code == 200
        data = res.json()
        assert "nodes" in data
        assert "links" in data
        assert len(data["nodes"]) >= 20
        assert len(data["links"]) >= 20
        assert not any(node["name"] == "Patrol Vessel Alpha" for node in data["nodes"])
        assert all(node["id"].startswith(("http://", "https://")) for node in data["nodes"])

    def test_shacl_run(self, client):
        c, _tmp, _s, _d = client
        res = c.get("/api/admin/shacl/run", headers=_auth())
        assert res.status_code == 200
        data = res.json()
        assert "conforms" in data
        assert "violations" in data

    def test_cq_run(self, client):
        c, _tmp, _s, _d = client
        res = c.get("/api/admin/cq/run", headers=_auth())
        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 51
        assert "questions" in data

    def test_analytics_timeseries(self, client):
        c, _tmp, _s, _d = client
        res = c.get("/api/admin/analytics/timeseries", headers=_auth())
        assert res.status_code == 200
        data = res.json()
        assert data["total_events"] >= 2
        assert "by_type" in data
        assert "timeline" in data
        assert "entity_types" in data
        assert "geospatial_summary" in data

    def test_geospatial_heatmap(self, client):
        c, _tmp, _s, _d = client
        res = c.get("/api/admin/geospatial/heatmap", headers=_auth())
        assert res.status_code == 200
        data = res.json()
        assert "points" in data
        assert "count" in data
        assert isinstance(data["points"], list)

    def test_entities_export_json_and_geojson(self, client):
        c, _tmp, _s, _d = client
        res_json = c.get("/api/admin/entities/export?format=json", headers=_auth())
        assert res_json.status_code == 200
        assert res_json.json()["format"] == "json"
        assert res_json.json()["total"] >= 2

        res_geo = c.get("/api/admin/entities/export?format=geojson", headers=_auth())
        assert res_geo.status_code == 200
        assert res_geo.json()["type"] == "FeatureCollection"
