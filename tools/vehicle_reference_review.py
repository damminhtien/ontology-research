"""Sampling and scoring rules for Vehicle Reference adjudication."""

from __future__ import annotations

import hashlib
import math
import random
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date, timedelta
from urllib.parse import urlsplit

SEED = 42
SAMPLE_SIZE = 300
CROSSWALK_TARGET = 0.99
VESSEL_TARGET = 0.98
MIN_VERIFIED_VESSELS = 150
FAMILIES = {
    "urn:source:itu-r-m1371": "ais",
    "urn:source:faa-aircraft-reference": "faa",
    "urn:source:icao-doc8643-mirror-github": "icao",
}
STRATA = ("ais/all", "faa/fuzzy_candidate", "icao/alias_candidate", "icao/fuzzy_candidate")
VESSEL_GROUPS = ("cargo", "tanker", "passenger")
VESSEL_SOURCE_DOMAINS = {
    "emsa": ("emsa.europa.eu",),
    "dnv": ("dnv.com",),
    "lloyds_register": ("lr.org", "lrclassdirect.lr.org"),
}
CROSSWALK_SOURCE_DOMAINS = {
    "ais": ("itu.int",),
    "faa": ("faa.gov",),
    "icao": ("icao.int",),
}
# Official THETIS-MRV categories and exact, unambiguous registry labels.
VESSEL_TYPES = {
    "cargo": (
        "bulk carrier",
        "container ship",
        "general cargo ship",
        "general cargo",
        "refrigerated cargo carrier",
        "refrigerated cargo ship",
        "vehicle carrier",
        "container/ro-ro cargo ship",
        "ro-ro cargo ship",
    ),
    "tanker": (
        "oil tanker",
        "chemical tanker",
        "lng carrier",
        "gas carrier",
        "lpg carrier",
        "oil/chemical tanker",
        "chemical/oil products tanker",
        "product tanker",
        "oil products tanker",
        "crude oil tanker",
    ),
    "passenger": (
        "passenger ship",
        "cruise ship",
        "ro-pax ship",
        "ro-ro passenger ship",
        "passenger ferry",
    ),
    "out_of_scope": (
        "offshore ship",
        "offshore support vessel",
        "tug",
        "tugboat",
        "fishing vessel",
        "trawler",
        "dredger",
        "research vessel",
        "sailing yacht",
        "pilot vessel",
    ),
}
AIS_RESERVED_OR_AMBIGUOUS = {"68", "86", "87", "88"}


def required(row: dict, *keys: str) -> None:
    """Validate required nonempty text fields."""
    for key in keys:
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise ValueError(f"missing or invalid {key}")


