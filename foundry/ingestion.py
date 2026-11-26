"""Validated canonical ingestion pipeline (Phase 2 skeleton).

Pipeline stages, in order:

    record -> schema validation -> identity resolution -> ontology mapping
           -> SHACL validation gate -> append-only event log

Nothing reaches the event log unless it passes the SHACL gate. Rejections
return a structured receipt (never silently dropped) so upstream systems can
route them to a repair/review queue.

Covered today: slowly-changing structured records (EntityCreated), location
claims (AssertionMade with core:locatedAt), document extraction, and sensor
observations. Unstructured documents via LLM extraction plug in ahead of the
same gate.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from ontology_utils import materialize_type_closure
from pyshacl import validate
from rdflib import RDF, Graph, Literal, URIRef
from rdflib.namespace import OWL

from foundry.assertions import (
    assertion_request_fingerprint,
    assertion_to_rdf,
    build_assertion,
    document_to_rdf,
    is_known_predicate,
    is_superseded,
    predicate_compatibility,
    register_document,
)
from foundry.events import (
    EVENT_TYPE_ASSERTION_MADE,
    EVENT_TYPE_DOCUMENT_REGISTERED,
    EVENT_TYPE_ENTITY_CREATED,
    EVENT_TYPE_SOURCE_RECORD_MATCHED,
    EventLog,
    SemanticEvent,
    make_event,
)
from foundry.extraction import Extractor, PatternExtractor
from foundry.identity import IdentityDecision, IdentityService, SourceRecordIdentity
from foundry.identity_rdf import entity_identity_to_rdf
from foundry.namespaces import (
    CORE_LOCATED_AT,
    IDENTITY_MIDDLE_NS,
    new_fact_iri,
    pending_reference_iri,
)
from foundry.provenance import content_sha256, normalize_evidence, stable_source_record_key
from foundry.readmodel import parse_instant

CORE = "https://damminhtien.github.io/ontology-research/ontology/core#"

# Entity types allowed at ingestion; every entry is a subclass of core:Entity.
ALLOWED_ENTITY_TYPES = frozenset(
    {
        "Person",
        "Organization",
        "PhysicalObject",
        "Artifact",
        "Platform",
        "Facility",
        "System",
        "InformationObject",
        "Source",
    }
)


@dataclass(frozen=True)
class IngestResult:
    """Structured receipt for one ingested record.

    Accepted records carry the emitted event id and canonical entity id;
    rejected records carry a human-readable reason for the review queue.
    ``pending`` marks accepted observations whose subject had no canonical
    identity yet — they are recorded verbatim and link up when it exists
    (architecture §4.7).
    """

    accepted: bool
    canonical_id: str
    event_id: str | None = None
    reason: str = ""
    event: SemanticEvent | None = None
    is_new: bool = False
    pending: bool = False
    replayed: bool = False


def _reject(canonical_id: str, reason: str, event: SemanticEvent | None = None) -> IngestResult:
    """Build a rejection receipt, optionally carrying a durable queue event."""
    return IngestResult(accepted=False, canonical_id=canonical_id, reason=reason, event=event)


def _accept(
    canonical_id: str,
    event: SemanticEvent,
    *,
    is_new: bool = True,
    replayed: bool = False,
) -> IngestResult:
    """Build an acceptance receipt."""
    return IngestResult(
        accepted=True,
        canonical_id=canonical_id,
        event_id=event.event_id if event is not None else None,
        event=event,
        is_new=is_new,
        replayed=replayed,
    )


@dataclass(frozen=True)
class DocumentIngestResult:
    """Receipt for one unstructured-document ingest (Phase 2).

    ``candidates`` = extractor proposals; ``asserted`` = candidates that became
    SHACL-valid assertions; ``queued`` = candidates whose subject is unresolved
    (durable review queue, never auto-minted); ``skipped`` = undated
    candidates the assertion contract cannot represent.
    """

    document_id: str
    document_event: SemanticEvent
    candidates: int
    asserted: int
    queued: int
    skipped: int
    assertion_results: tuple[IngestResult, ...]


class _KnownAssertionIds(Collection[str]):
    """Lazy, indexed view of assertion identifiers in the event log."""

    def __init__(self, log: EventLog, cache: dict[str, SemanticEvent]) -> None:
        """Bind the view to the event index and the pipeline's hot cache."""
        self._log = log
        self._cache = cache

    def __contains__(self, assertion_id: object) -> bool:
        """Check the local cache, then the durable assertion status index."""
        return isinstance(assertion_id, str) and (
            assertion_id in self._cache or self._log.has_assertion(assertion_id)
        )

    def __iter__(self) -> Iterator[str]:
        """Stream all assertion ids only if a caller explicitly iterates."""
        return (
            event.payload["assertion_id"]
            for event in self._log.iter_all()
            if event.event_type == EVENT_TYPE_ASSERTION_MADE
        )

    def __len__(self) -> int:
        """Count assertion ids only if a caller explicitly asks for the size."""
        return sum(1 for _ in self)


