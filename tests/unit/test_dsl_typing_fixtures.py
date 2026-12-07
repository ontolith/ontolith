"""The #189 typing fixtures also compile at runtime to the expected relations."""

from __future__ import annotations

from tests.typing import dsl_refs, dsl_refs_eager


def test_lazy_annotations_fixture_compiles() -> None:
    person = dsl_refs.SCHEMA.concepts["Person"]
    assert person.relations["employer"].target_concept == "Organization"
    assert person.relations["employer"].temporality == "time_varying"
    assert person.relations["manager"].target_concept == "Person"
    assert person.relations["manager"].required is False
    org = dsl_refs.SCHEMA.concepts["Organization"]
    assert org.relations["employees"].cardinality == "many"


def test_eager_annotations_fixture_compiles() -> None:
    person = dsl_refs_eager.SCHEMA.concepts["Person"]
    assert person.relations["employer"].target_concept == "Organization"
    assert person.relations["manager"].target_concept == "Person"
