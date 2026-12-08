"""Conformance vectors: the optional BulkEntityBackend capability (ADR-0059, #216)."""

from __future__ import annotations

from typing import Any

from conformance.conftest import KbFactory
from ontolith import Ontology
from ontolith.core.embedder import LookupEmbedder
from ontolith.store import BulkEntityBackend

AUTHOR = "alice@example.com"


def _kb(make_kb: KbFactory, **kwargs: Any) -> Ontology:
    kb = make_kb(**kwargs)
    kb.create_principal(AUTHOR, kind="human", default_capability="write")
    return kb


def test_shipped_backends_offer_bulk_lookup(make_kb: KbFactory) -> None:
    assert isinstance(_kb(make_kb).backend, BulkEntityBackend)


def test_get_entities_returns_existing_ids_only(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    backend = kb.backend
    assert isinstance(backend, BulkEntityBackend)
    a = kb.create_entity("Person", author=AUTHOR, natural_key="a")
    b = kb.create_entity("Organization", author=AUTHOR)

    found = backend.get_entities([b.id, "missing", a.id, a.id])

    assert found == {a.id: kb.backend.get_entity(a.id), b.id: kb.backend.get_entity(b.id)}
    assert backend.get_entities([]) == {}
    assert backend.get_entities(["missing"]) == {}


def test_get_entities_accepts_more_ids_than_the_sqlite_variable_limit(
    make_kb: KbFactory,
) -> None:
    kb = _kb(make_kb)
    backend = kb.backend
    assert isinstance(backend, BulkEntityBackend)
    ids = [kb.create_entity("Person", author=AUTHOR).id for _ in range(50)]

    found = backend.get_entities(ids + [f"missing-{i}" for i in range(1500)])

    assert set(found) == set(ids)


class _SingleLookupOnly:
    """A backend without get_entities, like one written for an earlier release."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        if name == "get_entities":
            raise AttributeError(name)
        return getattr(self._inner, name)


def test_semantic_query_falls_back_to_single_lookups(make_kb: KbFactory) -> None:
    vectors = {"Ada": [1.0, 0.0], "Grace": [0.0, 1.0], "query": [1.0, 0.0]}
    kb = _kb(make_kb, embedder=LookupEmbedder(vectors, dim=2))
    for name in ("Grace", "Ada"):
        eid = kb.create_entity("Person", author=AUTHOR).id
        kb.assert_literal(eid, "Person.name", name, "Text", AUTHOR)
    kb.reindex()
    # A vector whose entity doesn't exist must be skipped on both paths.
    kb.backend.vector_upsert("entity", "ghost", [1.0, 0.0])
    expected = kb.query("Person").semantic("query").scored()
    assert len(expected) == 2

    legacy = Ontology(_SingleLookupOnly(kb.backend), embedder=kb.embedder)  # type: ignore[arg-type]
    assert not isinstance(legacy.backend, BulkEntityBackend)

    assert legacy.query("Person").semantic("query").scored() == expected