class IngestionPipeline:
    """Canonical ingestion pipeline with a SHACL validation gate.

    Loads the ontology and shapes once; each record is mapped to a small RDF
    graph, validated, and only then appended to the immutable event log.
    """

    def __init__(
        self,
        *,
        identity: IdentityService,
        log: EventLog,
        ontology_path: Path,
        shapes_path: Path,
    ) -> None:
        """Preload ontology axioms and SHACL shapes once for all records.

        Besides ``shapes_path``, the sibling ``assertion_shapes.ttl`` in the
        same directory is loaded when present so the assertion gate enforces
        the same SHACL contract the shapes file pins.
        """
        self._identity = identity
        self._log = log
        self._ontology_path = ontology_path
        self._shapes = Graph()
        self._shapes.parse(shapes_path.as_posix(), format="turtle")
        for sibling in ("assertion_shapes.ttl", "domain_shapes.ttl", "identity_shapes.ttl"):
            sibling_path = shapes_path.parent / sibling
            if sibling_path.exists():
                self._shapes.parse(sibling_path.as_posix(), format="turtle")
        # review-queue dedup within one process run: the same unresolved
        # reference is queued once per run, not once per record
        self._queued_references: set[tuple[str | None, str | None, str]] = set()
        # assertion-gate context, loaded lazily from the log once per run:
        # provenance documents and recorded assertions (for supersedes checks
        # and the SHACL graph). Documents registered by *this* pipeline are
        # also added incrementally via ``register_document``.
        self._documents: dict[str, SemanticEvent] = {}
        self._assertion_events: dict[str, SemanticEvent] = {}
        self._known_assertion_ids = _KnownAssertionIds(log, self._assertion_events)
        self._assertion_context_loaded = False
        self._assertion_ontology_graph: Graph | None = None
        # sensor-gate context (Phase 4): SensorRegistered events keyed by
        # canonical sensor id, so an observation gate graph carries the
        # sensor's mountedOn platform (sensor:SensorShape needs it)
        self._sensor_events: dict[str, SemanticEvent] = {}
        self._sensor_context_loaded = False
        self._observation_events: dict[str, SemanticEvent] = {}
        # registered ontology modules, loaded lazily once per run: the
        # allowlist that decides which relation IRIs may be asserted
        self._ontology_graph: Graph | None = None

    # -- structured entities ------------------------------------------------

    def ingest_entity(
        self,
        *,
        name: str,
        entity_type: str,
        source_id: str,
        record_id: str | None = None,
        external_source: str | None = None,
        external_id: str | None = None,
        aliases: list[str] | None = None,
        content_hash: str | None = None,
    ) -> IngestResult:
        """Ingest one slowly-changing structured entity record.

        ``source_id`` and ``record_id`` identify this source record. Aliases
        generate candidates but never establish a cross-source identity match.
        State changes are applied only after the corresponding event commits.

        Raises:
            ValueError: On malformed input (empty name/source).
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError("entity name must be non-empty")
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("source_id is required")
        if (external_source is None) != (external_id is None):
            raise ValueError("external_source and external_id must be supplied together")
        if external_source is not None and (not external_source.strip() or not external_id.strip()):
            raise ValueError("external_source and external_id must be non-empty")
        if entity_type not in ALLOWED_ENTITY_TYPES:
            return _reject("", f"entity_type {entity_type!r} is not an ingestible core type")
        if content_hash is not None and (
            len(content_hash) != 64
            or any(character not in "0123456789abcdef" for character in content_hash)
        ):
            raise ValueError("content_hash must be a lowercase SHA-256 hex digest")

        source_record = SourceRecordIdentity(
            source_id, record_id if record_id is not None else source_id
        )
        source_id = source_record.source_id
        external_source = external_source.strip() if external_source is not None else None
        external_id = external_id.strip() if external_id is not None else None
        normalized_aliases = [
            alias.strip()
            for alias in aliases or []
            if alias.strip() and alias.strip() != name.strip()
        ]
        external_ids = (
            [{"source": external_source, "external_id": external_id}]
            if external_source and external_id
            else []
        )
        command = {
            "source_id": source_id,
            "record_id": source_record.record_id,
            "name": name.strip(),
            "entity_type": entity_type,
            "name_aliases": normalized_aliases,
            "external_ids": external_ids,
        }
        command_hash = content_sha256(
            json.dumps(command, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
        source_content_hash = content_hash or command_hash
        fingerprint_payload = {"event_type": EVENT_TYPE_ENTITY_CREATED, "command": command}
        if content_hash is not None:
            fingerprint_payload["source_content_hash"] = source_content_hash
        command_fingerprint = content_sha256(
            json.dumps(
                fingerprint_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        operation_key = (
            f"entity-record:{stable_source_record_key(source_id, source_record.record_id)}"
            f":{source_content_hash}"
        )
        prior = self._log.find_idempotency(
            operation_key,
            request_fingerprint=command_fingerprint,
        )
        if prior is not None:
            event = prior.events[0]
            self._apply_entity_event(event, source_record)
            return _accept(
                event.payload["entity_id"],
                event,
                is_new=False,
                replayed=True,
            )

        resolution = self._identity.resolve(
            name=name,
            external_source=external_source,
            external_id=external_id,
            entity_type=entity_type,
            source_record=source_record,
            prepare_only=True,
        )
        if resolution.decision in {IdentityDecision.REVIEW, IdentityDecision.CONFLICT}:
            reason = resolution.reason or "candidate evidence needs human review"
            if "human review" not in reason.casefold():
                reason = f"{reason}; needs human review"
            queue_event = self._queue_review(
                reference_name=name,
                external_source=external_source,
                external_id=external_id,
                entity_type=entity_type,
                candidates=resolution.candidates,
                reason=reason,
            )
            return _reject(resolution.canonical_id, reason, event=queue_event)

        if resolution.decision == IdentityDecision.MATCH:
            event = make_event(
                EVENT_TYPE_SOURCE_RECORD_MATCHED,
                {
                    "entity_id": resolution.canonical_id,
                    "source_id": source_record.source_id,
                    "record_id": source_record.record_id,
                    "source_record_key": stable_source_record_key(
                        source_record.source_id, source_record.record_id
                    ),
                    "content_hash": source_content_hash,
                    "name": name.strip(),
                    "name_aliases": normalized_aliases,
                    "external_ids": external_ids,
                    "identity_evidence": dict(resolution.evidence or {}),
                },
            )
            self._validate_identity_event(event)
            committed = self._log.commit(
                [event],
                idempotency_key=operation_key,
                request_fingerprint=command_fingerprint,
            ).events[0]
            self._apply_entity_event(committed, source_record)
            return _accept(resolution.canonical_id, committed, is_new=False)

        event = make_event(
            EVENT_TYPE_ENTITY_CREATED,
            {
                "entity_id": resolution.canonical_id,
                "entity_type": entity_type,
                "name": name.strip(),
                "name_aliases": normalized_aliases,
                "external_ids": external_ids,
                "source_id": source_record.source_id,
                "source_record_id": source_record.record_id,
                "source_record_key": stable_source_record_key(
                    source_record.source_id, source_record.record_id
                ),
                "content_hash": source_content_hash,
                "identity_evidence": dict(resolution.evidence or {}),
            },
        )
        self._validate_identity_event(event)
        committed = self._log.commit(
            [event],
            idempotency_key=operation_key,
            request_fingerprint=command_fingerprint,
        ).events[0]
        self._apply_entity_event(committed, source_record)
        return _accept(committed.payload["entity_id"], committed, is_new=True)

    def _apply_entity_event(
        self, event: SemanticEvent, source_record: SourceRecordIdentity
    ) -> None:
        """Apply a committed entity/source-record event to the identity projection."""
        with self._identity.store.transaction():
            self._apply_entity_event_transactional(event, source_record)

    def _apply_entity_event_transactional(
        self, event: SemanticEvent, source_record: SourceRecordIdentity
    ) -> None:
        """Perform the binding writes inside the caller's store transaction."""
        payload = event.payload
        entity_id = payload["entity_id"]
        if event.event_type == EVENT_TYPE_ENTITY_CREATED:
            self._identity.register(
                entity_id=entity_id,
                entity_type=payload["entity_type"],
                aliases=[payload["name"], *(payload.get("name_aliases") or [])],
            )
            for binding in payload.get("external_ids") or ():
                self._identity.add_external_id(entity_id, binding["source"], binding["external_id"])
        elif event.event_type == EVENT_TYPE_SOURCE_RECORD_MATCHED:
            self._identity.replay_source_record_match(
                source_record=source_record,
                entity_id=entity_id,
                aliases=[payload.get("name", ""), *(payload.get("name_aliases") or [])],
                external_ids=(
                    (binding["source"], binding["external_id"])
                    for binding in payload.get("external_ids") or ()
                ),
            )
        else:
            raise ValueError(f"cannot apply identity event {event.event_type!r}")
        if self._identity.store.source_record_owner(source_record) is None:
            self._identity.store.bind_source_record(source_record, entity_id)

    def _validate_identity_event(self, event: SemanticEvent) -> None:
        """Apply the shared SHACL contract to every entity identity write."""
        graph = Graph()
        entity_identity_to_rdf(graph, event)
        graph.add(
            (
                URIRef(event.payload["entity_id"]),
                RDF.type,
                URIRef(IDENTITY_MIDDLE_NS + "CanonicalEntityWriteCandidate"),
            )
        )
        conforms, _, report = validate(
            data_graph=graph,
            shacl_graph=self._shapes,
            inference="none",
            advanced=True,
        )
        if not conforms:
            raise ValueError(f"{event.event_type} SHACL violation: {report.strip()}")

    # -- high-rate observations ---------------------------------------------

    def ingest_location_observation(
        self,
        *,
        entity_name: str,
        entity_type: str,
        location_uri: str,
        valid_from: str,
        source_ids: list[str],
        valid_until: str | None = None,
        evidence: list[dict[str, object]] | None = None,
        confidence: float | None = None,
        model_score: float | None = None,
        evidence_quality: str = "unknown",
    ) -> IngestResult:
        """Ingest a location claim through the generic AssertionMade lane.

        An unknown subject is stored as a noncanonical reference on the same
        assertion contract and linked by the projector only after an
        unambiguous identity event appears.

        Raises:
            ValueError: On malformed timestamps, empty sources or an invalid score.
        """
        if not source_ids and not evidence:
            raise ValueError("at least one source_id is required")
        try:
            parse_instant(valid_from)
        except ValueError as exc:
            raise ValueError(f"invalid valid_from timestamp {valid_from!r}") from exc
        if confidence is not None and model_score is not None:
            raise ValueError("supply model_score; confidence is a deprecated alias")
        score = model_score if model_score is not None else confidence
        from foundry.namespaces import require_absolute_iri

        require_absolute_iri(location_uri, "location_uri")
        normalized_sources, normalized_evidence = normalize_evidence(source_ids, evidence)

        # Pure lookup — never mints an entity from a location reference.
        found = self._identity.lookup(name=entity_name, entity_type=entity_type)
        if found.method not in {"alias", "external_id"}:
            if found.method == "ambiguous":
                reason = (
                    f"entity reference matches candidates {found.candidates}; "
                    "resolve via exact alias or external id first"
                )
                queue_event = self._queue_review(
                    reference_name=entity_name,
                    external_source=None,
                    external_id=None,
                    entity_type=entity_type,
                    candidates=found.candidates,
                    reason=reason,
                )
                return _reject("", reason, event=queue_event)
            subject_id = ""
            subject_ref = {
                "reference_id": pending_reference_iri(entity_name),
                "surface_form": entity_name.strip(),
                "entity_type": entity_type,
            }
            canonical_id = subject_ref["reference_id"]
        else:
            subject_id = found.canonical_id
            subject_ref = None
            canonical_id = subject_id

        ontology = self._predicate_registry()
        compatibility_error = predicate_compatibility(
            ontology,
            CORE_LOCATED_AT,
            subject_class_iri=CORE + entity_type,
            object_kind="location",
            object_class_iri=CORE + "Location",
        )
        if compatibility_error:
            return _reject(canonical_id, compatibility_error)

        self._load_assertion_context()
        event = build_assertion(
            subject_id=subject_id,
            subject_ref=subject_ref,
            predicate_iri=CORE_LOCATED_AT,
            object_kind="location",
            object_value=location_uri,
            valid_from=valid_from,
            valid_until=valid_until,
            source_ids=list(normalized_sources),
            evidence=list(normalized_evidence),
            model_score=score,
            evidence_quality=evidence_quality,
            known_assertions=self._known_assertion_ids,
        )
        data_graph = self._build_assertion_graph(event)
        conforms, _, results_text = validate(
            data_graph=data_graph,
            shacl_graph=self._shapes,
            inference="none",
            advanced=True,
        )
        if not conforms:
            return _reject(canonical_id, f"SHACL violation: {results_text.strip()}")
        self._log.append(event)
        self._remember_context_event(event)
        return replace(_accept(canonical_id, event), pending=subject_ref is not None)

    # -- generic assertions (docs/architecture.md §4.2) -----------------------

    def register_document(
        self,
        *,
        uri: str,
        title: str,
        source_system: str,
        content_ref: str | None = None,
        record_id: str | None = None,
        content: str | bytes | None = None,
        content_hash: str | None = None,
    ) -> SemanticEvent:
        """Record a provenance source document and remember it for the gate."""
        event = register_document(
            log=self._log,
            uri=uri,
            title=title,
            source_system=source_system,
            content_ref=content_ref,
            record_id=record_id,
            content=content,
            content_hash=content_hash,
        )
        self._remember_context_event(event)
        return event

    def ingest_assertion(
        self,
        *,
        subject_id: str,
        predicate_iri: str,
        object_kind: str,
        object_value: str,
        valid_from: str,
        source_ids: list[str],
        valid_until: str | None = None,
        evidence: list[dict[str, object]] | None = None,
        confidence: float | None = None,
        model_score: float | None = None,
        evidence_quality: str = "unknown",
        idempotency_key: str | None = None,
        supersedes: str | None = None,
        literal_datatype_iri: str | None = None,
        literal_language: str | None = None,
    ) -> IngestResult:
        """Record one reified assertion about a known canonical entity.

        The assertion is mapped to RDF (ontology/middle/assertion.ttl) together
        with its cited ``DocumentRegistered`` events and any superseded
        assertion, then validated against the SHACL contract before anything
        is appended — nothing reaches the log unless it conforms.

        Two validation layers meet here. *Syntax* is :func:`build_assertion`'s
        job and raises: a relative ``predicate_iri``, a datatype on an IRI
        object, a malformed timestamp. *Semantics* is this boundary's: the
        relation must be a property the registered ontology declares
        (``is_known_predicate``) — an unknown relation is rejected with a
        structured receipt instead of being appended, so no caller (least of
        all an LLM) can mint vocabulary the model never defined.

        Malformed input raises ``ValueError`` (caller bug); an unknown
        predicate or subject is a data problem — an unknown subject is durably
        queued for review like every other unresolved reference. A SHACL
        violation (e.g. a cited document that was never registered) is rejected
        with a structured receipt.
        """
        if not source_ids and not evidence:
            raise ValueError("at least one source_id is required")
        ontology = self._predicate_registry()
        if not is_known_predicate(ontology, predicate_iri):
            return _reject(
                subject_id,
                f"predicate {predicate_iri!r} is undeclared, non-assertable, or lacks domain/range",
            )
        if not self._identity.knows(subject_id):
            queue_event = self._queue_review(
                reference_name=subject_id,
                external_source=None,
                external_id=None,
                entity_type="",
                candidates=(),
                reason=f"assertion subject {subject_id} is not a known canonical entity",
            )
            return _reject(subject_id, "unknown assertion subject", event=queue_event)
        if object_kind == "entity" and not self._identity.knows(object_value):
            queue_event = self._queue_review(
                reference_name=object_value,
                external_source=None,
                external_id=None,
                entity_type="",
                candidates=(),
                reason=f"assertion object {object_value} is not a known canonical entity",
            )
            return _reject(subject_id, "unknown assertion object", event=queue_event)
        subject_type, _, _ = self._identity.identity(subject_id)
        object_type = CORE + "Location" if object_kind == "location" else CORE + "Entity"
        if object_kind == "entity" and self._identity.knows(object_value):
            object_type = CORE + self._identity.identity(object_value)[0]
        compatibility_error = predicate_compatibility(
            ontology,
            predicate_iri,
            subject_class_iri=CORE + subject_type,
            object_kind=object_kind,
            object_class_iri=object_type if object_kind != "literal" else None,
            literal_datatype_iri=literal_datatype_iri,
            literal_language=literal_language,
        )
        if compatibility_error:
            return _reject(subject_id, compatibility_error)
        self._load_assertion_context()
        if confidence is not None and model_score is not None:
            raise ValueError("supply model_score; confidence is a deprecated alias")
        score = model_score if model_score is not None else confidence
        event = build_assertion(
            subject_id=subject_id,
            predicate_iri=predicate_iri,
            object_kind=object_kind,
            object_value=object_value,
            valid_from=valid_from,
            valid_until=valid_until,
            source_ids=source_ids,
            evidence=evidence,
            model_score=score,
            evidence_quality=evidence_quality,
            supersedes=supersedes,
            literal_datatype_iri=literal_datatype_iri,
            literal_language=literal_language,
            known_assertions=self._known_assertion_ids,
        )
        operation_key = (
            f"assertion-status:{supersedes}" if supersedes is not None else idempotency_key
        )
        fingerprint = assertion_request_fingerprint(event)
        if operation_key is not None:
            prior = self._log.find_idempotency(
                operation_key,
                request_fingerprint=fingerprint,
            )
            if prior is not None:
                committed = prior.events[0]
                self._remember_context_event(committed)
                return _accept(subject_id, committed, is_new=False, replayed=True)
        if supersedes is not None and is_superseded(self._log, supersedes):
            return _reject(subject_id, f"supersedes target {supersedes!r} is already superseded")

        graph = self._build_assertion_graph(event)
        conforms, _, results_text = validate(
            data_graph=graph,
            shacl_graph=self._shapes,
            inference="none",
            advanced=True,
        )
        if not conforms:
            return _reject(subject_id, f"SHACL violation: {results_text.strip()}")
        if operation_key is not None:
            committed = self._log.commit(
                [event],
                idempotency_key=operation_key,
                request_fingerprint=fingerprint,
            ).events[0]
        else:
            self._log.append(event)
            committed = event
        self._remember_context_event(committed)
        return _accept(subject_id, committed)

    # -- unstructured documents (Phase 2 — LLM chỉ đề xuất) -------------------

    def ingest_document(
        self,
        *,
        uri: str,
        title: str,
        source_system: str,
        text: str,
        content_ref: str | None = None,
        record_id: str | None = None,
        extractor: Extractor | None = None,
    ) -> DocumentIngestResult:
        """Register a document, extract candidate facts, gate every one of them.

        Contract (roadmap Phase 2): the extractor *proposes*; the pipeline
        decides. Per candidate:

        - undated candidates are skipped (the SHACL assertion contract needs a
          temporal anchor);
        - the subject must resolve by exact alias/external id — otherwise the
          candidate is durably queued for review and **no entity is minted**;
        - entity objects cited by name must resolve exactly or the candidate is
          queued; unresolved object references never become fake entities;
        - location objects must arrive as absolute IRIs because this lane has no
          canonical location-name registry;
        - accepted candidates cite the document and preserve their exact text
          span when the extractor can provide it.
        """
        document_event = self.register_document(
            uri=uri,
            title=title,
            source_system=source_system,
            content_ref=content_ref,
            record_id=record_id,
            content=text,
        )
        document_id = document_event.payload["document_id"]
        extractor = extractor if extractor is not None else PatternExtractor()
        candidates = extractor.extract(text)

        results: list[IngestResult] = []
        queued = skipped = 0
        for candidate in candidates:
            if candidate.valid_from is None:
                skipped += 1
                continue
            if candidate.subject_external_source and candidate.subject_external_id:
                found = self._identity.lookup(
                    external_source=candidate.subject_external_source,
                    external_id=candidate.subject_external_id,
                )
            else:
                found = self._identity.lookup(name=candidate.subject_name)
            if found.method not in {"alias", "external_id"}:
                self._queue_review(
                    reference_name=candidate.subject_name,
                    external_source=candidate.subject_external_source,
                    external_id=candidate.subject_external_id,
                    entity_type="",
                    candidates=found.candidates,
                    reason=f"extracted from document {document_id}: {candidate.snippet}",
                )
                queued += 1
                continue

            object_kind, object_value = candidate.object_kind, candidate.object_value
            is_iri = object_value.startswith(("urn:", "http://", "https://"))
            if object_kind == "entity" and not self._identity.knows(object_value):
                obj_found = self._identity.lookup(name=object_value) if not is_iri else None
                if obj_found is not None and obj_found.method in {"alias", "external_id"}:
                    object_value = obj_found.canonical_id
                else:
                    self._queue_review(
                        reference_name=object_value,
                        external_source=None,
                        external_id=None,
                        entity_type="",
                        candidates=obj_found.candidates if obj_found else (),
                        reason=(
                            f"extracted object {object_value!r} has no unique canonical identity; "
                            f"source document {document_id}"
                        ),
                    )
                    queued += 1
                    continue
            if object_kind == "location" and not is_iri:
                self._queue_review(
                    reference_name=object_value,
                    external_source=None,
                    external_id=None,
                    entity_type="Location",
                    candidates=(),
                    reason=(
                        f"extracted location {object_value!r} is not an absolute location IRI; "
                        f"source document {document_id}"
                    ),
                )
                queued += 1
                continue

            evidence_item: dict[str, object] = {"source_id": document_id, "locator": uri}
            if candidate.evidence_span is not None:
                span = dict(candidate.evidence_span)
                if span.get("unit", "character") == "character":
                    start, end = span.get("start"), span.get("end")
                    if (
                        isinstance(start, bool)
                        or isinstance(end, bool)
                        or not isinstance(start, int)
                        or not isinstance(end, int)
                        or start < 0
                        or end < start
                        or end > len(text)
                    ):
                        self._queue_review(
                            reference_name=candidate.subject_name,
                            external_source=None,
                            external_id=None,
                            entity_type="",
                            candidates=(found.canonical_id,),
                            reason=f"extracted evidence span is outside document {document_id}",
                        )
                        queued += 1
                        continue
                    exact_text = text[start:end]
                    supplied_text = span.get("exact_text")
                    if supplied_text is not None and supplied_text != exact_text:
                        self._queue_review(
                            reference_name=candidate.subject_name,
                            external_source=None,
                            external_id=None,
                            entity_type="",
                            candidates=(found.canonical_id,),
                            reason=f"extracted evidence text does not match document {document_id}",
                        )
                        queued += 1
                        continue
                    span["unit"] = "character"
                    span["exact_text"] = exact_text
                evidence_item["span"] = span
            candidate_fingerprint = content_sha256(
                json.dumps(
                    {
                        "subject_id": found.canonical_id,
                        "predicate_iri": candidate.predicate_iri,
                        "object_kind": object_kind,
                        "object_value": object_value,
                        "valid_from": candidate.valid_from,
                        "evidence": evidence_item,
                        "evidence_quality": "indirect",
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
            results.append(
                self.ingest_assertion(
                    subject_id=found.canonical_id,
                    predicate_iri=candidate.predicate_iri,
                    object_kind=object_kind,
                    object_value=object_value,
                    valid_from=candidate.valid_from,
                    source_ids=[document_id],
                    evidence=[evidence_item],
                    model_score=candidate.model_score,
                    evidence_quality="indirect",
                    idempotency_key=f"document-assertion:{document_id}:{candidate_fingerprint}",
                )
            )
        asserted = sum(1 for r in results if r.accepted)
        return DocumentIngestResult(
            document_id=document_id,
            document_event=document_event,
            candidates=len(candidates),
            asserted=asserted,
            queued=queued,
            skipped=skipped,
            assertion_results=tuple(results),
        )

    # -- sensor/tracking domain (Phase 4 — the tracking vertical) -------------

    def ingest_sensor(
        self,
        *,
        sensor_id: str,
        name: str,
        platform_name: str,
        source_id: str,
    ) -> IngestResult:
        """Register a sensor artifact mounted on a platform.

        Identity: the sensor serial is a trusted external id (ADR-0006) and
        the carrier platform resolves/mints by its name. The SHACL gate
        enforces ``sensor:SensorShape`` (mounted on exactly one Platform).
        """
        if not sensor_id.strip():
            raise ValueError("sensor_id must be non-empty")
        if not name.strip():
            raise ValueError("sensor name must be non-empty")
        if not platform_name.strip():
            raise ValueError("platform_name must be non-empty")
        if not source_id.strip():
            raise ValueError("source_id must be non-empty")

        sensor = self._identity.resolve(
            name=name,
            external_source="sensor-registry",
            external_id=sensor_id,
            entity_type="Artifact",
            prepare_only=True,
        )
        if sensor.decision not in {IdentityDecision.NEW, IdentityDecision.MATCH}:
            reason = sensor.reason or "sensor identity needs human review"
            return _reject(sensor.canonical_id, reason)

        platform = self._identity.lookup(name=platform_name, entity_type="Platform")
        if platform.method not in {"alias", "external_id"}:
            reason = "platform reference is missing or ambiguous; resolve it before sensor ingest"
            queue_event = self._queue_review(
                reference_name=platform_name,
                external_source=None,
                external_id=None,
                entity_type="Platform",
                candidates=platform.candidates,
                reason=reason,
            )
            return _reject("", reason, event=queue_event)

        from foundry.tracking import sensor_event, sensor_to_rdf

        event = sensor_event(
            sensor_entity_id=sensor.canonical_id,
            sensor_id=sensor_id,
            name=name,
            platform_entity_id=platform.canonical_id,
            platform_name=platform_name,
            source_id=source_id,
        )
        graph = self._build_domain_graph(event, mappers=[sensor_to_rdf])
        conforms, _, results_text = validate(
            data_graph=graph,
            shacl_graph=self._shapes,
            inference="none",
            advanced=True,
        )
        if not conforms:
            return _reject(sensor.canonical_id, f"SHACL violation: {results_text.strip()}")
        self._log.append(event)
        # Apply only after the event is durable. A failed append leaves the
        # identity projection untouched; a restart rebuilds it from this event.
        self._identity.register(
            entity_id=sensor.canonical_id,
            entity_type="Artifact",
            aliases=[name],
            external_ids={"sensor-registry": sensor_id},
        )
        self._sensor_events[sensor.canonical_id] = event
        return _accept(sensor.canonical_id, event, is_new=sensor.decision == IdentityDecision.NEW)

    def ingest_observation(
        self,
        *,
        sensor_entity_id: str,
        subject_name: str,
        subject_entity_id: str,
        at_time: str,
        location_uri: str | None = None,
        position_uri: str | None = None,
        measurements: list[dict[str, object]] | None = None,
        source_ids: list[str],
        evidence: list[dict[str, object]] | None = None,
        confidence: float | None = None,
    ) -> IngestResult:
        """Record one sensor detection as a ``core:Observation``.

        The SHACL gate enforces ``core:ObservationShape`` (time anchor, at
        least one source, observes an entity) plus ``sensor:detectedBy``.
        """
        if not source_ids:
            raise ValueError("at least one source_id is required")
        if position_uri is not None and location_uri is not None and position_uri != location_uri:
            raise ValueError(
                "position_uri and legacy location_uri must match when both are supplied"
            )
        position = position_uri if position_uri is not None else location_uri
        from datetime import datetime as _dt

        try:
            _dt.fromisoformat(at_time.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"invalid at_time timestamp {at_time!r}") from exc

        from foundry.tracking import observation_event, observation_to_rdf

        self._load_sensor_context()
        event = observation_event(
            observation_id=new_fact_iri(),
            sensor_entity_id=sensor_entity_id,
            subject_entity_id=subject_entity_id,
            subject_name=subject_name,
            at_time=at_time,
            position_uri=position,
            measurements=measurements,
            source_ids=source_ids,
            evidence=evidence,
            confidence=confidence,
        )
        graph = self._build_domain_graph(event, mappers=[observation_to_rdf])
        # carry the sensor's registration context so its mountedOn platform
        # is in the gate graph (sensor:SensorShape targets every sensor node)
        sensor_event = self._sensor_events.get(sensor_entity_id)
        if sensor_event is not None:
            from foundry.tracking import sensor_to_rdf

            sensor_to_rdf(graph, sensor_event)
        conforms, _, results_text = validate(
            data_graph=graph,
            shacl_graph=self._shapes,
            inference="none",
            advanced=True,
        )
        if not conforms:
            return _reject(subject_entity_id, f"SHACL violation: {results_text.strip()}")
        self._log.append(event)
        self._observation_events[event.payload["observation_id"]] = event
        return _accept(subject_entity_id, event)

    def ingest_track(
        self,
        *,
        track_id: str,
        subject_name: str,
        subject_entity_id: str,
        observation_ids: list[str],
        source_ids: list[str],
    ) -> IngestResult:
        """Record the derived track hypothesis (``tracking:Track``, ADR-0005).

        The SHACL gate enforces ``tracking:TrackShape``: exactly one resolved
        entity, at least one supporting observation, exactly one track id.
        """
        if not track_id.strip():
            raise ValueError("track_id must be non-empty")
        if not observation_ids:
            return _reject(subject_entity_id, "a track needs at least one observation")

        from foundry.tracking import track_event, track_to_rdf

        event = track_event(
            track_id=track_id,
            entity_id=subject_entity_id,
            subject_name=subject_name,
            observation_ids=observation_ids,
            source_ids=source_ids,
        )
        graph = self._build_domain_graph(event, mappers=[track_to_rdf])
        # observations must appear with their full context: typing them as
        # core:Observation makes ObservationShape fire (atTime, sources) —
        # and each cited observation's sensor must carry its mountedOn platform
        self._load_sensor_context()
        self._load_observation_context()
        from foundry.tracking import observation_to_rdf, sensor_to_rdf

        sensor_ids: set[str] = set()
        for observation_id in event.payload["observation_ids"]:
            observation_event = self._observation_events.get(observation_id)
            if observation_event is not None:
                observation_to_rdf(graph, observation_event)
                sensor_ids.add(observation_event.payload["sensor_entity_id"])
        for sensor_entity_id in sensor_ids:
            sensor_event = self._sensor_events.get(sensor_entity_id)
            if sensor_event is not None:
                sensor_to_rdf(graph, sensor_event)
        conforms, _, results_text = validate(
            data_graph=graph,
            shacl_graph=self._shapes,
            inference="none",
            advanced=True,
        )
        if not conforms:
            return _reject(subject_entity_id, f"SHACL violation: {results_text.strip()}")
        self._log.append(event)
        return _accept(subject_entity_id, event)

    def _predicate_registry(self) -> Graph:
        """The registered ontology model used as the predicate allowlist.

        Parsed once per pipeline run: every module under ``ontology/`` (core,
        middle, domains) so a domain relation such as ``sensor:detectedBy`` is
        assertable, while a relation no module declares stays rejected.
        """
        if self._ontology_graph is None:
            graph = Graph()
            graph.parse(self._ontology_path.as_posix(), format="turtle")
            ontology_root = self._ontology_path.parent.parent
            for module_path in sorted(ontology_root.rglob("*.ttl")):
                if module_path != self._ontology_path:
                    graph.parse(module_path.as_posix(), format="turtle")
            self._ontology_graph = graph
        return self._ontology_graph

    def _build_domain_graph(self, event: SemanticEvent, *, mappers: list) -> Graph:
        """Map one domain event to RDF over the domain ontology modules."""
        graph = Graph()
        graph.parse(self._ontology_path.as_posix(), format="turtle")
        middle = self._ontology_path.parent.parent / "middle"
        domain = self._ontology_path.parent.parent / "domain"
        for module_path in (
            middle / "identity.ttl",
            domain / "sensor.ttl",
            domain / "tracking.ttl",
        ):
            if module_path.exists():
                graph.parse(module_path.as_posix(), format="turtle")
        for mapper in mappers:
            mapper(graph, event)
        materialize_type_closure(graph)
        return graph

    # -- internals -----------------------------------------------------------

    def _load_sensor_context(self) -> None:
        """Populate the sensor registration cache from the log (once per run)."""
        if self._sensor_context_loaded:
            return
        for event in self._log.iter_all():
            if event.event_type == "SensorRegistered":
                self._sensor_events[event.payload["sensor_entity_id"]] = event
        self._sensor_context_loaded = True

    def _load_observation_context(self) -> None:
        """Populate the observation cache from the log (once per run)."""
        if self._observation_events:
            return
        for event in self._log.iter_all():
            if event.event_type == "ObservationRecorded":
                self._observation_events[event.payload["observation_id"]] = event

    def _load_assertion_context(self) -> None:
        """Keep context lazy; the event index resolves referenced ids on demand.

        Only cited documents and correction targets enter the local cache. The
        existing assertion history is not materialized for each pipeline run.
        """
        self._assertion_context_loaded = True

    def _remember_context_event(self, event: SemanticEvent) -> None:
        """Cache one DocumentRegistered/AssertionMade event for the gate."""
        if event.event_type == EVENT_TYPE_DOCUMENT_REGISTERED:
            self._documents[event.payload["document_id"]] = event
        elif event.event_type == EVENT_TYPE_ASSERTION_MADE:
            self._assertion_events[event.payload["assertion_id"]] = event

    def _build_assertion_graph(self, event: SemanticEvent) -> Graph:
        """Map one assertion — with provenance and correction context — to RDF.

        The cited documents and any superseded assertion are mapped from the
        context cache so the SHACL class constraints (``sh:class
        assertion:Document`` / ``assertion:Assertion``) can hold, and every
        mapped assertion's subject and object are typed and named (mirrors the
        observation gate: ``sh:class`` constraints and NamedThingShape need
        typed, named nodes in the gate graph).
        """
        if self._assertion_ontology_graph is None:
            ontology = Graph()
            ontology.parse(self._ontology_path.as_posix(), format="turtle")
            self._assertion_ontology_graph = ontology
        graph = Graph()
        graph += self._assertion_ontology_graph

        stack: list[tuple[SemanticEvent, str | None]] = [(event, None)]
        visited: set[str] = set()
        while stack:
            current, status_override = stack.pop()
            assertion_id = current.payload["assertion_id"]
            if assertion_id in visited:
                continue
            visited.add(assertion_id)
            assertion_to_rdf(graph, current, status_override=status_override)
            self._type_and_name(graph, current)
            for source_id in current.payload.get("source_ids") or ():
                document = self._documents.get(source_id)
                if document is None:
                    document = self._log.document_by_id(source_id)
                    if document is not None:
                        self._documents[source_id] = document
                if document is not None:
                    document_to_rdf(graph, document)
            target_id = current.payload.get("supersedes")
            if target_id is not None and target_id in self._known_assertion_ids:
                target_event = self._assertion_events.get(target_id)
                if target_event is None:
                    target_event = self._log.assertion_event_by_id(target_id)
                    if target_event is not None:
                        self._assertion_events[target_id] = target_event
                if target_event is not None:
                    stack.append((target_event, "superseded"))

        materialize_type_closure(graph)
        return graph

    def _type_and_name(self, graph: Graph, mapped: SemanticEvent) -> None:
        """Type and name the subject and object of one mapped assertion."""
        subject_id = mapped.payload.get("subject_id") or ""
        if subject_id:
            entity_type, aliases, _ = self._identity.identity(subject_id)
            subject = URIRef(subject_id)
            class_uri = URIRef(CORE + entity_type)
            if (class_uri, RDF.type, OWL.Class) not in graph:
                class_uri = URIRef(CORE + "Entity")
            graph.add((subject, RDF.type, class_uri))
            display_name = next(iter(sorted(aliases)), subject_id)
            graph.add((subject, URIRef(CORE + "name"), Literal(display_name)))

        obj = mapped.payload["object"]
        if obj["kind"] not in ("entity", "location"):
            return  # literal objects carry the value as assertion:literalValue
        object_node = URIRef(obj["value"])
        label = obj["value"].rstrip("/").rsplit("/", 1)[-1].split("#")[-1]
        if obj["kind"] == "location":
            graph.add((object_node, RDF.type, URIRef(CORE + "Location")))
        elif self._identity.knows(obj["value"]):
            obj_type, obj_aliases, _ = self._identity.identity(obj["value"])
            obj_class = URIRef(CORE + obj_type)
            if (obj_class, RDF.type, OWL.Class) not in graph:
                obj_class = URIRef(CORE + "Entity")
            graph.add((object_node, RDF.type, obj_class))
            label = next(iter(sorted(obj_aliases)), label)
        else:
            graph.add((object_node, RDF.type, URIRef(CORE + "Entity")))
        graph.add((object_node, URIRef(CORE + "name"), Literal(label)))

    def _queue_review(
        self,
        *,
        reference_name: str | None,
        external_source: str | None,
        external_id: str | None,
        entity_type: str,
        candidates: tuple[str, ...],
        reason: str,
        idempotency_key: str | None = None,
    ) -> SemanticEvent | None:
        """Append a durable ``ResolutionReviewQueued`` fact for a rejection.

        Rejections are no longer transient stdout noise: the review queue is
        replayable from the log, so a human review UI can drain it and a
        re-run of the same source does not silently lose it. Within one
        pipeline run the same reference is queued only once. Source adapters
        can also provide an idempotency key to deduplicate retries after restart.
        """
        key = (reference_name, external_source, external_id or "")
        if key in self._queued_references:
            return None
        event = make_event(
            "ResolutionReviewQueued",
            {
                "reference_name": reference_name,
                "external_source": external_source,
                "external_id": external_id,
                "entity_type": entity_type,
                "candidates": list(candidates),
                "reason": reason,
            },
        )
        if idempotency_key is None:
            self._log.append(event)
            committed = event
        else:
            committed = self._log.commit([event], idempotency_key=idempotency_key).events[0]
        self._queued_references.add(key)
        return committed

    def queue_identity_review(
        self,
        *,
        reference_name: str | None,
        external_source: str | None,
        external_id: str | None,
        entity_type: str,
        candidates: tuple[str, ...],
        reason: str,
        idempotency_key: str | None = None,
    ) -> SemanticEvent | None:
        """Append a durable review item for a source-mapped identity conflict."""
        return self._queue_review(
            reference_name=reference_name,
            external_source=external_source,
            external_id=external_id,
            entity_type=entity_type,
            candidates=candidates,
            reason=reason,
            idempotency_key=idempotency_key,
        )
