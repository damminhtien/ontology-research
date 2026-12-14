"""Contracts for the local case-study reader and its editorial references."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from foundry.console.api.case_studies import FILES
from foundry.console.app import app


@pytest.fixture
def client():
    return TestClient(app)


def test_only_registered_graphs_are_readable(client):
    cases = client.get("/api/case-studies").json()
    assert [case["id"] for case in cases] == list(FILES)
    assert [case["id"] for case in cases if case["simulated"]] == ["ts-17"]
    for suffix in ("", "/rdf"):
        assert client.get(f"/api/case-studies/README.md{suffix}").status_code == 404
    assert client.post("/api/case-studies/ts-17").status_code == 405


@pytest.mark.parametrize(
    ("key", "sources", "observations", "reviews", "events", "extra"),
    [
        ("scarborough-2024", 14, 12, 5, 7, 2),
        ("quang-nam-2023", 10, 22, 4, 8, 2),
        ("ts-17", 10, 14, 3, 7, 0),
    ],
)
def test_stories_join_to_one_graph(client, key, sources, observations, reviews, events, extra):
    url = f"/api/case-studies/{key}"
    response = client.get(url)
    assert response.status_code == 200
    case = response.json()
    records = case["records"]
    assert len(case["timeline"]) == events
    assert len(case["sources"]) == sources
    assert len(case["reviews"]) == reviews
    assert sum(r["kind"] == "observation" for r in records.values()) == observations
    assert {r["source"] for r in records.values()} == case["sources"].keys()
    assert {k for item in case["timeline"] for k in item["records"]} == records.keys()
    assert all(
        r["records"] and set(r["records"]) <= records.keys() for r in case["reviews"].values()
    )
    readings = {s["reading"]["url"] for s in case["timeline"] if "reading" in s}
    assert len(readings) == extra
    assert readings.isdisjoint(r["url"] for r in records.values())
    assert case["focus"] in case["entities"]
    for edge in case["edges"]:
        assert {edge["from"], edge["to"]} <= case["entities"].keys()
    for entity in case["entities"].values():
        assert set(entity["sources"]) <= case["sources"].keys()
    for record in records.values():
        assert set(record["entities"]) <= case["entities"].keys()
        assert bool(record["url"]) != case["simulated"]
    download = client.get(url + "/rdf")
    assert download.headers["content-type"].startswith("text/turtle")
    assert download.content == FILES[key].read_bytes()


def test_distinct_speakers_dates_and_documents(client):
    case = client.get("/api/case-studies/scarborough-2024").json()
    records = case["records"]
    assert records["initial"]["source"] == records["denial"]["source"]
    assert records["initial"]["origin"] != records["denial"]["origin"]
    assert records["denial"]["values"]["expulsionClaim"] == "false"
    assert records["image"]["date"] == "2024-02-22"
    assert records["image"]["time"].startswith("2024-02-26")
    assert case["tables"][0]["rows"][1][1:] == [44, 44900, 2]
    case = client.get("/api/case-studies/quang-nam-2023").json()
    assert len({r["url"] for r in case["records"].values()}) == 11
    pairs, hosts = case["tables"]
    assert sum(row[3] for row in pairs["rows"]) == sum(row[1] for row in hosts["rows"]) == 78


def test_replay_separates_receipt_arrival_from_approval(client):
    case = client.get("/api/case-studies/ts-17").json()
    first, pending, final = case["tables"]
    assert [table["clock"] for table in case["tables"]] == ["10:00", "13:40", "14:05"]
    assert {c["code"] for c in first["candidates"]} == {"BM-02", "LH-02"}
    assert first["rows"][1][1:] == ["", "", 160, "unmatched"]
    assert pending["rows"][1][1:] == ["PL/09", "LH-02", 160, "review_required"]
    assert final["rows"][1][1:] == ["PL/09", "LH-02", 160, "corroborated"]
    assert case["records"]["inB"]["recorded"] == pending["cutoff"]
    assert case["reviews"]["reviewB"]["recorded"] == final["cutoff"]
    assert [e["from"] for e in case["edges"] if e.get("recorded") == final["cutoff"]] == ["lh02"]
    receipt, approval = case["timeline"][-2:]
    assert receipt["at"] == pending["cutoff"]
    assert approval["at"] == final["cutoff"]
    assert {"record": "inB", "entity": "lh02", "relation": "recipientCode"} in receipt["frame"][
        "links"
    ]
    assert {"record": "call", "entity": "bm02", "relation": "enteredCode"} in receipt["frame"][
        "links"
    ]
    assert not any(e["relation"] == "participatesIn" for e in receipt["frame"]["relations"])
    assert any(
        e["relation"] == "participatesIn" and e["from"] == "lh02" and e["to"] == "handoverB"
        for e in approval["frame"]["relations"]
    )


@pytest.mark.parametrize("key", FILES)
def test_every_replay_step_has_a_place_and_scoped_evidence(client, key):
    index = client.get("/api/case-studies").json()
    case = client.get(f"/api/case-studies/{key}").json()
    assert case["anchor"] == next(item["anchor"] for item in index if item["id"] == key)
    assert case["anchor"] in case["places"].values()
    for place in case["places"].values():
        lon, lat = place["coordinates"]
        assert -180 <= lon <= 180 and -90 <= lat <= 90
        assert place["name"] and place["note"]
        assert (place["precision"] == "simulation") == case["simulated"]
        if not case["simulated"]:
            assert place.get("source") in case["sources"] or place["url"].startswith("https://")

    times = [s["at"] for s in case["timeline"]]
    assert times == sorted(set(times))
    for step in case["timeline"]:
        at = datetime.fromisoformat(step["at"])
        assert len(step["at"]) == 10 or at.tzinfo
        assert step["places"] and set(step["places"]) <= case["places"].keys()
        assert set(step["related"]) <= case["entities"].keys()
        frame = step["frame"]
        assert frame["timing"].keys() == set(step["records"])
        assert {link["record"] for link in frame["links"]} == set(step["records"])
        subjects = {link["entity"] for link in frame["links"]}
        assert subjects <= case["entities"].keys()
        if case["simulated"]:
            assert set(frame["timing"].values()) == {"available"}
        for edge in frame["relations"]:
            assert edge in case["edges"]
            assert {edge["from"], edge["to"]} <= subjects.union(step["related"])
            if "recorded" in edge:
                assert datetime.fromisoformat(edge["recorded"]) <= at


def test_publication_cutoffs_use_the_cited_document_and_preserve_uncertainty(client):
    scar = client.get("/api/case-studies/scarborough-2024").json()["timeline"]
    assert scar[1]["frame"]["timing"] == {"buoys": "later", "image": "later"}
    assert scar[3]["frame"]["timing"] == {
        "initial": "available",
        "denial": "available",
        "log": "unknown",
    }
    assert scar[-1]["frame"]["timing"]["image"] == "available"
    rescue = client.get("/api/case-studies/quang-nam-2023").json()
    assert rescue["timeline"][3]["places"] == ["wreck1", "wreck2"]
    assert rescue["timeline"][5]["frame"]["timing"] == {
        "firstPickup": "available",
        "interim": "later",
    }
