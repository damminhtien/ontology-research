"""Contracts and parsers for two-graph entity-alignment benchmarks."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from foundry.evaluation.entity_resolution.protocols import EntityRecord

type AlignmentLink = tuple[str, str]

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _freeze_mapping(value: Mapping[str, object] | None) -> Mapping[str, object]:
    """Copy a mapping at the contract boundary."""
    return MappingProxyType(dict(value or {}))


@dataclass(frozen=True)
class AlignmentFold:
    """Official train/validation/test links for one alignment fold."""

    fold: int
    train_links: tuple[AlignmentLink, ...]
    validation_links: tuple[AlignmentLink, ...]
    test_links: tuple[AlignmentLink, ...]
    unlinked_left_by_split: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    unlinked_right_by_split: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Normalize links and reject duplicates within a split."""
        if self.fold < 1:
            raise ValueError("alignment fold numbers must be positive")
        for field_name in ("train_links", "validation_links", "test_links"):
            links = tuple(getattr(self, field_name))
            if len(links) != len(set(links)):
                raise ValueError(f"{field_name} contains duplicate alignment links")
            if any(
                len(link) != 2 or not all(isinstance(value, str) and value for value in link)
                for link in links
            ):
                raise ValueError(f"{field_name} contains an invalid alignment link")
            object.__setattr__(self, field_name, links)
        for field_name in ("unlinked_left_by_split", "unlinked_right_by_split"):
            values = getattr(self, field_name)
            if not isinstance(values, Mapping):
                raise ValueError(f"{field_name} must be a mapping")
            normalized: dict[str, tuple[str, ...]] = {}
            for split, entities in values.items():
                if split not in {"train", "validation", "test"}:
                    raise ValueError(f"{field_name} contains an unknown split: {split}")
                normalized_entities = tuple(entities)
                if len(normalized_entities) != len(set(normalized_entities)):
                    raise ValueError(f"{field_name}[{split}] contains duplicate entity identifiers")
                if any(not isinstance(entity, str) or not entity for entity in normalized_entities):
                    raise ValueError(f"{field_name}[{split}] contains an invalid entity identifier")
                normalized[str(split)] = normalized_entities
            object.__setattr__(self, field_name, MappingProxyType(normalized))
            seen_entities: set[str] = set()
            for _split, entities in normalized.items():
                overlap = seen_entities & set(entities)
                if overlap:
                    raise ValueError(
                        f"{field_name} repeats entities across splits: {sorted(overlap)}"
                    )
                seen_entities.update(entities)
        for split, split_link_set in {
            "train": self.train_links,
            "validation": self.validation_links,
            "test": self.test_links,
        }.items():
            linked_left = {left for left, _ in split_link_set}
            linked_right = {right for _, right in split_link_set}
            if set(self.unlinked_left_by_split.get(split, ())) & linked_left:
                raise ValueError(f"unlinked left entities overlap aligned entities in {split}")
            if set(self.unlinked_right_by_split.get(split, ())) & linked_right:
                raise ValueError(f"unlinked right entities overlap aligned entities in {split}")

    @property
    def all_links(self) -> tuple[AlignmentLink, ...]:
        """Return links in the official split order."""
        return self.train_links + self.validation_links + self.test_links


