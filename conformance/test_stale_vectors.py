"""Conformance vectors: reindex() removes vectors with nothing behind them (ADR-0061, #220).

An entity indexed earlier can lose all of its Text content (every Text
assertion retracted), or its text can change to something with nothing to
embed (KI-120). Its old vector would otherwise keep matching `.semantic()`
queries against content the entity no longer has.
"""

from __future__ import annotations

from typing import Any

from conformance.conftest import KbFactory
from ontolith import Ontology
from ontolith.core.embedder import HashingEmbedder
from ontolith.store import FingerprintedVectorBackend, VectorDeleteBackend

AUTHOR = "alice@example.com"


def _kb(make_kb: KbFactory) -> Ontology:
    kb = make_kb(embedder=HashingEmbedder())
    kb.create_principal(AUTHOR, kind="human", default_capability="write")
    return kb


def _person(kb: Ontology, name: str) -> tuple[str, str]:
    eid = kb.create_entity("Person", author=AUTHOR).id
    assertion = kb.assert_literal(eid, "Person.name", name, "Text", AUTHOR)
    return eid, assertion.id


def _hit_ids(kb: Ontology, text: str) -> list[str]:
    return [e.id for e in kb.query("Person").semantic(text).all()]


def test_shipped_backends_can_delete_vectors(make_kb: KbFactory) -> None:
    assert isinstance(_kb(make_kb).backend, VectorDeleteBackend)


def test_retracting_all_text_removes_the_vector_on_reindex(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    ada, ada_name = _person(kb, "Ada Lovelace")
    grace, _ = _person(kb, "Grace Hopper")
    kb.reindex()
    assert ada in _hit_ids(kb, "Ada Lovelace")

    kb.retract(ada_name, AUTHOR)

    assert kb.reindex() == 0
    assert _hit_ids(kb, "Ada Lovelace") == [grace]


def test_text_with_nothing_to_embed_removes_the_old_vector(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    ada, ada_name = _person(kb, "Ada Lovelace")
    grace, _ = _person(kb, "Grace Hopper")
    kb.reindex()

    kb.retract(ada_name, AUTHOR)
    kb.assert_literal(ada, "Person.name", "!!!", "Text", AUTHOR)

    assert kb.reindex() == 0
    assert _hit_ids(kb, "Ada Lovelace") == [grace]


def test_removed_vector_comes_back_when_text_returns(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    ada, ada_name = _person(kb, "Ada Lovelace")
    kb.reindex()
    kb.retract(ada_name, AUTHOR)
    kb.reindex()

    kb.assert_literal(ada, "Person.name", "Ada Lovelace", "Text", AUTHOR)

    # The fingerprint went with the vector, so the same text is embedded again.
    assert kb.reindex() == 1
    assert _hit_ids(kb, "Ada Lovelace") == [ada]


def test_deleting_a_vector_deletes_its_fingerprint(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    ada, _ = _person(kb, "Ada Lovelace")
    grace, _ = _person(kb, "Grace Hopper")
    kb.reindex()
    backend = kb.backend
    assert isinstance(backend, VectorDeleteBackend)
    assert isinstance(backend, FingerprintedVectorBackend)

    assert backend.vector_delete("entity", [ada, "missing", ada]) == 1

    assert set(backend.vector_fingerprints("entity", [ada, grace])) == {grace}
    assert backend.vector_delete("entity", [ada]) == 0
    assert backend.vector_delete("entity", []) == 0


def test_vector_delete_on_a_scope_with_no_vectors_yet(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    backend = kb.backend
    assert isinstance(backend, VectorDeleteBackend)

    assert backend.vector_delete("entity", ["anything"]) == 0
    assert backend.vector_delete("assertion", ["anything"]) == 0


def test_concept_filter_leaves_other_concepts_vectors_alone(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    org = kb.create_entity("Organization", author=AUTHOR).id
    org_name = kb.assert_literal(org, "Organization.name", "Analytical Engines", "Text", AUTHOR)
    kb.reindex()
    kb.retract(org_name.id, AUTHOR)

    kb.reindex("Person")

    hits = kb.query("Organization").semantic("Analytical Engines").all()
    assert [e.id for e in hits] == [org]


class _NoVectorDelete:
    """A backend without the capability, like one written for an earlier release."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        if name == "vector_delete":
            raise AttributeError(name)
        return getattr(self._inner, name)


def test_backend_without_the_capability_keeps_the_stale_vector(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    ada, ada_name = _person(kb, "Ada Lovelace")
    kb.reindex()
    kb.retract(ada_name, AUTHOR)
    legacy = Ontology(_NoVectorDelete(kb.backend), embedder=kb.embedder)  # type: ignore[arg-type]
    assert not isinstance(legacy.backend, VectorDeleteBackend)

    assert legacy.reindex() == 0
    assert _hit_ids(legacy, "Ada Lovelace") == [ada]
