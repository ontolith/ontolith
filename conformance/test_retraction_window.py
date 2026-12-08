"""Conformance vectors: retraction never inverts a validity window (KI-119).

Retraction closes an open window at the retraction time. For an assertion
whose valid_from is still in the future, that used to leave
valid_to < valid_from. Every retraction path now closes at the later of
the retraction time and valid_from, so a future-dated assertion retracted
before it starts ends with a zero-length window: it was never valid.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from conformance.conftest import KbFactory
from ontolith import FixedClock, Ontology, SequentialIdProvider
from ontolith.core import Assertion
from ontolith.schema import Concept, Property, Text, compile_schema
from ontolith.store.redaction import RedactionBackend

NOW = datetime(2025, 1, 1, tzinfo=UTC)
FUTURE = datetime(2026, 3, 1, tzinfo=UTC)
ADMIN = "admin@example.com"
BOT = "bot@example.com"
REVIEWER = "reviewer@example.com"


class Person(Concept):
    name: Text = Property(personal=True)  # type: ignore[assignment]
    city: Text | None = None


def _kb(make_kb: KbFactory) -> Ontology:
    kb = make_kb(FixedClock(NOW), SequentialIdProvider())
    kb.create_principal(ADMIN, kind="human", default_capability="admin")
    kb.create_principal(BOT, kind="ai", owner=ADMIN, default_capability="propose")
    kb.create_principal(REVIEWER, kind="human", default_capability="review")
    kb.apply_schema(compile_schema("default", 1, Person), ADMIN)
    return kb


def _stored(kb: Ontology, assertion_id: str) -> Assertion:
    stored = kb.backend.get_assertion(assertion_id)
    assert stored is not None
    return stored


def _assert_window_sound(a: Assertion) -> None:
    assert a.valid_from is not None and a.valid_to is not None
    assert a.valid_to >= a.valid_from


def test_retracting_a_future_dated_assertion_does_not_invert_its_window(
    make_kb: KbFactory,
) -> None:
    kb = _kb(make_kb)
    eid = kb.create_entity("Person", ADMIN).id
    a = kb.assert_literal(eid, "Person.city", "Lisbon", "Text", ADMIN, valid_from=FUTURE)

    kb.retract(a.id, ADMIN)

    stored = _stored(kb, a.id)
    assert stored.status == "retracted"
    assert stored.valid_to == FUTURE  # zero-length: never valid
    _assert_window_sound(stored)
    assert kb.as_of(FUTURE + timedelta(days=1)).assertions(subject=eid) == []


def test_review_accepted_retraction_does_not_invert_its_window(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    eid = kb.create_entity("Person", ADMIN).id
    a = kb.assert_literal(eid, "Person.city", "Lisbon", "Text", ADMIN, valid_from=FUTURE)

    proposal, _ = kb.retract(a.id, BOT)
    assert proposal.state == "require_review"
    kb.accept_proposal(proposal.id, REVIEWER)

    stored = _stored(kb, a.id)
    assert stored.status == "retracted"
    assert stored.valid_to == FUTURE
    _assert_window_sound(stored)


def test_contradiction_loser_does_not_invert_its_window(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    eid = kb.create_entity("Person", ADMIN).id
    winner = kb.assert_literal(eid, "Person.city", "Lisbon", "Text", ADMIN, valid_from=FUTURE)
    loser = kb.assert_literal(eid, "Person.city", "Porto", "Text", ADMIN, valid_from=FUTURE)
    contradiction = kb.backend.get_open_contradiction("default", eid, "Person.city")
    assert contradiction is not None

    kb.resolve_contradiction(contradiction.id, winner.id, REVIEWER)

    stored = _stored(kb, loser.id)
    assert stored.status == "retracted"
    assert stored.valid_to == FUTURE
    _assert_window_sound(stored)


def test_retracting_a_started_assertion_still_closes_at_retraction_time(
    make_kb: KbFactory,
) -> None:
    """The ordinary case is unchanged: a window already under way closes now."""
    kb = _kb(make_kb)
    eid = kb.create_entity("Person", ADMIN).id
    a = kb.assert_literal(eid, "Person.city", "Lisbon", "Text", ADMIN)
    clock = kb.clock
    assert isinstance(clock, FixedClock)
    clock.advance(days=10)

    kb.retract(a.id, ADMIN)

    assert _stored(kb, a.id).valid_to == NOW + timedelta(days=10)


def test_erasure_does_not_invert_a_future_dated_window(make_kb: KbFactory) -> None:
    kb = _kb(make_kb)
    if not isinstance(kb.backend, RedactionBackend):
        pytest.skip("backend does not implement the redaction capability")
    kb.enable_redaction(ADMIN)
    eid = kb.create_entity("Person", ADMIN).id
    future = kb.assert_literal(eid, "Person.name", "Ada", "Text", ADMIN, valid_from=FUTURE)
    # One hour after NOW, written at UTC-5: as text it sorts before NOW
    # ("2024-12-31T20:00..." < "2025-01-01..."), so this only passes if the
    # backend compares instants rather than strings.
    soon = datetime(2024, 12, 31, 20, tzinfo=timezone(timedelta(hours=-5)))
    other = kb.create_entity("Person", ADMIN).id
    shifted = kb.assert_literal(other, "Person.name", "Bo", "Text", ADMIN, valid_from=soon)
    started = kb.assert_literal(eid, "Person.name", "Ada L.", "Text", ADMIN)

    kb.erase_subject(eid, actor=ADMIN, reason="REQ-1")
    kb.erase_subject(other, actor=ADMIN, reason="REQ-2")

    stored = _stored(kb, future.id)
    assert stored.status == "retracted"
    assert stored.valid_to == FUTURE
    _assert_window_sound(stored)
    shifted_stored = _stored(kb, shifted.id)
    assert shifted_stored.valid_to == soon
    _assert_window_sound(shifted_stored)
    assert _stored(kb, started.id).valid_to == NOW
