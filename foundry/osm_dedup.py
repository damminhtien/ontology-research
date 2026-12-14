"""Deterministic identity rules for named OpenStreetMap features.

The OSM import is source-faithful: a node, way, or relation remains a source
record.  This module only decides when source records can share a derived
canonical location projection.  It deliberately keeps the decision pure so
the database runner and small test fixtures use exactly the same rules.
"""

from __future__ import annotations

import difflib
import hashlib
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

ALGORITHM_VERSION = "osm-geo-dedup-v1"
AUTO_LINK_THRESHOLD = 0.95
MAX_BLOCK_SIZE = 200
GRID_SIZE_DEGREES = 0.01

_KNOWN_CATEGORY_KEYS = (
    "place",
    "amenity",
    "tourism",
    "shop",
    "office",
    "man_made",
    "aeroway",
    "railway",
    "harbour",
    "landuse",
)
_ADDRESS_KEYS = ("addr:housenumber", "addr:street", "addr:city", "addr:postcode")
_SPACE_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class OSMFeature:
    """Small source-feature record used by the pure deduplication rules."""

    feature_iri: str
    osm_type: str
    osm_id: int
    tags: Mapping[str, Any]
    longitude: float | None = None
    latitude: float | None = None

    def __post_init__(self) -> None:
        """Validate the stable OSM source key."""
        if self.osm_type not in {"N", "W", "R"}:
            raise ValueError(f"unsupported OSM type: {self.osm_type!r}")
        if not self.feature_iri.strip():
            raise ValueError("feature_iri must be non-empty")
        if self.osm_id <= 0:
            raise ValueError("osm_id must be positive")

    @property
    def source_key(self) -> str:
        """Return the stable type/ID key used for ordering and provenance."""
        return f"{self.osm_type}:{self.osm_id}"


@dataclass(frozen=True, slots=True)
class PairDecision:
    """Explain one candidate pair's score and automatic-link decision."""

    score: float
    method: str
    auto_link: bool
    signals: Mapping[str, float]
    conflicts: tuple[str, ...] = ()

    def evidence(self) -> dict[str, Any]:
        """Serialize the decision into JSON-compatible evidence."""
        return {
            "algorithm_version": ALGORITHM_VERSION,
            "score": self.score,
            "method": self.method,
            "signals": dict(self.signals),
            "conflicts": list(self.conflicts),
        }


def normalize_text(value: str | None) -> str:
    """Normalize human text for deterministic comparison and blocking."""
    if not value:
        return ""
    normalized = unicodedata.normalize("NFKC", str(value)).casefold()
    normalized = _NON_WORD_RE.sub(" ", normalized)
    return _SPACE_RE.sub(" ", normalized).strip()


def normalize_name(value: str | None) -> str:
    """Normalize an OSM name while preserving word boundaries."""
    return normalize_text(value)


def _tag_text(tags: Mapping[str, Any], key: str) -> str:
    value = tags.get(key)
    return str(value).strip() if isinstance(value, str) else ""


def _normalized_tag(tags: Mapping[str, Any], key: str) -> str:
    return normalize_text(_tag_text(tags, key))


def _normalize_url(value: str) -> str:
    normalized = value.strip().casefold()
    normalized = re.sub(r"^https?://", "", normalized)
    return normalized.rstrip("/")


def _normalize_phone(value: str) -> str:
    return re.sub(r"\D+", "", value)


def _wikidata(tags: Mapping[str, Any]) -> str:
    return _normalized_tag(tags, "wikidata")


def _ref_values(tags: Mapping[str, Any]) -> dict[str, str]:
    return {
        key.casefold(): normalize_text(str(value))
        for key, value in tags.items()
        if isinstance(key, str)
        and key.casefold().startswith("ref:")
        and isinstance(value, str)
        and normalize_text(value)
    }


def _category(tags: Mapping[str, Any]) -> str:
    for key in _KNOWN_CATEGORY_KEYS:
        value = _normalized_tag(tags, key)
        if value:
            return f"{key}={value}"
    return ""


