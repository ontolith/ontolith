"""Conformance vectors: reindex() skips entities whose text hasn't changed (ADR-0060, #214).

A backend with the optional `FingerprintedVectorBackend` capability stores a
fingerprint of what each vector was embedded from: the embedder's name and
dimension and the entity's text. `reindex()` re-embeds only entities whose
fingerprint differs, and returns how many it embedded.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from conformance.conftest import KbFactory
from ontolith import FixedClock, Ontology, SequentialIdProvider
from ontolith.core.embedder import HashingEmbedder
from ontolith.schema import Concept, Property, Text, compile_schema
from ontolith.store import FingerprintedVectorBackend
from ontolith.store.redaction import RedactionBackend

AUTHOR = "alice@example.com"


class CountingEmbedder:
    """Wraps HashingEmbedder and records every text it is asked to embed."""

    def __init__(self, name: str = "counting", dim: int = 64) -> None:
        self.name = name
        self.dim = dim
        self._inner = HashingEmbedder(dim=dim)
        self.calls: list[str] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.extend(texts)
        return self._inner.embed(texts)


def _kb(make_kb: KbFactory, embedder: CountingEmbedder) -> Ontology:
    kb = make_kb(embedder=embedder)
    kb.create_principal(AUTHOR, kind="human", default_capability="write")
    return kb


def _person(kb: Ontology, name: str) -> str:
    eid = kb.create_entity("Person", author=AUTHOR).id
    kb.assert_literal(eid, "Person.name", name, "Text", AUTHOR)
    return eid


def _fingerprints(kb: Ontology, ids: list[str]) -> dict[str, str]:
    backend = kb.backend
    assert isinstance(backend, FingerprintedVectorBackend)
    return backend.vector_fingerprints("entity", ids)


def test_shipped_backends_store_fingerprints(make_kb: KbFactory) -> None:
    assert isinstance(_kb(make_kb, CountingEmbedder()).backend, FingerprintedVectorBackend)


def test_second_reindex_with_no_changes_embeds_nothing(make_kb: KbFactory) -> None:
    embedder = CountingEmbedder()
    kb = _kb(make_kb, embedder)
    _person(kb, "Ada Lovelace")
    _person(kb, "Grace Hopper")

    assert kb.reindex() == 2
    embedder.calls.clear()

    assert kb.reindex() == 0
    assert embedder.calls == []


def test_only_changed_and_new_entities_are_re_embedded(make_kb: KbFactory) -> None:
    embedder = CountingEmbedder()
    kb = _kb(make_kb, embedder)
    ada = _person(kb, "Ada Lovelace")
    grace = _person(kb, "Grace Hopper")
    kb.reindex()
    embedder.calls.clear()

    kb.assert_literal(ada, "Person.nickname", "Enchantress of Numbers", "Text", AUTHOR)
    linus = _person(kb, "Linus Torvalds")

    assert kb.reindex() == 2
    assert sorted(embedder.calls) == sorted(
        ["Linus Torvalds", "Ada Lovelace Enchantress of Numbers"]
    )
    hits = kb.query("Person").semantic("Enchantress of Numbers").limit(1).all()
    assert [h.id for h in hits] == [ada]
    assert set(_fingerprints(kb, [ada, grace, linus])) == {ada, grace, linus}


def test_a_different_embedder_re_embeds_everything(make_kb: KbFactory) -> None:
    kb = _kb(make_kb, CountingEmbedder(name="first"))
    _person(kb, "Ada Lovelace")
    _person(kb, "Grace Hopper")
    kb.reindex()

    other = CountingEmbedder(name="second")
    renamed = Ontology(kb.backend, embedder=other)

    assert renamed.reindex() == 2
    assert len(other.calls) == 2


def test_force_re_embeds_everything(make_kb: KbFactory) -> None:
    embedder = CountingEmbedder()
    kb = _kb(make_kb, embedder)
    _person(kb, "Ada Lovelace")
    _person(kb, "Grace Hopper")
    kb.reindex()
    embedder.calls.clear()

    assert kb.reindex(force=True) == 2
    assert len(embedder.calls) == 2


def test_concept_filter_only_considers_that_concept(make_kb: KbFactory) -> None:
    embedder = CountingEmbedder()
    kb = _kb(make_kb, embedder)
    _person(kb, "Ada Lovelace")
    org = kb.create_entity("Organization", author=AUTHOR).id
    kb.assert_literal(org, "Organization.name", "Analytical Engines Ltd", "Text", AUTHOR)

    assert kb.reindex("Person") == 1
    assert kb.reindex() == 1
    assert embedder.calls[-1] == "Analytical Engines Ltd"


def test_a_plain_vector_upsert_clears_the_fingerprint(make_kb: KbFactory) -> None:
    embedder = CountingEmbedder()
    kb = _kb(make_kb, embedder)
    ada = _person(kb, "Ada Lovelace")
    grace = _person(kb, "Grace Hopper")
    kb.reindex()

    # A vector written without a fingerprint must never be trusted as current.
    kb.backend.vector_upsert("entity", ada, embedder.embed(["something else"])[0])
    assert set(_fingerprints(kb, [ada, grace])) == {grace}
    embedder.calls.clear()

    assert kb.reindex() == 1
    assert embedder.calls == ["Ada Lovelace"]


def test_vector_fingerprints_returns_only_known_ids(make_kb: KbFactory) -> None:
    kb = _kb(make_kb, CountingEmbedder())
    ada = _person(kb, "Ada Lovelace")
    kb.reindex()

    assert set(_fingerprints(kb, [ada, "missing", ada])) == {ada}
    assert _fingerprints(kb, []) == {}
    assert _fingerprints(kb, ["missing"]) == {}
    backend = kb.backend
    assert isinstance(backend, FingerprintedVectorBackend)
    assert backend.vector_fingerprints("assertion", [ada]) == {}


class _NoFingerprints:
    """A backend without the capability, like one written for an earlier release."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        if name in ("vector_fingerprints", "vector_upsert_fingerprinted"):
            raise AttributeError(name)
        return getattr(self._inner, name)


