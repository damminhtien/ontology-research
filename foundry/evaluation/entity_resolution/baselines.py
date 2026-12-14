"""Conventional baseline adapters and deterministic candidate generation."""

from __future__ import annotations

import difflib
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from itertools import combinations

from foundry.evaluation.entity_resolution.ontology_features import OntologyContext
from foundry.evaluation.entity_resolution.protocols import (
    Candidate,
    EntityRecord,
    EvaluationDataset,
    PairKey,
)
from foundry.identity import DEFAULT_IDENTIFIER_POLICIES, normalize_name


@dataclass(frozen=True)
class BaselineSpec:
    """Description of a conventional method or adapter."""

    method_id: str
    description: str
    status: str
    required_dependency: str | None = None


BASELINE_SPECS = (
    BaselineSpec("B0", "Exact authoritative identifier matching", "implemented"),
    BaselineSpec("B1", "Normalized exact-name matching", "implemented"),
    BaselineSpec("B2", "Jaro-Winkler, token, and edit similarity", "implemented"),
    BaselineSpec("B3", "Existing Splink probabilistic linkage adapter", "adapter", "splink"),
    BaselineSpec("B4", "Embedding retrieval and matching adapter", "optional", "embedding_model"),
    BaselineSpec("B5", "Graph-aware matching without ontology reasoning", "implemented"),
)


def adapter_status() -> dict[str, dict[str, str | bool | None]]:
    """Report optional adapter availability without importing heavy dependencies eagerly."""
    try:
        import splink  # noqa: F401
    except ImportError:
        splink_available = False
    else:
        splink_available = True
    return {
        "B3": {"status": "available" if splink_available else "blocked", "dependency": "splink"},
        "B4": {"status": "optional", "dependency": "embedding_model"},
    }


def _name(record: EntityRecord) -> str:
    """Return a stable display-name field without inventing one."""
    value = record.attributes.get("name")
    if value:
        return str(value)
    return " ".join(
        str(record.attributes.get(field, "")).strip()
        for field in ("given_name", "surname")
        if record.attributes.get(field)
    )


def _identifier_values(record: EntityRecord) -> Mapping[str, set[str]]:
    """Normalize a record's explicitly supplied identifier fields."""
    raw = record.attributes.get("identifiers", {})
    if not isinstance(raw, Mapping):
        return {}
    result: dict[str, set[str]] = {}
    for source, values in raw.items():
        if isinstance(values, (list, tuple, set, frozenset)):
            normalized = {str(value).strip() for value in values if str(value).strip()}
        else:
            normalized = {str(values).strip()} if str(values).strip() else set()
        if normalized:
            result[str(source).casefold()] = normalized
    return result


def _jaro(left: str, right: str) -> float:
    """Compute the Jaro similarity used by the B2 fallback."""
    if left == right:
        return 1.0
    if not left or not right:
        return 0.0
    distance = max(len(left), len(right)) // 2 - 1
    left_matches = [False] * len(left)
    right_matches = [False] * len(right)
    matches = 0
    for index, character in enumerate(left):
        start = max(0, index - distance)
        end = min(index + distance + 1, len(right))
        for other_index in range(start, end):
            if right_matches[other_index] or character != right[other_index]:
                continue
            left_matches[index] = True
            right_matches[other_index] = True
            matches += 1
            break
    if not matches:
        return 0.0
    left_sequence = [character for index, character in enumerate(left) if left_matches[index]]
    right_sequence = [character for index, character in enumerate(right) if right_matches[index]]
    transpositions = sum(a != b for a, b in zip(left_sequence, right_sequence, strict=True)) / 2
    return (matches / len(left) + matches / len(right) + (matches - transpositions) / matches) / 3


def _jaro_winkler(left: str, right: str) -> float:
    """Compute Jaro-Winkler with the standard four-character prefix cap."""
    jaro = _jaro(left, right)
    prefix = 0
    for left_character, right_character in zip(left, right, strict=False):
        if left_character != right_character or prefix == 4:
            break
        prefix += 1
    return jaro + prefix * 0.1 * (1.0 - jaro)


