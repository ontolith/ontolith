"""Conformance vectors: text with nothing to embed (issue #217).

The Embedder contract lets a text with no extractable signal (e.g. "" or
"!!!" for HashingEmbedder) embed to the zero vector. The zero vector is at
L2 distance 1 from every unit vector, so it would score a meaningless 0.5
cosine similarity against everything. A semantic query whose text embeds to
zero is refused, and reindex() never stores a zero vector.
"""

from __future__ import annotations

import pytest

from conformance.conftest import KbFactory
from ontolith import Ontology
from ontolith.core.embedder import HashingEmbedder
from ontolith.core.errors import ValidationError

AUTHOR = "alice@example.com"


def _kb(make_kb: KbFactory) -> Ontology:
    kb = make_kb(embedder=HashingEmbedder())
    kb.create_principal(AUTHOR, kind="human", default_capability="write")
    return kb


def _person(kb: Ontology, name: str) -> str:
    eid = kb.create_entity("Person", author=AUTHOR).id
    kb.assert_literal(eid, "Person.name", name, "Text", AUTHOR)
    return eid


@pytest.mark.parametrize("text", ["", "   ", "!!!", "-- ?"])
def test_semantic_query_with_nothing_to_embed_is_refused(make_kb: KbFactory, text: str) -> None:
    kb = _kb(make_kb)
    _person(kb, "Ada Lovelace")
    kb.reindex()

    with pytest.raises(ValidationError, match="nothing to embed"):
        kb.query("Person").semantic(text).all()
    with pytest.raises(ValidationError, match="nothing to embed"):
        kb.query("Person").semantic(text, min_similarity=0.4).scored()


def test_reindex_skips_entity_whose_text_has_nothing_to_embed(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    ada = _person(kb, "Ada Lovelace")
    _person(kb, "!!!")

    assert kb.reindex() == 1
    # Unchanged on the second call (ADR-0060); the tokenless entity is
    # looked at again but still not counted.
    assert kb.reindex() == 0

    # The tokenless entity never enters the index, so it can't sit at 0.5
    # similarity to every query.
    hits = kb.query("Person").semantic("Ada Lovelace").scored()
    assert [h.entity.id for h in hits] == [ada]