def test_backend_without_the_capability_re_embeds_every_time(make_kb: KbFactory) -> None:
    embedder = CountingEmbedder()
    kb = _kb(make_kb, embedder)
    _person(kb, "Ada Lovelace")
    _person(kb, "Grace Hopper")
    legacy = Ontology(_NoFingerprints(kb.backend), embedder=embedder)  # type: ignore[arg-type]
    assert not isinstance(legacy.backend, FingerprintedVectorBackend)

    assert legacy.reindex() == 2
    assert legacy.reindex() == 2
    assert len(embedder.calls) == 4


def test_backend_without_the_capability_and_no_text_embeds_nothing(
    make_kb: KbFactory,
) -> None:
    embedder = CountingEmbedder()
    kb = _kb(make_kb, embedder)
    kb.create_entity("Person", author=AUTHOR)
    legacy = Ontology(_NoFingerprints(kb.backend), embedder=embedder)  # type: ignore[arg-type]

    assert legacy.reindex() == 0
    assert embedder.calls == []


class Person(Concept):
    name: Text = Property(personal=True)  # type: ignore[assignment]
    city: Text | None = None


def test_erasure_removes_the_fingerprint(make_kb: KbFactory) -> None:
    """A fingerprint is a hash of personal text, so erasure removes it (ADR-0056)."""
    embedder = CountingEmbedder()
    kb = make_kb(
        FixedClock(datetime(2025, 1, 1, tzinfo=UTC)), SequentialIdProvider(), embedder=embedder
    )
    if not isinstance(kb.backend, RedactionBackend):
        pytest.skip("backend does not implement the redaction capability")
    admin = "admin@example.com"
    kb.create_principal(admin, kind="human", default_capability="admin")
    kb.apply_schema(compile_schema("default", 1, Person), admin)
    kb.enable_redaction(admin)
    eid = kb.create_entity("Person", author=admin).id
    kb.assert_literal(eid, "Person.name", "Ada Lovelace", "Text", admin)
    kb.assert_literal(eid, "Person.city", "London", "Text", admin)
    other = kb.create_entity("Person", author=admin).id
    kb.assert_literal(other, "Person.name", "Grace Hopper", "Text", admin)
    kb.reindex()
    before = _fingerprints(kb, [eid, other])

    kb.erase_subject(eid, actor=admin, reason="REQ-1")

    after = _fingerprints(kb, [eid, other])
    assert eid not in after
    assert after[other] == before[other]
    # The erased entity's remaining text is re-embedded on the next reindex.
    embedder.calls.clear()
    assert kb.reindex() == 1
    assert embedder.calls == ["London"]


def test_erased_fingerprint_bytes_are_not_in_the_database_file(make_kb: KbFactory) -> None:
    """The fingerprint row is deleted before the erasure compacts the file (ADR-0056 §4)."""
    kb = make_kb(
        FixedClock(datetime(2025, 1, 1, tzinfo=UTC)),
        SequentialIdProvider(),
        embedder=CountingEmbedder(),
    )
    if not isinstance(kb.backend, RedactionBackend):
        pytest.skip("backend does not implement the redaction capability")
    path = make_kb.last_path
    admin = "admin@example.com"
    kb.create_principal(admin, kind="human", default_capability="admin")
    kb.apply_schema(compile_schema("default", 1, Person), admin)
    kb.enable_redaction(admin)
    eid = kb.create_entity("Person", author=admin).id
    kb.assert_literal(eid, "Person.name", "Ada Lovelace", "Text", admin)
    kb.reindex()
    fingerprint = _fingerprints(kb, [eid])[eid]

    kb.erase_subject(eid, actor=admin, reason="REQ-1")

    assert _fingerprints(kb, [eid]) == {}
    kb.backend.close()
    for candidate in path.parent.glob(path.name + "*"):
        assert fingerprint.encode() not in candidate.read_bytes(), candidate.name


def test_backend_without_the_capability_skips_zero_vectors(make_kb: KbFactory) -> None:
    """KI-120 applies on the fallback path too: nothing to embed, nothing stored."""
    embedder = CountingEmbedder()
    kb = _kb(make_kb, embedder)
    ada = _person(kb, "Ada Lovelace")
    _person(kb, "!!!")
    legacy = Ontology(_NoFingerprints(kb.backend), embedder=embedder)  # type: ignore[arg-type]

    assert legacy.reindex() == 1
    hits = legacy.query("Person").semantic("Ada Lovelace").all()
    assert [h.id for h in hits] == [ada]