def _token_similarity(left: str, right: str) -> float:
    """Return symmetric token Jaccard similarity."""
    left_tokens = set(normalize_name(left).split())
    right_tokens = set(normalize_name(right).split())
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def _edit_similarity(left: str, right: str) -> float:
    """Return the standard-library sequence similarity as an edit proxy."""
    return difflib.SequenceMatcher(None, normalize_name(left), normalize_name(right)).ratio()


def _attribute_similarity(left: EntityRecord, right: EntityRecord) -> float:
    """Compare shared scalar attributes while leaving missing values neutral."""
    ignored = {"name", "identifiers", "embedding", "gold_entity_id"}
    scores = []
    for key in sorted(set(left.attributes) & set(right.attributes) - ignored):
        left_value = left.attributes[key]
        right_value = right.attributes[key]
        if left_value in (None, "") or right_value in (None, ""):
            continue
        if isinstance(left_value, (list, tuple, set)) or isinstance(
            right_value, (list, tuple, set)
        ):
            left_set = {str(item).casefold() for item in left_value}
            right_set = {str(item).casefold() for item in right_value}
            scores.append(
                len(left_set & right_set) / len(left_set | right_set)
                if left_set | right_set
                else 0.5
            )
        else:
            scores.append(1.0 if str(left_value).casefold() == str(right_value).casefold() else 0.0)
    return sum(scores) / len(scores) if scores else 0.5


def base_features(left: EntityRecord, right: EntityRecord) -> dict[str, float]:
    """Return conventional lexical and structured feature values."""
    left_name = _name(left)
    right_name = _name(right)
    if left_name and right_name:
        jaro_winkler = _jaro_winkler(normalize_name(left_name), normalize_name(right_name))
        token = _token_similarity(left_name, right_name)
        edit = _edit_similarity(left_name, right_name)
        lexical = 0.5 * jaro_winkler + 0.3 * token + 0.2 * edit
    else:
        lexical = 0.5
    return {
        "lexical_similarity": max(0.0, min(1.0, lexical)),
        "attribute_similarity": _attribute_similarity(left, right),
        "embedding_similarity": 0.5,
    }


def _authoritative_identifier_overlap(left: EntityRecord, right: EntityRecord) -> bool:
    """Return true only for equal values in configured authoritative namespaces."""
    left_ids = _identifier_values(left)
    right_ids = _identifier_values(right)
    for source, values in left_ids.items():
        policy = DEFAULT_IDENTIFIER_POLICIES.get(source)
        if (
            policy is not None
            and policy.unique_authoritative
            and values & right_ids.get(source, set())
        ):
            return True
    return False


def _any_identifier_overlap(left: EntityRecord, right: EntityRecord) -> bool:
    """Return true when any explicitly named identifier value is shared."""
    left_ids = _identifier_values(left)
    right_ids = _identifier_values(right)
    return any(values & right_ids.get(source, set()) for source, values in left_ids.items())


def score_baseline(
    method_id: str, left: EntityRecord, right: EntityRecord
) -> tuple[float, dict[str, float], tuple[str, ...]]:
    """Score one pair with a conventional method."""
    features = base_features(left, right)
    evidence: list[str] = []
    if method_id == "B0":
        score = 1.0 if _authoritative_identifier_overlap(left, right) else 0.0
        if score:
            evidence.append("same_authoritative_identifier")
    elif method_id == "B1":
        score = (
            1.0
            if _name(left) and normalize_name(_name(left)) == normalize_name(_name(right))
            else 0.0
        )
        if score:
            evidence.append("same_normalized_name")
    elif method_id == "B2":
        score = 0.7 * features["lexical_similarity"] + 0.3 * features["attribute_similarity"]
        evidence.append("lexical_and_structured_features")
    elif method_id == "B5":
        left_predicates = set(left.relationships)
        right_predicates = set(right.relationships)
        relation = (
            len(left_predicates & right_predicates) / len(left_predicates | right_predicates)
            if left_predicates | right_predicates
            else 0.5
        )
        features["relationship_overlap"] = relation
        score = (
            0.55 * features["lexical_similarity"]
            + 0.25 * features["attribute_similarity"]
            + 0.20 * relation
        )
        evidence.append("graph_context_without_ontology_reasoning")
    else:
        raise ValueError(f"unsupported conventional baseline: {method_id}")
    return max(0.0, min(1.0, score)), features, tuple(evidence)


