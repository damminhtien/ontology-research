"""Freeze guards for pinned namespaces and identifier schemes.

These URIs are embedded in every event, lake row and RDF graph. Once real
production facts exist, changing any pinned value in place orphans the
existing facts. If one of these tests fails, the change was NOT accidental:
introduce a new namespace and an explicit migration instead.
"""

from __future__ import annotations

from pathlib import Path

from foundry import namespaces

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_TTL = REPO_ROOT / "ontology" / "core" / "core.ttl"


def test_pinned_namespace_values():
    assert namespaces.ONTOLOGY_BASE == "https://damminhtien.github.io/ontology-research/ontology"
    assert (
        namespaces.CORE_ONTOLOGY_NS
        == "https://damminhtien.github.io/ontology-research/ontology/core#"
    )
    assert namespaces.ENTITY_URN_PREFIX == "urn:world:entity:"
    assert namespaces.FACT_URN_PREFIX == "urn:fact:"


def test_ttl_namespace_matches_runtime_constant():
    text = CORE_TTL.read_text(encoding="utf-8")
    assert f"<{namespaces.CORE_ONTOLOGY_NS.rstrip('#')}>" in text
    assert f'vann:preferredNamespaceUri "{namespaces.CORE_ONTOLOGY_NS}"' in text


def test_middle_namespaces_match_module_headers():
    """Middle-layer namespaces stay in lockstep with the ontology (and SHACL) headers."""
    for namespace, relative in (
        (namespaces.ASSERTION_MIDDLE_NS, "ontology/middle/assertion.ttl"),
        (namespaces.LOCATION_MIDDLE_NS, "ontology/middle/location.ttl"),
        (namespaces.VEHICLE_MIDDLE_NS, "ontology/middle/vehicle.ttl"),
        (namespaces.IDENTITY_MIDDLE_NS, "ontology/middle/identity.ttl"),
    ):
        text = (REPO_ROOT / relative).read_text(encoding="utf-8")
        assert f'vann:preferredNamespaceUri "{namespace}"' in text, relative


def test_domain_namespaces_match_module_headers():
    for namespace, relative in (
        (namespaces.TRACKING_DOMAIN_NS, "ontology/domain/tracking.ttl"),
        (namespaces.MARITIME_DOMAIN_NS, "ontology/domain/maritime.ttl"),
        (namespaces.AVIATION_DOMAIN_NS, "ontology/domain/aviation.ttl"),
        (namespaces.MULTISENSOR_DOMAIN_NS, "ontology/domain/multisensor.ttl"),
    ):
        text = (REPO_ROOT / relative).read_text(encoding="utf-8")
        assert f'vann:preferredNamespaceUri "{namespace}"' in text, relative


def test_minted_ids_use_frozen_schemes():
    entity = namespaces.new_entity_id()
    fact = namespaces.new_fact_iri()
    location = namespaces.new_location_iri()
    assertion = namespaces.new_assertion_id()
    document = namespaces.new_document_id()
    assert entity.startswith(namespaces.ENTITY_URN_PREFIX)
    assert len(entity) > len(namespaces.ENTITY_URN_PREFIX)
    assert fact.startswith(namespaces.FACT_URN_PREFIX)
    assert location.startswith(namespaces.LOCATION_URN_PREFIX)
    assert assertion.startswith("urn:assert:")
    assert len(assertion) > len("urn:assert:")
    assert document.startswith("urn:doc:")
    assert len(document) > len("urn:doc:")
    # pending placeholders are derived, not minted: deterministic per surface form
    assert namespaces.pending_reference_iri("Org A") == namespaces.pending_reference_iri(
        "  org   a "
    )
    assert namespaces.pending_reference_iri("Org A").startswith("urn:world:pending:")
    # uniqueness
    assert namespaces.new_entity_id() != entity
    assert namespaces.new_fact_iri() != fact
    assert namespaces.new_assertion_id() != assertion
    assert namespaces.new_document_id() != document