@dataclass(frozen=True)
class AlignmentDataset:
    """A directional, one-to-one two-graph alignment benchmark."""

    name: str
    version: str
    left_records: tuple[EntityRecord, ...]
    right_records: tuple[EntityRecord, ...]
    links: tuple[AlignmentLink, ...]
    folds: Mapping[int, AlignmentFold]
    manifest: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Validate graph IDs, one-to-one links, and complete official folds."""
        if not self.name.strip() or not self.version.strip():
            raise ValueError("alignment dataset name and version are required")
        left_ids = [record.record_id for record in self.left_records]
        right_ids = [record.record_id for record in self.right_records]
        if len(left_ids) != len(set(left_ids)) or len(right_ids) != len(set(right_ids)):
            raise ValueError("alignment graph contains duplicate record identifiers")
        if set(left_ids) & set(right_ids):
            raise ValueError("left and right alignment identifiers must be disjoint")
        left_known = set(left_ids)
        right_known = set(right_ids)
        links = tuple(self.links)
        if len(links) != len(set(links)):
            raise ValueError("alignment dataset contains duplicate links")
        if any(left not in left_known or right not in right_known for left, right in links):
            raise ValueError("alignment link references an unknown graph entity")
        if len({left for left, _ in links}) != len(links):
            raise ValueError("alignment links are not one-to-one on the left graph")
        if len({right for _, right in links}) != len(links):
            raise ValueError("alignment links are not one-to-one on the right graph")
        link_set = set(links)
        normalized_folds = {int(number): fold for number, fold in self.folds.items()}
        if not normalized_folds:
            raise ValueError("alignment dataset requires at least one official fold")
        for number, fold in normalized_folds.items():
            if number != fold.fold:
                raise ValueError("alignment fold key does not match its fold number")
            split_sets = {
                "train": set(fold.train_links),
                "validation": set(fold.validation_links),
                "test": set(fold.test_links),
            }
            if any(not values <= link_set for values in split_sets.values()):
                raise ValueError(f"fold {number} contains a link outside the official links")
            if sum(map(len, split_sets.values())) != len(set().union(*split_sets.values())):
                raise ValueError(f"fold {number} has overlapping train/validation/test links")
            if set().union(*split_sets.values()) != link_set:
                raise ValueError(f"fold {number} does not cover all official alignment links")
            for split, split_link_set in split_sets.items():
                left_known_for_split = {left for left, _ in split_link_set}
                right_known_for_split = {right for _, right in split_link_set}
                unlinked_left = set(fold.unlinked_left_by_split.get(split, ()))
                unlinked_right = set(fold.unlinked_right_by_split.get(split, ()))
                if not unlinked_left <= left_known:
                    raise ValueError(
                        f"fold {number} {split} contains an unknown unlinked left entity"
                    )
                if not unlinked_right <= right_known:
                    raise ValueError(
                        f"fold {number} {split} contains an unknown unlinked right entity"
                    )
                if unlinked_left & left_known_for_split or unlinked_right & right_known_for_split:
                    raise ValueError(f"fold {number} {split} mixes linked and unlinked entities")
        all_linked_left = {left for left, _ in links}
        all_linked_right = {right for _, right in links}
        all_unlinked_left = {
            entity
            for fold in normalized_folds.values()
            for entities in fold.unlinked_left_by_split.values()
            for entity in entities
        }
        all_unlinked_right = {
            entity
            for fold in normalized_folds.values()
            for entities in fold.unlinked_right_by_split.values()
            for entity in entities
        }
        if all_linked_left & all_unlinked_left or all_linked_right & all_unlinked_right:
            raise ValueError("an entity cannot be linked in one split and unlinked in another")
        object.__setattr__(self, "links", links)
        object.__setattr__(self, "folds", MappingProxyType(normalized_folds))
        object.__setattr__(self, "manifest", _freeze_mapping(self.manifest))

    @property
    def left_index(self) -> Mapping[str, EntityRecord]:
        """Return a stable left-graph record index."""
        return MappingProxyType({record.record_id: record for record in self.left_records})

    @property
    def right_index(self) -> Mapping[str, EntityRecord]:
        """Return a stable right-graph record index."""
        return MappingProxyType({record.record_id: record for record in self.right_records})

    def split_links(self, fold: int, split: str) -> tuple[AlignmentLink, ...]:
        """Return one official split, rejecting misspelled split names."""
        try:
            selected = self.folds[fold]
        except KeyError as exc:
            raise ValueError(f"unknown alignment fold: {fold}") from exc
        names = {
            "train": selected.train_links,
            "validation": selected.validation_links,
            "test": selected.test_links,
        }
        try:
            return names[split]
        except KeyError as exc:
            raise ValueError(f"unknown alignment split: {split}") from exc

    def split_outcomes(
        self,
        fold: int,
        split: str,
        *,
        direction: str = "left_to_right",
    ) -> Mapping[str, str | None]:
        """Return linked and explicitly unlinked outcomes for one source graph."""
        selected = self.folds.get(fold)
        if selected is None:
            raise ValueError(f"unknown alignment fold: {fold}")
        if split not in {"train", "validation", "test"}:
            raise ValueError(f"unknown alignment split: {split}")
        if direction == "left_to_right":
            links = self.split_links(fold, split)
            unlinked = selected.unlinked_left_by_split.get(split, ())
            outcomes = dict(links)
        elif direction == "right_to_left":
            links = self.split_links(fold, split)
            unlinked = selected.unlinked_right_by_split.get(split, ())
            outcomes = {right: left for left, right in links}
        else:
            raise ValueError(f"unknown alignment direction: {direction}")
        if set(outcomes) & set(unlinked):
            raise ValueError(f"{direction} outcomes contain linked and unlinked duplicates")
        outcomes.update(dict.fromkeys(unlinked))
        return MappingProxyType(outcomes)


@dataclass(frozen=True)
class OpenWorldAlignmentDataset:
    """A collection of directional alignment settings with unmatched truth."""

    name: str
    version: str
    settings: Mapping[str, AlignmentDataset]
    manifest: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Validate and freeze the setting collection at the loader boundary."""
        if not self.name.strip() or not self.version.strip():
            raise ValueError("open-world alignment name and version are required")
        normalized = {str(setting): dataset for setting, dataset in self.settings.items()}
        if not normalized:
            raise ValueError("open-world alignment requires at least one setting")
        if any(not isinstance(dataset, AlignmentDataset) for dataset in normalized.values()):
            raise ValueError("open-world alignment settings must be AlignmentDataset values")
        object.__setattr__(self, "settings", MappingProxyType(normalized))
        object.__setattr__(self, "manifest", _freeze_mapping(self.manifest))


@dataclass(frozen=True)
class _GraphAccumulator:
    """Immutable result of parsing one graph's attribute and relation files."""

    records: tuple[EntityRecord, ...]
    attribute_triples: int
    relation_triples: int