def public_host(url: str) -> str:
    """Validate citation URLs without fetching them."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("evidence must cite an HTTPS URL without credentials")
    return parsed.hostname


def _under(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def case_id(namespace: str, value: str) -> str:
    """Compute a stable case ID for a local review queue."""
    return hashlib.sha256(f"{namespace}:{value}".encode()).hexdigest()


def select_crosswalks(rows: Iterable[dict]) -> tuple[list[dict], dict[str, int]]:
    """Select the fixed census and seeded samples from the candidate population."""
    strata: dict[str, list[dict]] = defaultdict(list)
    seen = set()
    for row in rows:
        if row["case_id"] in seen:
            raise ValueError("duplicate crosswalk candidate ID")
        seen.add(row["case_id"])
        strata[row["stratum"]].append(row)
    if set(strata) != set(STRATA):
        raise ValueError(f"unexpected crosswalk strata: {sorted(strata)}")
    sample = []
    for name in STRATA:
        ordered = sorted(strata[name], key=lambda row: row["case_id"])
        if name.endswith("/fuzzy_candidate"):
            ordered = random.Random(f"{SEED}:{name}").sample(
                ordered, min(SAMPLE_SIZE, len(ordered))
            )
        sample.extend(ordered)
    return sorted(sample, key=lambda row: row["case_id"]), {
        name: len(strata[name]) for name in STRATA
    }


def lower_bound(population: int, sample: int, correct: int) -> float:
    """Invert the exact one-sided 5% hypergeometric test for finite-population precision."""
    if not 0 <= correct <= sample <= population or population == 0:
        raise ValueError("invalid hypergeometric counts")
    if correct == 0 or sample == population:
        return correct / population
    denominator = math.comb(population, sample)
    low, high = correct, population - sample + correct
    while low < high:
        total = (low + high) // 2
        tail = sum(
            math.comb(total, matches) * math.comb(population - total, sample - matches)
            for matches in range(
                max(correct, sample - (population - total)), min(sample, total) + 1
            )
        )
        if 20 * tail > denominator:
            high = total
        else:
            low = total + 1
    return low / population


def _crosswalk_vote(row: dict, family: str) -> tuple[str, str | None]:
    required(row, "decision", "reason")
    decision, relation = row["decision"], row.get("relation")
    if decision not in {"correct", "incorrect", "unresolved"}:
        raise ValueError("invalid crosswalk decision")
    positive_relation = {"ais": "equivalent", "faa": "same_model", "icao": "includes_model"}
    if decision == "unresolved":
        if relation is not None:
            raise ValueError("unresolved decisions must leave relation empty")
        return decision, None
    allowed_negative = {"different"}
    if family == "ais":
        allowed_negative.update({"target_broader", "target_narrower", "overlap"})
    if relation not in ({positive_relation[family]} if decision == "correct" else allowed_negative):
        raise ValueError(f"invalid decision/relation for {family}")
    evidence = row.get("evidence")
    if not isinstance(evidence, list):
        raise ValueError("resolved crosswalk decision requires evidence")
    hosts: dict[str, set[str]] = defaultdict(set)
    for source in evidence:
        required(source, "side", "url", "locator", "version")
        if source["side"] not in {"source", "target"}:
            raise ValueError("evidence side must be source or target")
        hosts[source["side"]].add(public_host(source["url"]))
    if not any(_under(host, CROSSWALK_SOURCE_DOMAINS[family]) for host in hosts["source"]):
        raise ValueError("crosswalk evidence must include the official source")
    if family == "ais":
        has_target = bool(hosts["target"])
    else:
        has_target = any(
            not _under(
                host, ("wikidata.org", "wikipedia.org", "github.com", "githubusercontent.com")
            )
            for host in hosts["target"]
        )
    if not has_target:
        raise ValueError("crosswalk evidence must include a source for the target definition")
    return decision, relation


def _crosswalk_consensus(family: str, reviews: list[dict]) -> tuple[str, str | None, str]:
    reviewer_ids = set()
    first = []
    arbitration = []
    for row in reviews:
        required(row, "reviewer_id", "role")
        if row["reviewer_id"] in reviewer_ids:
            raise ValueError("a reviewer may vote only once per pair")
        reviewer_ids.add(row["reviewer_id"])
        vote = _crosswalk_vote(row, family)
        if row["role"] == "reviewer":
            first.append(vote)
        elif row["role"] == "arbitrator":
            arbitration.append(vote)
        else:
            raise ValueError("invalid review role")
    if len(first) > 2 or len(arbitration) > 1:
        raise ValueError("expected at most two reviewers and one arbitrator")
    if arbitration and (len(first) != 2 or first[0] == first[1]):
        raise ValueError("arbitration requires two disagreeing reviewers")
    if len(first) < 2:
        return "unresolved", None, "waiting_for_reviews"
    if first[0] == first[1]:
        return *first[0], "reviewer_agreement"
    if arbitration:
        return *arbitration[0], "arbitrated"
    return "unresolved", None, "waiting_for_arbitration"


def score_crosswalks(
    sample: list[dict], populations: dict[str, int], votes: dict[str, list[dict]]
) -> dict:
    """Compute candidate precision, review coverage and the conservative target check."""
    strata: dict[str, Counter] = {name: Counter() for name in populations}
    statuses: Counter = Counter()
    relations: Counter = Counter()
    for case in sample:
        name = case["stratum"]
        decision, relation, status = _crosswalk_consensus(
            name.split("/")[0], votes.get(case["case_id"], [])
        )
        strata[name][decision] += 1
        statuses[status] += 1
        if relation:
            relations[relation] += 1
    groups = {}
    for name, counts in strata.items():
        correct, incorrect, unresolved = (
            counts[key] for key in ("correct", "incorrect", "unresolved")
        )
        total = correct + incorrect + unresolved
        adjudicated = correct + incorrect
        bound = lower_bound(populations[name], total, correct)
        groups[name] = {
            "population": populations[name],
            "sample": total,
            "correct": correct,
            "incorrect": incorrect,
            "unresolved": unresolved,
            "adjudicated_precision": correct / adjudicated if adjudicated else None,
            "adjudicated_coverage": adjudicated / total,
            "conservative_lower_bound": bound if adjudicated else None,
            "status": "insufficient_evidence"
            if unresolved
            else ("met" if bound >= CROSSWALK_TARGET else "below_target"),
        }
    by_family = {}
    for family in FAMILIES.values():
        members = [group for name, group in groups.items() if name.startswith(family + "/")]
        weighted_correct = sum(g["population"] * g["correct"] / g["sample"] for g in members)
        weighted_resolved = sum(g["population"] * g["adjudicated_coverage"] for g in members)
        by_family[family] = {
            "adjudicated_precision": weighted_correct / weighted_resolved
            if weighted_resolved
            else None,
            "adjudicated_coverage": weighted_resolved / sum(g["population"] for g in members),
            "status": "insufficient_evidence"
            if any(g["status"] == "insufficient_evidence" for g in members)
            else ("met" if all(g["status"] == "met" for g in members) else "below_target"),
        }
    return {
        "target": CROSSWALK_TARGET,
        "sample": len(sample),
        "groups": groups,
        "sources": by_family,
        "review_status": dict(statuses),
        "relations": dict(relations),
    }


def valid_imo(value: object) -> str | None:
    """Return the archived seven-digit IMO number if its check digit matches."""
    text = str(value).strip()
    if len(text) != 7 or not text.isascii() or not text.isdecimal() or text.startswith("0"):
        return None
    check = sum(
        int(number) * weight for number, weight in zip(text[:6], range(7, 1, -1), strict=True)
    )
    return text if check % 10 == int(text[-1]) else None


def ais_group(code: str) -> str:
    """Normalize a resolved AIS Table 51 code to the preregistered evaluation groups."""
    if (
        len(code) != 2
        or not code.isascii()
        or not code.isdigit()
        or code in AIS_RESERVED_OR_AMBIGUOUS
    ):
        return "unknown"
    return {"6": "passenger", "7": "cargo", "8": "tanker"}.get(code[0], "unknown")


def _name(value: str) -> str:
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def _vessel_truth(case: dict, evidence: list[dict]) -> tuple[str | None, str]:
    if not evidence:
        return None, "no_registry_records"
    observed = date.fromisoformat(case["observed_at"][:10])
    names = {_name(name) for name in case["names"]} - {""}
    covered = set()
    dated: dict[str, list[date]] = defaultdict(list)
    nearby = set()
    identity_matched = False
    for row in evidence:
        required(row, "imo", "authority", "url", "locator", "version", "raw_type", "recorded_on")
        host = public_host(row["url"])
        if row["imo"] != case["imo"] or not _under(
            host, VESSEL_SOURCE_DOMAINS.get(row["authority"], ())
        ):
            raise ValueError(
                "registry evidence must match the queued IMO and an approved authority"
            )
        verified_names = row.get("names")
        if (
            not isinstance(verified_names, list)
            or not verified_names
            or any(not isinstance(name, str) or not _name(name) for name in verified_names)
        ):
            raise ValueError("registry evidence must list current or historical vessel names")
        recorded = date.fromisoformat(row["recorded_on"])
        start = date.fromisoformat(row["effective_from"]) if row.get("effective_from") else None
        end = date.fromisoformat(row["effective_to"]) if row.get("effective_to") else None
        if (start is None) != (end is None) or (start and end < start):
            raise ValueError("provide a complete, ordered effective date range")
        identity_matched |= bool(names.intersection(_name(name) for name in verified_names))
        raw_type = " ".join(row["raw_type"].casefold().split())
        covering = start is not None and start <= observed <= end
        if not covering and abs(recorded - observed) > timedelta(days=365):
            continue
        if row.get("conversion_conflict") is True:
            return None, "type_conflict"
        group = next((key for key, labels in VESSEL_TYPES.items() if raw_type in labels), None)
        if group is None:
            continue
        nearby.add(group)
        dated[group].append(recorded)
        if covering or recorded == observed:
            covered.add(group)
    if not identity_matched:
        return None, "identity_unconfirmed"
    if len(nearby) > 1:
        return None, "type_conflict"
    covered.update(group for group, dates in dated.items() if min(dates) < observed < max(dates))
    if len(covered) == 1:
        return next(iter(covered)), "verified"
    return None, "type_at_observation_unconfirmed"


def score_vessels(cases: list[dict], labels: dict[str, list[dict]]) -> dict:
    """Compare predictions with independent, time-scoped registry evidence."""
    matrix = {group: Counter() for group in VESSEL_GROUPS}
    reasons: Counter = Counter()
    predictions: Counter = Counter()
    for case in cases:
        predictions[case["prediction_status"]] += 1
        truth, reason = _vessel_truth(case, labels.get(case["case_id"], []))
        if case["identity_conflict"]:
            truth, reason = None, "archive_identity_conflict"
        if truth in VESSEL_GROUPS:
            matrix[truth][case["predicted_group"]] += 1
        else:
            reasons["registry_type_out_of_scope" if truth else reason] += 1
    by_group = {}
    for group, counts in matrix.items():
        known = sum(counts.values())
        by_group[group] = {
            "verified": known,
            "correct": counts[group],
            "accuracy": counts[group] / known if known else None,
        }
    scored = sum(sum(row.values()) for row in matrix.values())
    correct = sum(matrix[group][group] for group in VESSEL_GROUPS)
    assigned = scored - sum(row["unknown"] for row in matrix.values())
    verified = scored + reasons["registry_type_out_of_scope"]
    accuracy = correct / scored if scored else None
    return {
        "target": VESSEL_TARGET,
        "minimum_verified_in_scope": MIN_VERIFIED_VESSELS,
        "cohort": len(cases),
        "verified_in_scope": scored,
        "verified_registry_coverage": verified / len(cases) if cases else None,
        "correct": correct,
        "accuracy": accuracy,
        "prediction_coverage": assigned / scored if scored else None,
        "status": "insufficient_evidence"
        if scored < MIN_VERIFIED_VESSELS
        else ("met" if accuracy >= VESSEL_TARGET else "below_target"),
        "confusion_matrix": {
            group: {key: row[key] for key in (*VESSEL_GROUPS, "unknown")}
            for group, row in matrix.items()
        },
        "by_group": by_group,
        "exclusions": dict(reasons),
        "prediction_status": dict(predictions),
    }