def _category_compatibility(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    left_category = _category(left)
    right_category = _category(right)
    if left_category and left_category == right_category:
        return 1.0
    if (
        left_category
        and right_category
        and left_category.split("=", 1)[0] == right_category.split("=", 1)[0]
    ):
        return 0.75
    if not left_category or not right_category:
        return 0.5
    return 0.0


def _contact_match(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    if _wikidata(left) and _wikidata(left) == _wikidata(right):
        return 1.0
    for key in ("website", "contact:website"):
        left_value = _normalize_url(_tag_text(left, key))
        right_value = _normalize_url(_tag_text(right, key))
        if left_value and left_value == right_value:
            return 1.0
    for key in ("phone", "contact:phone"):
        left_value = _normalize_phone(_tag_text(left, key))
        right_value = _normalize_phone(_tag_text(right, key))
        if left_value and left_value == right_value:
            return 1.0
    left_refs = _ref_values(left)
    right_refs = _ref_values(right)
    if any(value and value == right_refs.get(key) for key, value in left_refs.items()):
        return 1.0
    return 0.0


def _address_match(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    left_address = tuple(_normalized_tag(left, key) for key in _ADDRESS_KEYS)
    right_address = tuple(_normalized_tag(right, key) for key in _ADDRESS_KEYS)
    if any(left_address) and left_address == right_address:
        return 1.0
    return 0.0


def _geometry_similarity(left: OSMFeature, right: OSMFeature) -> float:
    """Return a bounded centroid-distance similarity in the [0, 1] range."""
    if None in (left.longitude, left.latitude, right.longitude, right.latitude):
        return 0.0
    radius = 6_371_008.8
    left_lat = math.radians(left.latitude)
    right_lat = math.radians(right.latitude)
    delta_lat = math.radians(right.latitude - left.latitude)
    delta_lon = math.radians(right.longitude - left.longitude)
    haversine = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(left_lat) * math.cos(right_lat) * math.sin(delta_lon / 2) ** 2
    )
    distance = 2 * radius * math.asin(math.sqrt(min(1.0, haversine)))
    if distance <= 25:
        return 1.0
    if distance >= 500:
        return 0.0
    return round((500 - distance) / 475, 6)


def _name_similarity(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    left_name = normalize_name(_tag_text(left, "name"))
    right_name = normalize_name(_tag_text(right, "name"))
    if not left_name or not right_name:
        return 0.0
    if left_name == right_name:
        return 1.0
    return round(difflib.SequenceMatcher(None, left_name, right_name).ratio(), 6)


def _identifier_conflicts(left: Mapping[str, Any], right: Mapping[str, Any]) -> tuple[str, ...]:
    conflicts: list[str] = []
    left_wikidata = _wikidata(left)
    right_wikidata = _wikidata(right)
    if left_wikidata and right_wikidata and left_wikidata != right_wikidata:
        conflicts.append("wikidata values differ")
    left_refs = _ref_values(left)
    right_refs = _ref_values(right)
    for key in sorted(left_refs.keys() & right_refs.keys()):
        if left_refs[key] != right_refs[key]:
            conflicts.append(f"{key} values differ")
    return tuple(conflicts)


def score_pair(left: OSMFeature, right: OSMFeature) -> PairDecision:
    """Score one OSM feature pair using the versioned deterministic policy."""
    if left.source_key == right.source_key:
        raise ValueError("cannot score an OSM feature against itself")

    conflicts = _identifier_conflicts(left.tags, right.tags)
    left_wikidata = _wikidata(left.tags)
    right_wikidata = _wikidata(right.tags)
    if left_wikidata and left_wikidata == right_wikidata:
        return PairDecision(
            score=1.0,
            method="authoritative_identifier",
            auto_link=not conflicts,
            signals={"wikidata": 1.0},
            conflicts=conflicts,
        )

    signals = {
        "name": _name_similarity(left.tags, right.tags),
        "type": _category_compatibility(left.tags, right.tags),
        "contact_or_ref": _contact_match(left.tags, right.tags),
        "address": _address_match(left.tags, right.tags),
        "geometry": _geometry_similarity(left, right),
    }
    score = round(
        0.35 * signals["name"]
        + 0.20 * signals["type"]
        + 0.20 * signals["contact_or_ref"]
        + 0.15 * signals["address"]
        + 0.10 * signals["geometry"],
        6,
    )
    independent_signals = sum(value > 0 for value in signals.values())
    auto_link = not conflicts and score >= AUTO_LINK_THRESHOLD and independent_signals >= 3
    return PairDecision(
        score=score,
        method="heuristic_score" if auto_link else "review",
        auto_link=auto_link,
        signals=signals,
        conflicts=conflicts,
    )


def _cell(feature: OSMFeature) -> tuple[int, int] | None:
    if feature.longitude is None or feature.latitude is None:
        return None
    return (
        math.floor(feature.longitude / GRID_SIZE_DEGREES),
        math.floor(feature.latitude / GRID_SIZE_DEGREES),
    )


def _block_keys(feature: OSMFeature) -> tuple[str, ...]:
    keys: set[str] = set()
    name = normalize_name(_tag_text(feature.tags, "name"))
    cell = _cell(feature)
    if name:
        if cell is None:
            keys.add(f"name:{name}")
        else:
            for x_delta in (-1, 0, 1):
                for y_delta in (-1, 0, 1):
                    keys.add(f"name:{name}:{cell[0] + x_delta}:{cell[1] + y_delta}")
    wikidata = _wikidata(feature.tags)
    if wikidata:
        keys.add(f"wikidata:{wikidata}")
    for key, value in _ref_values(feature.tags).items():
        keys.add(f"ref:{key}:{value}")
    for key in ("website", "contact:website"):
        value = _normalize_url(_tag_text(feature.tags, key))
        if value:
            keys.add(f"website:{value}")
    for key in ("phone", "contact:phone"):
        value = _normalize_phone(_tag_text(feature.tags, key))
        if value:
            keys.add(f"phone:{value}")
    address = tuple(_normalized_tag(feature.tags, key) for key in _ADDRESS_KEYS)
    if any(address):
        keys.add("address:" + "|".join(address))
    return tuple(sorted(keys))


def candidate_pairs(
    features: Iterable[OSMFeature], *, max_block_size: int = MAX_BLOCK_SIZE
) -> tuple[tuple[tuple[OSMFeature, OSMFeature], ...], dict[str, int]]:
    """Generate bounded candidate pairs and blocking statistics."""
    if max_block_size < 2:
        raise ValueError("max_block_size must be at least 2")
    feature_list = tuple(features)
    blocks: dict[str, list[OSMFeature]] = {}
    for feature in feature_list:
        for block_key in _block_keys(feature):
            blocks.setdefault(block_key, []).append(feature)

    pairs: dict[tuple[str, str], tuple[OSMFeature, OSMFeature]] = {}
    oversized_blocks = 0
    omitted_pairs = 0
    for block in blocks.values():
        if len(block) > max_block_size:
            oversized_blocks += 1
            omitted_pairs += len(block) * (len(block) - 1) // 2
            continue
        ordered = sorted(block, key=lambda feature: feature.source_key)
        for index, left in enumerate(ordered):
            for right in ordered[index + 1 :]:
                key = tuple(sorted((left.source_key, right.source_key)))
                pairs[key] = (left, right)
    return tuple(pairs.values()), {
        "feature_count": len({feature.source_key for feature in feature_list}),
        "block_count": len(blocks),
        "oversized_blocks": oversized_blocks,
        "omitted_pairs": omitted_pairs,
        "candidate_pairs": len(pairs),
    }


class _UnionFind:
    """Small union-find implementation for accepted pair edges."""

    def __init__(self, keys: Iterable[str]) -> None:
        self.parent = {key: key for key in keys}
        self.members = {key: {key} for key in self.parent}

    def find(self, key: str) -> str:
        parent = self.parent[key]
        if parent != key:
            self.parent[key] = self.find(parent)
        return self.parent[key]

    def union(self, left: str, right: str) -> None:
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root == right_root:
            return
        if len(self.members[left_root]) < len(self.members[right_root]):
            left_root, right_root = right_root, left_root
        self.parent[right_root] = left_root
        self.members[left_root].update(self.members.pop(right_root))

    def component_keys(self, key: str) -> set[str]:
        """Return the members of the component containing ``key``."""
        return self.members[self.find(key)]


def _component_has_identifier_conflict(
    members: Iterable[OSMFeature], left: OSMFeature, right: OSMFeature
) -> bool:
    identifiers = {_wikidata(member.tags) for member in members if _wikidata(member.tags)}
    identifiers.update(value for value in (_wikidata(left.tags), _wikidata(right.tags)) if value)
    return len(identifiers) > 1


def cluster_auto_links(
    features: Mapping[str, OSMFeature],
    decisions: Iterable[tuple[OSMFeature, OSMFeature, PairDecision]],
) -> tuple[tuple[OSMFeature, ...], ...]:
    """Return deterministic connected components of accepted pair decisions."""
    union_find = _UnionFind(features)
    for left, right, decision in decisions:
        if not decision.auto_link:
            continue
        member_keys = union_find.component_keys(left.source_key) | union_find.component_keys(
            right.source_key
        )
        current_members = [features[key] for key in member_keys]
        if _component_has_identifier_conflict(current_members, left, right):
            continue
        union_find.union(left.source_key, right.source_key)

    components: dict[str, list[OSMFeature]] = {}
    for feature in features.values():
        components.setdefault(union_find.find(feature.source_key), []).append(feature)
    return tuple(
        tuple(sorted(members, key=lambda feature: feature.source_key))
        for members in sorted(components.values(), key=lambda members: members[0].source_key)
        if len(members) > 1
    )


def canonical_location_id(members: Iterable[OSMFeature]) -> str:
    """Return a deterministic canonical Location IRI for one component."""
    ordered = tuple(sorted(members, key=lambda feature: feature.source_key))
    wikidata = sorted({_wikidata(feature.tags) for feature in ordered if _wikidata(feature.tags)})
    identity_key = f"wikidata:{wikidata[0]}" if wikidata else f"anchor:{ordered[0].source_key}"
    digest = hashlib.sha256(f"{ALGORITHM_VERSION}\0{identity_key}".encode()).hexdigest()[:32]
    return f"urn:world:location:osm:{digest}"


def display_name(members: Iterable[OSMFeature]) -> str:
    """Choose a stable display name from one component."""
    names = [
        _tag_text(feature.tags, "name") for feature in members if _tag_text(feature.tags, "name")
    ]
    return min(names, key=lambda value: (-len(normalize_name(value)), normalize_name(value)))


def identity_value(members: Iterable[OSMFeature]) -> tuple[str | None, str | None]:
    """Return a shared authoritative identifier when one exists."""
    values = sorted({_wikidata(feature.tags) for feature in members if _wikidata(feature.tags)})
    return ("wikidata", values[0]) if values else (None, None)
