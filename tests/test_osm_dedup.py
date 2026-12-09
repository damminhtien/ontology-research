"""Tests for deterministic OSM semantic-deduplication rules."""

from __future__ import annotations

from foundry.osm_dedup import (
    AUTO_LINK_THRESHOLD,
    OSMFeature,
    candidate_pairs,
    canonical_location_id,
    cluster_auto_links,
    normalize_name,
    score_pair,
)
from tools import dedup_osm_entities


def _feature(osm_type: str, osm_id: int, **tags: str) -> OSMFeature:
    return OSMFeature(
        feature_iri=f"https://www.openstreetmap.org/{osm_type}/{osm_id}",
        osm_type=osm_type,
        osm_id=osm_id,
        tags=tags,
        longitude=105.85,
        latitude=21.02,
    )


def test_normalize_name_is_case_and_punctuation_insensitive() -> None:
    assert normalize_name("  Cảng—Hải Phòng  ") == "cảng hải phòng"


def test_exact_wikidata_is_authoritative() -> None:
    left = _feature("N", 1, name="Example Port", wikidata="Q123", amenity="harbour")
    right = _feature("W", 2, name="Different label", wikidata="q123", amenity="harbour")

    decision = score_pair(left, right)

    assert decision.auto_link is True
    assert decision.score == 1.0
    assert decision.method == "authoritative_identifier"


def test_conflicting_identifiers_are_blocked() -> None:
    left = _feature("N", 1, name="Example Port", wikidata="Q123")
    right = _feature("N", 2, name="Example Port", wikidata="Q456")

    decision = score_pair(left, right)

    assert decision.auto_link is False
    assert decision.conflicts == ("wikidata values differ",)


def test_name_and_proximity_alone_never_auto_link() -> None:
    left = _feature("N", 1, name="Example Port", amenity="harbour")
    right = _feature("W", 2, name="Example Port", amenity="harbour")

    decision = score_pair(left, right)

    assert decision.score < AUTO_LINK_THRESHOLD
    assert decision.auto_link is False
    assert decision.method == "review"


def test_independent_signals_reach_the_auto_link_threshold() -> None:
    common = {
        "name": "Example Port",
        "amenity": "harbour",
        "website": "https://example.test/port/",
        "addr:housenumber": "1",
        "addr:street": "Harbour Road",
        "addr:city": "Example",
        "addr:postcode": "10000",
    }
    left = _feature("N", 1, **common)
    right = _feature("W", 2, **common)

    decision = score_pair(left, right)

    assert decision.score == 1.0
    assert decision.auto_link is True
    assert set(decision.signals) == {"name", "type", "contact_or_ref", "address", "geometry"}


def test_candidate_blocking_deduplicates_pairs_and_reports_large_blocks() -> None:
    features = [
        _feature("N", 1, name="Same name"),
        _feature("W", 2, name="Same name"),
        _feature("R", 3, name="Same name"),
    ]

    pairs, stats = candidate_pairs(features, max_block_size=2)

    assert pairs == ()
    assert stats["oversized_blocks"] >= 1
    assert stats["omitted_pairs"] >= 3


def test_auto_components_and_canonical_id_are_deterministic() -> None:
    left = _feature("N", 1, name="Example", wikidata="Q123")
    right = _feature("W", 2, name="Example", wikidata="Q123")
    decision = score_pair(left, right)

    components = cluster_auto_links(
        {left.source_key: left, right.source_key: right},
        [(left, right, decision)],
    )

    assert components == ((left, right),)
    assert canonical_location_id(components[0]) == canonical_location_id((right, left))


def test_authoritative_components_merge_without_pair_decisions() -> None:
    left = _feature("N", 1, name="Example", wikidata="Q123")
    right = _feature("W", 2, name="Example", wikidata="Q123")

    components = dedup_osm_entities._merge_components(((left, right), (right, left)))
    entity_rows, link_rows = dedup_osm_entities._component_rows(components, [], "sample")

    assert components == ((left, right),)
    assert len(entity_rows) == 1
    assert entity_rows[0][3:5] == ("wikidata", "q123")
    assert len(link_rows) == 2
