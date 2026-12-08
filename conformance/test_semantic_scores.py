"""Conformance vectors: similarity scores and thresholds for semantic queries (ADR-0058)."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from fractions import Fraction

import pytest

from conformance.conftest import KbFactory
from ontolith import FixedClock, Ontology
from ontolith.core.embedder import LookupEmbedder
from ontolith.core.errors import ValidationError
from ontolith.query import ScoredEntity

AUTHOR = "alice@example.com"
# Unit vectors; the query is [1, 0, 0]. Cosine similarity: Ada 1.0, Linus 0.6, Grace 0.0.
VECTORS = {
    "Ada": [1.0, 0.0, 0.0],
    "Linus": [0.6, 0.8, 0.0],
    "Grace": [0.0, 1.0, 0.0],
    "query": [1.0, 0.0, 0.0],
}


def _kb(make_kb: KbFactory, default: list[float] | None = None) -> Ontology:
    kb = make_kb(embedder=LookupEmbedder(VECTORS, dim=3, default=default))
    kb.create_principal(AUTHOR, kind="human", default_capability="write")
    return kb


def _person(kb: Ontology, name: str, *, confidence: float | None = None) -> str:
    eid = kb.create_entity("Person", author=AUTHOR).id
    kb.assert_literal(eid, "Person.name", name, "Text", AUTHOR, confidence=confidence)
    return eid


def _three(kb: Ontology) -> dict[str, str]:
    ids = {name: _person(kb, name) for name in ("Grace", "Ada", "Linus")}
    kb.reindex()
    return ids


def test_scored_returns_similarity_and_distance_closest_first(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    ids = _three(kb)

    scored = kb.query("Person").semantic("query").scored()

    assert [s.entity.id for s in scored] == [ids["Ada"], ids["Linus"], ids["Grace"]]
    assert all(isinstance(s, ScoredEntity) for s in scored)
    assert [s.similarity for s in scored] == pytest.approx([1.0, 0.6, 0.0], abs=1e-6)
    assert [s.distance for s in scored] == pytest.approx(
        [0.0, math.sqrt(0.8), math.sqrt(2)], abs=1e-6
    )


def test_scored_matches_all(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    _three(kb)
    query = kb.query("Person").semantic("query", min_similarity=0.5).limit(5)

    assert [s.entity for s in query.scored()] == query.all()


def test_min_similarity_filters_below_threshold(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    ids = _three(kb)

    results = kb.query("Person").semantic("query", min_similarity=0.5).all()

    assert [e.id for e in results] == [ids["Ada"], ids["Linus"]]
    # Embeddings are stored as 32-bit floats, so a score is exact only to
    # about 1e-6: thresholds here stay clear of Linus's 0.6.
    assert kb.query("Person").semantic("query", min_similarity=0.59).count() == 2
    assert kb.query("Person").semantic("query", min_similarity=0.61).count() == 1


def test_min_similarity_applies_before_limit_and_with_where(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    ids = _three(kb)

    limited = kb.query("Person").semantic("query", min_similarity=0.5).limit(1).all()
    assert [e.id for e in limited] == [ids["Ada"]]

    where = kb.query("Person").where(name="Linus").semantic("query", min_similarity=0.5).scored()
    assert [s.entity.id for s in where] == [ids["Linus"]]
    assert where[0].similarity == pytest.approx(0.6, abs=1e-6)


def test_scores_stay_paired_after_confidence_filter(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    _person(kb, "Ada", confidence=0.2)
    linus = _person(kb, "Linus", confidence=0.9)
    kb.reindex()

    scored = kb.query("Person").semantic("query").min_confidence(0.5).scored()

    assert [s.entity.id for s in scored] == [linus]
    assert scored[0].similarity == pytest.approx(0.6, abs=1e-6)


def test_threshold_without_limit_is_not_capped_at_the_default_window(make_kb: KbFactory) -> None:
    """Without a threshold, an unlimited semantic query considers the 200
    nearest embeddings. A threshold bounds the result itself, so all 210
    matches come back."""
    kb = _kb(make_kb, default=[1.0, 0.0, 0.0])
    for i in range(210):
        _person(kb, f"person-{i}")
    kb.reindex()

    assert len(kb.query("Person").semantic("query").all()) == 200
    assert len(kb.query("Person").semantic("query", min_similarity=0.9).all()) == 210


@pytest.mark.parametrize("bad", [1.5, -1.01, math.nan, math.inf, True, "0.5", 10**400])
def test_invalid_min_similarity_is_rejected(make_kb: KbFactory, bad: object) -> None:
    kb = _kb(make_kb)
    with pytest.raises(ValidationError, match="min_similarity"):
        kb.query("Person").semantic("query", min_similarity=bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("good", [Fraction(1, 2), 0])
def test_other_real_numbers_are_accepted(make_kb: KbFactory, good: object) -> None:
    kb = _kb(make_kb)
    _three(kb)
    assert kb.query("Person").semantic("query", min_similarity=good).count() >= 2  # type: ignore[arg-type]


def test_min_similarity_composes_with_as_of(make_kb: KbFactory) -> None:
    clock = FixedClock(datetime(2025, 1, 1, tzinfo=UTC))
    kb = make_kb(clock, embedder=LookupEmbedder(VECTORS, dim=3))
    kb.create_principal(AUTHOR, kind="human", default_capability="write")
    ada = _person(kb, "Ada")
    before_linus = clock.now()
    clock.advance(days=1)
    _person(kb, "Linus")
    kb.reindex()

    now = kb.query("Person").semantic("query", min_similarity=0.5).all()
    then = kb.as_of(before_linus).query("Person").semantic("query", min_similarity=0.5).scored()

    assert len(now) == 2
    assert [s.entity.id for s in then] == [ada]
    assert then[0].similarity == pytest.approx(1.0, abs=1e-6)


def test_boundary_thresholds_are_accepted(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    _three(kb)
    assert kb.query("Person").semantic("query", min_similarity=-1).count() == 3
    assert kb.query("Person").semantic("query", min_similarity=1).count() == 1


def test_scored_without_semantic_is_rejected(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    with pytest.raises(ValidationError, match="semantic"):
        kb.query("Person").scored()
