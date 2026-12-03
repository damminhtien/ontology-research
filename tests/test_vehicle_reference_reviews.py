"""Regression tests for independent reference and vessel adjudication."""

from __future__ import annotations

from datetime import date

import pytest

from tools.vehicle_reference_review import (
    _crosswalk_consensus,
    _vessel_truth,
    ais_group,
    lower_bound,
    score_vessels,
    select_crosswalks,
    valid_imo,
)


def test_crosswalk_sampling_is_seeded_and_keeps_census_strata():
    rows = [
        {"case_id": f"{group}-{i}", "stratum": group}
        for group, size in {
            "ais/all": 25,
            "icao/alias_candidate": 17,
            "icao/fuzzy_candidate": 400,
            "faa/fuzzy_candidate": 400,
        }.items()
        for i in range(size)
    ]
    sample, populations = select_crosswalks(rows)
    reversed_sample, _ = select_crosswalks(reversed(rows))
    assert sample == reversed_sample
    assert len(sample) == 642
    assert populations["faa/fuzzy_candidate"] == 400


def test_exact_finite_population_bound_and_census():
    assert lower_bound(25, 25, 24) == 24 / 25
    assert lower_bound(100, 50, 50) == pytest.approx(0.96)
    assert lower_bound(100, 50, 0) == 0


def test_review_requires_two_independent_votes_and_arbitrates_disagreement():
    vote = {
        "reviewer_id": "reviewer-a",
        "role": "reviewer",
        "decision": "correct",
        "relation": "equivalent",
        "reason": "matching definitions",
        "evidence": [
            {"side": "source", "url": "https://itu.int/table", "locator": "70", "version": "v6"},
            {
                "side": "target",
                "url": "https://wikidata.org/wiki/Q1",
                "locator": "Q1",
                "version": "1",
            },
        ],
    }
    assert _crosswalk_consensus("ais", [vote])[2] == "waiting_for_reviews"
    with pytest.raises(ValueError, match="only once"):
        _crosswalk_consensus("ais", [vote, vote])
    other = {**vote, "reviewer_id": "reviewer-b", "decision": "incorrect", "relation": "different"}
    assert _crosswalk_consensus("ais", [vote, other])[2] == "waiting_for_arbitration"
    arbiter = {**vote, "reviewer_id": "reviewer-c", "role": "arbitrator"}
    assert _crosswalk_consensus("ais", [vote, other, arbiter]) == (
        "correct",
        "equivalent",
        "arbitrated",
    )


def test_vessel_truth_requires_compatible_time_and_independent_identity():
    case = {"imo": "9074729", "observed_at": "2026-11-18T12:00:00Z", "names": ["Sample Ship"]}
    evidence = {
        "imo": case["imo"],
        "authority": "dnv",
        "url": "https://vesselregister.dnv.com/ship",
        "locator": "record",
        "version": "2026-12",
        "raw_type": "container ship",
        "recorded_on": "2026-12-01",
        "names": ["Sample Ship"],
    }
    assert _vessel_truth(case, [evidence]) == (None, "type_at_observation_unconfirmed")
    evidence.update(effective_from="2026-01-01", effective_to="2026-12-31")
    assert _vessel_truth(case, [evidence]) == ("cargo", "verified")
    evidence["names"] = ["Different Ship"]
    assert _vessel_truth(case, [evidence]) == (None, "identity_unconfirmed")
    assert date.fromisoformat(case["observed_at"][:10]).year == 2026


def test_vessel_accuracy_counts_unknown_prediction_as_incorrect():
    case = {
        "case_id": "1",
        "imo": "9074729",
        "observed_at": "2026-11-18T00:00:00Z",
        "names": ["Sample"],
        "identity_conflict": False,
        "prediction_status": "unresolved",
        "predicted_group": "unknown",
    }
    evidence = {
        "imo": case["imo"],
        "authority": "dnv",
        "url": "https://vesselregister.dnv.com/ship",
        "locator": "record",
        "version": "v1",
        "raw_type": "container ship",
        "recorded_on": "2026-11-18",
        "names": ["Sample"],
    }
    result = score_vessels([case], {"1": [evidence]})
    assert result["accuracy"] == 0
    assert result["confusion_matrix"]["cargo"]["unknown"] == 1
    assert result["status"] == "insufficient_evidence"
    assert valid_imo("9074729") == "9074729"
    assert valid_imo("9074728") is None
    assert ais_group("68") == "unknown"