def _literal_text(value: str) -> str:
    """Remove RDF-style URI or literal wrappers without interpreting semantics."""
    text = value.strip()
    if text.startswith("<") and ">" in text:
        return text[1 : text.find(">")]
    if text.startswith('"'):
        closing = text.rfind('"')
        if closing > 0:
            return text[1:closing]
    return text


def _tokens(value: str) -> set[str]:
    """Return language-neutral lexical tokens from one literal value."""
    text = _literal_text(value)
    if text.startswith(("http://", "https://")):
        text = text.rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1]
    return {token.casefold() for token in _TOKEN_RE.findall(text) if len(token) >= 2}


def _triples(
    path: Path,
    *,
    allow_empty_object: bool = False,
) -> Iterable[tuple[str, str, str]]:
    """Read OpenEA's strict tab-separated triple format."""
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) != 3 or any(not part.strip() for part in parts[:2]):
                raise ValueError(f"invalid OpenEA triple at {path}:{line_number}")
            if not allow_empty_object and not parts[2].strip():
                raise ValueError(f"invalid OpenEA triple at {path}:{line_number}")
            yield tuple(part.strip() for part in parts)


def parse_openea_graph(
    attribute_path: Path,
    relation_path: Path,
    *,
    source_id: str,
) -> _GraphAccumulator:
    """Parse graph features while excluding alignment links by construction."""
    attributes: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: {"values": set(), "predicates": set(), "tokens": set()}
    )
    relationships: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    entity_ids: set[str] = set()
    attribute_count = 0
    relation_count = 0
    for subject, predicate, value in _triples(attribute_path, allow_empty_object=True):
        entity_ids.add(subject)
        attribute_count += 1
        text = _literal_text(value)
        attributes[subject]["values"].add(text)
        attributes[subject]["predicates"].add(predicate)
        attributes[subject]["tokens"].update(_tokens(value))
    for subject, predicate, target in _triples(relation_path):
        entity_ids.update((subject, target))
        relation_count += 1
        relationships[subject][predicate].add(target)

    records = []
    for record_id in sorted(entity_ids):
        attribute_data = attributes.get(record_id, {})
        relation_data = relationships.get(record_id, {})
        targets = tuple(target for values in relation_data.values() for target in values)
        records.append(
            EntityRecord(
                record_id=record_id,
                source_id=source_id,
                entity_type="KGEntity",
                attributes={
                    "attribute_values": tuple(sorted(attribute_data.get("values", set()))),
                    "attribute_predicates": tuple(sorted(attribute_data.get("predicates", set()))),
                    "attribute_tokens": tuple(sorted(attribute_data.get("tokens", set()))),
                    "relation_degree": len(targets),
                    "relation_predicate_count": len(relation_data),
                },
                relationships={
                    predicate: tuple(sorted(values))
                    for predicate, values in sorted(relation_data.items())
                },
                evidence_quality=0.5,
            )
        )
    return _GraphAccumulator(tuple(records), attribute_count, relation_count)


def parse_dbp2_graph(
    relation_path: Path,
    *,
    source_id: str,
    known_entities: Iterable[str] = (),
) -> _GraphAccumulator:
    """Parse DBP2.0 relation features without retaining link or target truth.

    DBP2.0 intentionally contains relation triples but no attribute labels. The
    parser therefore exposes bounded structural features: outgoing relation
    degree, predicate count, predicate tokens, and coarse degree buckets. It
    does not retain relation targets in the record features, because the
    official alignment links and unlinked lists must remain evaluation truth.
    """
    degrees: dict[str, int] = defaultdict(int)
    predicates: dict[str, set[str]] = defaultdict(set)
    entity_ids = set(known_entities)
    relation_count = 0
    for subject, predicate, target in _triples(relation_path):
        entity_ids.update((subject, target))
        degrees[subject] += 1
        predicates[subject].add(predicate)
        relation_count += 1

    records = []
    for record_id in sorted(entity_ids):
        degree = degrees.get(record_id, 0)
        predicate_set = predicates.get(record_id, set())
        predicate_tokens = {token for predicate in predicate_set for token in _tokens(predicate)}
        alignment_tokens = predicate_tokens | {
            f"degree_bin:{min(degree // 5, 20)}",
            f"predicate_count_bin:{min(len(predicate_set) // 3, 20)}",
        }
        records.append(
            EntityRecord(
                record_id=record_id,
                source_id=source_id,
                entity_type="KGEntity",
                attributes={
                    "alignment_tokens": tuple(sorted(alignment_tokens)),
                    "relation_degree": degree,
                    "relation_predicate_count": len(predicate_set),
                },
                evidence_quality=0.5,
            )
        )
    return _GraphAccumulator(tuple(records), 0, relation_count)


def parse_alignment_links(path: Path) -> tuple[AlignmentLink, ...]:
    """Read directional two-column alignment links."""
    links = []
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) != 2 or any(not part.strip() for part in parts):
                raise ValueError(f"invalid OpenEA alignment link at {path}:{line_number}")
            links.append((parts[0].strip(), parts[1].strip()))
    return tuple(links)