def _block_keys(record: EntityRecord) -> set[str]:
    """Create conservative lexical/identifier blocks for bounded candidate generation."""
    keys = {
        f"id:{source}:{value}"
        for source, values in _identifier_values(record).items()
        for value in values
    }
    name = normalize_name(_name(record))
    tokens = name.split()
    if name:
        keys.add(f"name:{name}")
    keys.update(f"token:{token}" for token in tokens if len(token) >= 3)
    if tokens:
        keys.add(f"prefix:{tokens[0][:3]}")
    return keys


def generate_candidates(
    dataset: EvaluationDataset,
    *,
    method_id: str,
    record_ids: Iterable[str] | None = None,
    max_pairs: int = 100_000,
    type_filter: bool = False,
    ontology_context: OntologyContext | None = None,
    allowed_pairs: Collection[PairKey] | None = None,
    cross_source_only: bool = False,
) -> tuple[Candidate, ...]:
    """Generate bounded candidates, retaining deterministic method evidence."""
    records = dataset.record_index
    selected = tuple(sorted(record_ids or records))
    if any(record_id not in records for record_id in selected):
        raise ValueError("candidate record_ids must reference dataset records")
    selected_set = set(selected)
    if allowed_pairs is not None:
        pairs = {
            tuple(sorted(pair))
            for pair in allowed_pairs
            if pair[0] in selected_set and pair[1] in selected_set
        }
    else:
        pairs: set[tuple[str, str]] = set()
        if len(selected) <= 250 and method_id in {"B2", "B5"}:
            pairs.update(combinations(selected, 2))
        else:
            blocks: dict[str, list[str]] = defaultdict(list)
            for record_id in selected:
                for key in _block_keys(records[record_id]):
                    blocks[key].append(record_id)
            for block in blocks.values():
                for pair in combinations(sorted(set(block)), 2):
                    pairs.add(pair)
                    if len(pairs) > max_pairs:
                        raise ValueError("candidate pair limit exceeded; narrow the benchmark")
    if len(pairs) > max_pairs:
        raise ValueError("candidate pair limit exceeded; narrow the benchmark")
    if cross_source_only:
        pairs = {pair for pair in pairs if records[pair[0]].source_id != records[pair[1]].source_id}
    if method_id == "B0":
        pairs = {
            pair
            for pair in pairs
            if _authoritative_identifier_overlap(records[pair[0]], records[pair[1]])
        }
    elif method_id == "B1":
        pairs = {
            pair
            for pair in pairs
            if _name(records[pair[0]])
            and normalize_name(_name(records[pair[0]])) == normalize_name(_name(records[pair[1]]))
        }
    if type_filter:
        if ontology_context is None:
            raise ValueError("ontology_context is required for type filtering")
        pairs = {
            pair
            for pair in pairs
            if not ontology_context.type_is_disjoint(
                records[pair[0]].entity_type, records[pair[1]].entity_type
            )
        }
    candidates = []
    for left_id, right_id in sorted(pairs):
        left = records[left_id]
        right = records[right_id]
        score, features, evidence = score_baseline(method_id, left, right)
        candidates.append(
            Candidate(left_id, right_id, score, method_id, features=features, evidence=evidence)
        )
    return tuple(candidates)
