"""Tests for the 10 Semantic Data Management Platform endpoints."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from foundry.console.api import admin
from foundry.console.api import platform as platform_api
from foundry.console.app import app
from foundry.events import EventLog, make_event


@pytest.fixture()
def platform_client(tmp_path, monkeypatch):
    log_path = tmp_path / "production.jsonl"
    log = EventLog(log_path)
    e1 = "urn:world:entity:" + "a" * 32
    e2 = "urn:world:entity:" + "b" * 32
    log.extend(
        [
            make_event(
                "EntityCreated",
                {"entity_id": e1, "entity_type": "Platform", "name": "Vessel Alpha"},
            ),
            make_event(
                "EntityCreated",
                {"entity_id": e2, "entity_type": "Platform", "name": "Vessel Alpha"},
            ),
        ]
    )
    monkeypatch.setenv("FOUNDRY_ADMIN_LOG", log_path.as_posix())
    monkeypatch.setenv("FOUNDRY_CONSOLE_TOKEN", "secret-token")
    monkeypatch.setattr(admin, "DEFAULT_LOG", log_path)
    return TestClient(app), e1, e2


def _auth():
    return {"Authorization": "Bearer secret-token"}


def test_catalog_and_quality(platform_client):
    c, _e1, _e2 = platform_client
    cat = c.get("/api/platform/catalog")
    assert cat.status_code == 200
    assert len(cat.json()["datasets"]) == 3
    assert cat.json()["datasets"][2]["bytes"] is None
    assert cat.json()["sources_scope"]["kind"] == "geospatial_first_page"

    qual = c.get("/api/platform/quality")
    assert qual.status_code == 200
    assert len(qual.json()["metrics"]) == 6


def test_graph_explore_and_lineage(platform_client):
    c, e1, _e2 = platform_client
    g = c.get("/api/platform/graph/explore")
    assert g.status_code == 200
    assert "nodes" in g.json() and "links" in g.json()

    lin = c.get(f"/api/platform/lineage/{e1}")
    assert lin.status_code == 200
    assert lin.json()["entity_id"] == e1


def test_lineage_redacts_events_outside_provenance_scope(platform_client, monkeypatch):
    c, e1, _e2 = platform_client
    private_source = "urn:source:lineage-private"
    allowed_source = "urn:source:lineage-allowed"
    EventLog(admin.DEFAULT_LOG).append(
        make_event(
            "AssertionMade",
            {
                "assertion_id": "urn:test:assertion:lineage-provenance",
                "subject_id": e1,
                "predicate_iri": "https://example.test/vocab/operatedBy",
                "object": {"kind": "literal", "value": "Example Operator"},
                "valid_from": "2026-11-01T00:00:00Z",
                "recorded_at": "2026-11-02T00:00:00Z",
                "source_ids": [private_source, allowed_source],
                "evidence": [
                    {
                        "source_id": private_source,
                        "locator": "https://private.example/report",
                        "span": {
                            "start": 0,
                            "end": 19,
                            "exact_text": "private source text",
                        },
                    },
                    {
                        "source_id": allowed_source,
                        "locator": "https://allowed.example/report",
                        "span": {
                            "start": 0,
                            "end": 22,
                            "exact_text": "authorized source text",
                        },
                    },
                ],
            },
        )
    )
    monkeypatch.setenv(
        "FOUNDRY_PROVENANCE_TOKENS",
        '{"lineage-reader": ["urn:source:lineage-allowed"]}',
    )

    anonymous = c.get(f"/api/platform/lineage/{e1}").json()
    scoped = c.get(
        f"/api/platform/lineage/{e1}",
        headers={"Authorization": "Bearer lineage-reader"},
    ).json()

    assert all(event["event_type"] != "AssertionMade" for event in anonymous["events"])
    visible = next(event for event in scoped["events"] if event["event_type"] == "AssertionMade")[
        "payload"
    ]
    assert visible["source_ids"] == [allowed_source]
    assert [item["source_id"] for item in visible["evidence"]] == [allowed_source]
    assert "private source text" not in str(visible)
    assert "private.example" not in str(visible)


def test_ontology_studio_draft_validation(platform_client):
    c, _e1, _e2 = platform_client
    res = c.get("/api/platform/studio/schema")
    assert res.status_code == 200
    assert len(res.json()["modules"]) >= 1

    valid = c.post(
        "/api/platform/studio/validate-draft",
        json={
            "turtle": (
                "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
                "@prefix ex: <http://example.org/> .\n"
                "ex:TestClass a owl:Class .\n"
            ),
            "validate_shacl": False,
        },
    )
    assert valid.status_code == 200
    assert valid.json()["syntax_valid"] is True


def test_resolution_compare_and_curation(platform_client):
    c, e1, e2 = platform_client
    cmp_res = c.get(
        f"/api/platform/resolution/compare?left={e1}&right={e2}",
        headers=_auth(),
    )
    assert cmp_res.status_code == 200
    assert cmp_res.json()["matching_evidence"]["same_entity_type"] is True

    cur = c.post(
        "/api/platform/curation/assert",
        headers=_auth(),
        json={
            "entity_name": "Curated Asset 01",
            "entity_type": "Platform",
            "predicate": "core:relatedTo",
            "object_value": "Cam Ranh",
            "source_id": "unit-test",
        },
    )
    assert cur.status_code == 200
    assert cur.json()["status"] == "curated"
    assert cur.json()["entity_id"].startswith("urn:world:entity:")
    recorded = list(EventLog(admin.DEFAULT_LOG).iter_all())
    assert recorded[-1].event_type == "EntityCreated"
    assert recorded[-1].payload["name"] == "Curated Asset 01"


def test_mapping_query_and_temporal(platform_client):
    c, _e1, _e2 = platform_client
    tpl = c.get("/api/platform/mapping/templates")
    assert tpl.status_code == 200
    assert len(tpl.json()["templates"]) >= 2

    dry = c.post(
        "/api/platform/mapping/dry-run",
        json={
            "target_class": "maritime:Vessel",
            "mappings": [{"source": "name", "property": "core:name"}],
            "sample_rows": [{"name": "CSB 8001"}],
        },
    )
    assert dry.status_code == 200
    assert dry.json()["valid"] is True

    qb = c.post("/api/platform/query/execute", json={"name_contains": "Vessel", "limit": 10})
    assert qb.status_code == 200
    assert "sparql_preview" in qb.json()

    tmp = c.get("/api/platform/temporal/as-of")
    assert tmp.status_code == 200
    assert "items" in tmp.json()


def test_temporal_snapshot_uses_full_log_and_assertion_subject_ids(platform_client):
    client, first_entity, second_entity = platform_client
    log = EventLog(admin.DEFAULT_LOG)
    log.extend(
        make_event(
            "AssertionMade",
            {
                "assertion_id": f"urn:test:assertion:{index}",
                "subject_id": first_entity,
                "predicate_iri": "https://example.test/vocab/relatedTo",
                "object": {"kind": "literal", "value": str(index)},
                "source_ids": ["urn:source:test"],
                "valid_from": "2026-12-01T00:00:00Z",
                "recorded_at": "2026-12-01T00:00:00Z",
            },
        )
        for index in range(301)
    )

    response = client.get("/api/platform/temporal/as-of")

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    entities = {item["entity_id"]: item for item in data["items"]}
    assert entities[first_entity]["name"] == "Vessel Alpha"
    assert entities[first_entity]["entity_type"] == "Platform"
    assert entities[first_entity]["event_type"] == "AssertionMade"
    assert entities[second_entity]["name"] == "Vessel Alpha"


def test_quality_geospatial_metrics_cover_all_pages(platform_client, monkeypatch):
    client, _first_entity, _second_entity = platform_client
    positions = [
        {"source_ids": ["urn:source:test"], "location_conflict": index == 0}
        for index in range(1999)
    ] + [
        {"source_ids": [], "location_conflict": True},
        {"source_ids": [], "location_conflict": False},
    ]

    class FakeIdentityStore:
        def entity_ids(self):
            return []

        def get(self, _entity_id):
            return None

    class FakeModel:
        checkpoint_sequence = None

        def stats(self):
            return {"assertions": 0}

        def quality_assertion_summary(self):
            return {"assertions": 100, "with_sources": 60, "linked_entity_ids": set()}

        def current_location(self, _entity_id):
            return None

        def geospatial_positions_page(self, *, limit, offset):
            page_items = positions[offset : offset + limit]
            return SimpleNamespace(
                items=page_items,
                total=len(positions),
                has_more=offset + len(page_items) < len(positions),
            )

    identity = SimpleNamespace(store=FakeIdentityStore())
    monkeypatch.setattr(platform_api, "_admin_identity", lambda _log: (identity, None))
    monkeypatch.setattr(platform_api, "_read_model", lambda: FakeModel())
    monkeypatch.setattr(platform_api, "_validation_graphs", lambda: (None, None, (), ()))
    monkeypatch.setattr(
        platform_api,
        "shacl_validate",
        lambda *_args, **_kwargs: (True, None, None),
    )
    monkeypatch.setattr(platform_api, "run_competency_queries", lambda: [])

    response = client.get("/api/platform/quality")

    assert response.status_code == 200
    data = response.json()
    metrics = {metric["key"]: metric for metric in data["metrics"]}
    assert data["summary"]["located_entities"] == 2001
    assert metrics["provenance"]["numerator"] == 60
    assert metrics["provenance"]["denominator"] == 100
    assert metrics["provenance"]["value"] == 0.6
    assert metrics["contradiction"]["numerator"] == 2
    assert metrics["contradiction"]["denominator"] == 2001
    assert metrics["completeness"]["value"] is None
    assert metrics["identity_resolution"]["value"] is None
    assert metrics["cq_pass_rate"]["value"] is None
    assert data["overall_conforms"] is None
    assert data["validation"]["fixtures"]["status"] == "passed"
    assert data["validation"]["production"]["status"] == "not_evaluated"


def test_quality_counts_unresolved_reviews_and_isolated_named_entity(platform_client, monkeypatch):
    client, e1, _e2 = platform_client
    log = EventLog(admin.DEFAULT_LOG)
    queued = [make_event("ResolutionReviewQueued", {"reason": "test"}) for _ in range(500)]
    resolved = [
        make_event("ResolutionReviewResolved", {"review_event_id": event.event_id})
        for event in queued[:300]
    ]
    log.extend([*queued, *resolved])
    monkeypatch.setattr(platform_api, "_validation_graphs", lambda: (None, None, (), ()))
    monkeypatch.setattr(platform_api, "shacl_validate", lambda *_a, **_kw: (True, None, None))
    monkeypatch.setattr(platform_api, "run_competency_queries", lambda: [])
    data = client.get("/api/platform/quality").json()
    assert data["issues"]["review_backlog"] == 200
    assert e1 in {item["entity_id"] for item in data["issues"]["isolated_entities"]}
    assert data["validation"]["production"]["status"] == "not_evaluated"


def test_quality_empty_assertion_provenance_is_not_evaluated(platform_client):
    client, _e1, _e2 = platform_client
    data = client.get("/api/platform/quality").json()
    metric = next(item for item in data["metrics"] if item["key"] == "provenance")
    assert metric["denominator"] == 0
    assert metric["value"] is None


def test_fixture_pass_does_not_hide_canonical_production_failure(platform_client, monkeypatch):
    client, _, _ = platform_client
    monkeypatch.setattr(platform_api, "_validation_graphs", lambda: (None, None, (), ()))
    monkeypatch.setattr(platform_api, "shacl_validate", lambda *_a, **_kw: (True, None, None))
    monkeypatch.setattr(platform_api, "run_competency_queries", lambda: [])
    monkeypatch.setattr(
        platform_api,
        "load_canonical_validation_status",
        lambda *_a: {"status": "failed", "violation_count": 1},
    )
    data = client.get("/api/platform/quality").json()
    assert data["validation"]["fixtures"]["status"] == "passed"
    assert data["validation"]["production"]["status"] == "failed"
    assert data["overall_conforms"] is False
