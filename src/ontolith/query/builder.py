"""Query builder for fluent entity retrieval.

Per SPEC §12.2: Query builder provides .where() filtering and traversal.
SPEC §11.3 additionally names semantic (vector) search — see .semantic().
"""

import math
import numbers
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ontolith.core import Embedder, Entity
from ontolith.core.errors import ValidationError
from ontolith.store.base import BulkEntityBackend, StorageBackend

# Ranking algorithm (ADR-0020 amendment): vector-search-first, symbolic-intersect.
# .semantic() overfetches 10x the caller's .limit() (or 10x this default if no
# .limit() was set), capped at _MAX_OVERFETCH, before intersecting with
# .where() and applying confidence/trust filters — bounded cost beats
# exactness for a p95 budget, at the cost of a true symbolic match ranked
# below the overfetch window in the global vector ranking being missed.
_DEFAULT_OVERFETCH = 20
_OVERFETCH_MULTIPLIER = 10
_MAX_OVERFETCH = 1000

_LOOKUP_OPERATORS = frozenset({"contains", "gt", "lt", "gte", "lte"})
_RANGE_OPERATORS = frozenset({"gt", "lt", "gte", "lte"})
_RANGE_VALUE_TYPES = frozenset({"Integer", "Float"})
"""value_type_of() results .where()'s __gt/__lt/__gte/__lte accept (KI-039).
value_lit is always stored as TEXT (SPEC §12.2), so an ordering comparison
needs CAST(value_lit AS REAL) — correct for Integer/Float, silently wrong
for anything else (a Text-typed predicate would compare nonsense; a
Date-typed one happens to sort correctly as a string today, but not as a
number, which isn't worth the inconsistency of special-casing). Restricting
to this set means a predicate the schema doesn't declare, declares as
non-numeric, or resolves to a relation (SchemaIR.value_type_of() returns
None for a RelationDef) all fail loudly via ValidationError instead of
silently producing a wrong or nonsensical comparison."""

_CANDIDATE_HINT_MAX = 1000
"""Ceiling on how large a `.where()`/`.semantic()`-narrowed candidate set can
be before it's passed down as `entities_meeting_confidence`/
`entities_meeting_trust`'s optional `candidate_ids` hint (KI-037). Measured
on SQLite: narrowing is a clear win through several thousand candidates
against a 50k-entity concept, and a measured regression past ~15-25k (the
JSON-encoded `IN`-subquery itself becomes the bottleneck) — this constant
keeps real margin below that crossover. Matches `_MAX_OVERFETCH` so a
`.semantic()`-narrowed set is always within range; a `.where()`-narrowed set
on a low-selectivity predicate can still exceed it, in which case the hint
is simply not passed (safe — see `_apply_confidence_trust_filters`)."""


@dataclass(frozen=True)
class ScoredEntity:
    """An entity returned by a semantic query, with how close it matched (ADR-0058).

    Attributes:
        entity: The matching entity.
        similarity: Cosine similarity to the query text, in [-1, 1]; higher
            is closer. Computed as `1 - distance**2 / 2`, which holds because
            embedders return unit-normalized vectors.
        distance: The backend's L2 distance between the two embeddings;
            lower is closer.
    """

    entity: Entity
    similarity: float
    distance: float


def _similarity(distance: float) -> float:
    """Cosine similarity from L2 distance between unit vectors, clamped to [-1, 1]."""
    return max(-1.0, min(1.0, 1.0 - distance * distance / 2.0))


class QueryBuilder:
    """Fluent query interface for entities.

    Example:
        >>> kb.query(Person).where(name="Ada Lovelace")
        >>> kb.as_of("2025-01-01").query(Person).where(employer="org-123")
        >>> kb.query(Person).semantic("a computer scientist").limit(5).all()
    """

    def __init__(
        self,
        backend: StorageBackend,
        namespace: str,
        concept: str,
        as_of_time: datetime | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        """Initialize query builder.

        Args:
            backend: Storage backend for retrieval
            namespace: Namespace to query in
            concept: Concept to filter by
            as_of_time: If set, applies bitemporal filter to all queries
            embedder: Embedder used to embed .semantic() query text. Required
                only if .semantic() is called.
        """
        self._backend = backend
        self._namespace = namespace
        self._concept = concept
        self._filters: dict[tuple[str, str], Any] = {}
        self._as_of_time = as_of_time
        self._embedder = embedder
        self._semantic_text: str | None = None
        self._min_similarity: float | None = None
        self._min_confidence: float | None = None
        self._trust_at_least: int | None = None
        self._limit: int | None = None
        self._include_flagged: bool = False
        self._include_history: bool = False

    def where(self, **kwargs: Any) -> "QueryBuilder":
        """Add filters to the query.

        Plain keys are equality checks against the concept's own predicates
        — both literal properties (`name="Ada Lovelace"`) and relations,
        where the value is compared against the relation's target entity id
        (`employer="org-123"`). A closed set of double-underscore ("dunder")
        lookup-operator suffixes is also recognized (KI-039):
        `__contains` (substring match, literal properties only) and
        `__gt`/`__lt`/`__gte`/`__lte` (numeric range, restricted to
        predicates the active schema declares `Integer` or `Float` — see
        `_RANGE_VALUE_TYPES`'s docstring for why). Calling `.where()` more
        than once with the same key AND the same operator overwrites the
        earlier value (last call wins), matching plain equality's existing
        behavior; different operators on the same property compose as AND
        (e.g. `.where(age__gte=18, age__lt=65)`). Multi-hop relation
        traversal (a hypothetical `employer__name=`, ADR-0027) and any
        dunder suffix outside this closed operator set are still rejected
        outright — they never matched anything before KI-030 fixed that.

        Args:
            **kwargs: Property/relation filters as keyword arguments,
                optionally suffixed with a recognized lookup operator

        Returns:
            Self for chaining

        Raises:
            ValidationError: A filter key uses relation-traversal or an
                unrecognized dunder suffix, or a `__gt`/`__lt`/`__gte`/
                `__lte` filter targets a non-numeric (or relation, or
                undeclared) predicate, or its value doesn't parse as a
                number.
        """
        for key, value in kwargs.items():
            prop, operator = self._parse_filter_key(key)
            if operator in _RANGE_OPERATORS:
                value = self._coerce_range_value(prop, operator, value)
            elif operator == "contains" and not isinstance(value, str):
                raise ValidationError(f"where({prop}__contains={value!r}) requires a string value")
            self._filters[(prop, operator)] = value
        return self

    def _parse_filter_key(self, key: str) -> tuple[str, str]:
        """Split a `.where()` kwarg key into `(property, operator)` (KI-039).

        No `__` means plain equality (`"eq"`). A recognized lookup-operator
        suffix (see `_LOOKUP_OPERATORS`) splits the key into the property
        and that operator. Anything else — an unrecognized suffix, more than
        one `__` in the key (multi-hop relation traversal), or an empty
        property name (a key that IS just the operator suffix, e.g.
        `__contains`) — raises.
        """
        if "__" not in key:
            return key, "eq"
        prop, _, suffix = key.rpartition("__")
        if suffix not in _LOOKUP_OPERATORS or "__" in prop or not prop:
            raise ValidationError(
                f"where({key}=...) is not supported: recognized lookup operators are "
                f"{sorted(_LOOKUP_OPERATORS)} (KI-039); relation traversal (e.g. "
                "employer__name, ADR-0027) is still not implemented. Filter on this "
                "concept's own properties or a relation's target id directly with "
                "equality (e.g. employer=<id>)."
            )
        return prop, suffix

    def _coerce_range_value(self, prop: str, operator: str, value: Any) -> float:
        """Validate and convert a `__gt`/`__lt`/`__gte`/`__lte` value (KI-039).

        Validates against the schema effective at `.as_of()`'s pinned time,
        not today's, when this query is bitemporally pinned (SPEC §11.4) —
        a predicate retyped since `t` must be judged by what it was
        declared at `t`, the same way `AsOfView.schema()` already resolves
        (KI-019).

        Raises:
            ValidationError: No schema was registered (as of the relevant
                time) for this namespace, the predicate isn't declared in
                it, it's declared with a non-`Integer`/`Float` value_type
                (including relations, which have none), or `value` doesn't
                parse as a number.
        """
        qualified = f"{self._concept}.{prop}"
        schema = (
            self._backend.get_schema_at(self._namespace, self._as_of_time)
            if self._as_of_time is not None
            else self._backend.get_schema(self._namespace)
        )
        value_type = schema.value_type_of(qualified) if schema is not None else None
        if value_type not in _RANGE_VALUE_TYPES:
            detail = (
                "no schema is registered for this namespace"
                if schema is None
                else f"got value_type={value_type!r}"
            )
            raise ValidationError(
                f"where({prop}__{operator}=...) requires {qualified!r} to be declared "
                f"Integer or Float in the active schema (KI-039) — {detail}."
            )
        # bool is a subclass of int, so float(True) == 1.0 would otherwise
        # silently accept a boolean as if it were a real numeric filter.
        if isinstance(value, bool):
            raise ValidationError(f"where({prop}__{operator}={value!r}) is not a number")
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"where({prop}__{operator}={value!r}) is not a number") from exc

    def semantic(self, text: str, *, min_similarity: float | None = None) -> "QueryBuilder":
        """Rank results by vector similarity to `text` (SPEC §11.3).

        Results are embedded entities (see `Ontology.reindex()`) ranked by
        ascending distance to `text`'s embedding. Combine with `.where()` to
        intersect with symbolic filters, preserving vector rank order.

        Combined with `.as_of()`: an entity that didn't exist yet at that
        point in time is excluded (KI-058), but the ranking itself is not
        bitemporal — the vector index holds one embedding per entity, as of
        whenever `Ontology.reindex()` was last called, with no historical
        versions. Results are always ranked by an entity's *current*
        embedded content, never its content as it stood at `as_of_time`.

        Use `.scored()` instead of `.all()` to get each entity's similarity
        (ADR-0058).

        Args:
            text: Query text, embedded via this builder's Embedder.
            min_similarity: If set, keep only entities whose cosine similarity
                to `text` is at or above this value, in [-1, 1]. Applied
                before `.where()`, the confidence/trust filters and
                `.limit()`. Without `.limit()`, a threshold query considers
                up to the 1,000 nearest embeddings rather than the default
                200. Embeddings are stored as 32-bit floats, so a score is
                exact only to about 1e-6; avoid relying on equality at the
                threshold.

        Returns:
            Self for chaining

        Raises:
            ValidationError: `min_similarity` is not a finite number in [-1, 1].
        """
        floor: float | None = None
        if min_similarity is not None:
            # numbers.Real admits numpy scalars and Fraction (not Decimal);
            # bool is excluded explicitly. float() can overflow for a huge int.
            try:
                if isinstance(min_similarity, bool) or not isinstance(min_similarity, numbers.Real):
                    raise TypeError
                floor = float(min_similarity)
            except (TypeError, ValueError, OverflowError):
                floor = math.nan
            if not math.isfinite(floor) or not -1.0 <= floor <= 1.0:
                raise ValidationError(
                    f"min_similarity must be a number between -1 and 1, got {min_similarity!r}"
                )
        self._semantic_text = text
        self._min_similarity = floor
        return self

    def min_confidence(self, threshold: float) -> "QueryBuilder":
        """Keep only entities with at least one qualifying assertion at or
        above `threshold` confidence.

        Current-state (no `.as_of()`): `active` by default, also `flagged`
        when `.include_flagged()` is set and/or `superseded`/`retracted`
        when `.include_history()` is set (KI-093). Under `.as_of(t)`, the
        qualifying set is never restricted to `active` in the first place —
        it already includes a `superseded` assertion valid at `t` regardless
        of status now, so `.include_history()` has nothing to add *there*.
        `.include_flagged()` still applies (excludes `flagged` unless set,
        reconstructed point-in-time from the event log, KI-097 — same as
        `.where()`'s own `as_of` handling). A `retracted` assertion is the
        one exception (ADR-0049, KI-095): `as_of(t)` additionally excludes
        it once its own retraction event's assertion-time has passed, and
        `.include_history()` is what opts back into seeing it.

        An entity with only `confidence=None` assertions does not pass —
        None never satisfies a numeric threshold (ADR-0004). Independent of
        `.trust_at_least()`: the qualifying assertion need not be the same
        one for both filters. Respects `.as_of()` (KI-036): if this query
        is pinned to a point in time, the qualifying assertion must have
        been valid at that time, not merely currently active.

        Args:
            threshold: Minimum confidence, 0.0-1.0.

        Returns:
            Self for chaining
        """
        self._min_confidence = threshold
        return self

    def trust_at_least(self, level: int) -> "QueryBuilder":
        """Keep only entities with at least one qualifying assertion whose
        *effective* trust_level >= `level`.

        Current-state (no `.as_of()`): `active` by default, also `flagged`
        when `.include_flagged()` is set and/or `superseded`/`retracted`
        when `.include_history()` is set (KI-093). Under `.as_of(t)`,
        `.include_flagged()` still applies (excludes `flagged`
        point-in-time, KI-097, not by current status) and
        `.include_history()` has nothing to add for a `superseded`
        assertion — but does for a `retracted` one (ADR-0049, KI-095),
        same as `.min_confidence()`'s identical carve-out above.

        "Effective" (KI-047): for an assertion made under delegation
        (`acting_as` set), this is `min(author.trust_level,
        acting_as.trust_level)` — the same effective-trust formula
        `govern/policy.py` already uses to decide whether to auto-accept
        that same assertion, by analogy with SPEC §8.4's capability rule
        ("effective capability is min(author, acting_as)") — not the
        author's raw trust_level alone. For a non-delegated assertion it's
        simply the author's own trust_level.

        Respects `.as_of()` (KI-036) for which assertion counts as
        qualifying, the same way `.min_confidence()` does. Each principal's
        own trust_level is always its current value: no code path ever
        changes a principal's trust_level after creation, so there is no
        historical value to reconstruct — "as of t" and "now" are the same
        number by construction, and the same holds for the `min()` this
        method now takes of two such principals' trust levels.

        Args:
            level: Minimum effective trust level, 0-10.

        Returns:
            Self for chaining
        """
        self._trust_at_least = level
        return self

    def limit(self, n: int) -> "QueryBuilder":
        """Cap the number of entities `.all()` returns.

        Args:
            n: Maximum number of results.

        Returns:
            Self for chaining
        """
        self._limit = n
        return self

    def include_flagged(self) -> "QueryBuilder":
        """Also match `.where()` filters against `flagged` assertions
        (SPEC §11.2, §10.3, KI-081).

        By default a `.where()` filter matches only `active` assertions, so
        an entity whose only matching value sits on a flagged (contradicted)
        assertion is not returned. This opt-in widens the match set to
        `active` + `flagged`. It is a *match-set* widener, not a result-shape
        change — `.all()` still returns `list[Entity]`.

        No effect on a query with neither a `.where()` filter nor a
        `.min_confidence()`/`.trust_at_least()` floor — nothing to widen
        (KI-093: those floors are evaluated even when `.where()` is absent,
        so this flag is *not* a no-op just because `.where()` wasn't
        called — only when nothing downstream inspects assertion status at
        all).

        Does apply under `.as_of(t)`, for both `.where()` and, since
        KI-093, `.min_confidence()`/`.trust_at_least()` — but not by
        current status: `flagged` is reconstructed point-in-time from the
        `assertion_event` log (KI-097), so a query pinned to a `t` when an
        assertion *was* disputed correctly excludes it even after the
        dispute has since been resolved, and a `t` strictly before any
        dispute existed still includes an otherwise-undisputed value, even
        though the same assertion is `flagged` right now.

        Returns:
            Self for chaining
        """
        self._include_flagged = True
        return self

    def include_history(self) -> "QueryBuilder":
        """Also match `.where()` filters against `superseded` and
        `retracted` assertions (SPEC §11.2, KI-081).

        By default a `.where()` filter matches only `active` assertions.
        This opt-in widens the current-state match set to also include
        assertions a later write superseded or a `retract()` withdrew — so
        `kb.query(Person).where(name="Ada").include_history()` returns a
        person whose name *was* "Ada" even if it isn't now. Combine with
        `.include_flagged()` to widen to every status.

        Like `.include_flagged()`, a match-set widener, not a result-shape
        change: `.all()` returns `list[Entity]`, with no per-entity
        timeline attached. Also widens `.min_confidence()`/
        `.trust_at_least()` (KI-093) the same way it widens `.where()` —
        see `.include_flagged()`'s docstring for why this means it is
        *not* a no-op just because `.where()` wasn't called.

        Under `.as_of(t)`, mostly no effect, but not entirely (ADR-0049,
        KI-095): the `as_of` branch never restricts matches to `active` in
        the first place — it excludes only `flagged` (itself gated behind
        `.include_flagged()`) — so a `superseded` assertion whose validity
        window covers `t` already matches there regardless of this opt-in.
        A `retracted` assertion is different: `as_of(t)` additionally
        excludes it once its own retraction event's assertion-time has
        passed (`t` is at or after when the retraction was recorded) —
        `.include_history()` opts back out of *that* exclusion, the one
        thing it does on the `as_of` path. True for both the `.where()`
        path and, since KI-093, the confidence/trust floors.

        Returns:
            Self for chaining
        """
        self._include_history = True
        return self

    def all(self) -> list[Entity]:
        """Execute query and return all matching entities.

        Returns:
            List of matching entities (may be empty)
        """
        return [entity for entity, _ in self._execute()]

    def scored(self) -> list[ScoredEntity]:
        """Execute a semantic query and return each entity with its score (ADR-0058).

        Same entities, in the same order, as `.all()`.

        Returns:
            One `ScoredEntity` per match, closest first.

        Raises:
            ValidationError: `.semantic()` was not called on this builder.
        """
        if self._semantic_text is None:
            raise ValidationError("scored() requires semantic(); call .semantic(text) first")
        results = []
        for entity, distance in self._execute():
            assert distance is not None  # every semantic candidate carries one
            results.append(
                ScoredEntity(entity=entity, similarity=_similarity(distance), distance=distance)
            )
        return results

    def _execute(self) -> list[tuple[Entity, float | None]]:
        """Run the query: candidates, confidence/trust filters, then limit.

        Each entity is paired with its vector distance on a semantic query,
        or None otherwise.
        """
        candidates = self._base_candidates()
        kept = self._apply_confidence_trust_filters([entity for entity, _ in candidates])
        if len(kept) != len(candidates):
            kept_ids = {entity.id for entity in kept}
            candidates = [pair for pair in candidates if pair[0].id in kept_ids]
        if self._limit is not None:
            candidates = candidates[: self._limit]
        return candidates

    def _base_candidates(self) -> list[tuple[Entity, float | None]]:
        """Resolve the pre-confidence/trust/limit candidate list."""
        if self._semantic_text is not None:
            return list(self._semantic_candidates())
        return [(entity, None) for entity in self._symbolic_candidates()]

    def _symbolic_candidates(self) -> list[Entity]:
        """Candidates for a query without `.semantic()`."""
        if not self._filters:
            return self._backend.entities(
                namespace=self._namespace,
                concept=self._concept,
                as_of_time=self._as_of_time,
            )
        return self._backend.entities_where(
            namespace=self._namespace,
            concept=self._concept,
            predicate_filters=self._qualified_filters(),
            as_of_time=self._as_of_time,
            include_flagged=self._include_flagged,
            include_history=self._include_history,
        )

    def _qualified_filters(self) -> list[tuple[str, str, Any]]:
        """Push .where() filters to the backend as `(full_predicate, operator,
        value)` triples: `("name", "eq")` -> `("Concept.name", "eq", ...)`.

        A list, not a dict (KI-039): two different operators can target the
        same predicate (e.g. `age__gte` and `age__lt`), which a
        predicate-keyed dict couldn't represent.
        """
        return [
            (f"{self._concept}.{prop}", operator, value)
            for (prop, operator), value in self._filters.items()
        ]

    def _semantic_candidates(self) -> list[tuple[Entity, float]]:
        """Vector-search-first ranking, optionally intersected with .where().

        Overfetches from the vector index, then (if .where() is also set)
        intersects with the symbolic matches while preserving vector rank
        order — a true symbolic match ranked below the overfetch window in
        the global vector ranking is missed (see the module-level comment).

        Raises:
            ValidationError: No Embedder was configured on this QueryBuilder,
                or the query text has nothing to embed (its embedding is the
                zero vector, e.g. "" or punctuation only).

        Note (KI-058, found exposing `.as_of()` through MCP for the first
        time — no prior interface combined the two): this only closes the
        "entity didn't exist yet at `as_of_time`" gap, via the same
        `created_at <= as_of_time` check `.entities()` already applies. It
        does NOT make semantic search itself bitemporal — the vector index
        holds one embedding per entity, generated at whatever point
        `Ontology.reindex()` was last called, with no historical versions.
        `.semantic()` combined with `.as_of()` therefore always ranks by
        the entity's *current* embedded content, never its content as it
        stood at `as_of_time` — a structural limitation of the vector
        index having no temporal dimension, not something this method can
        patch around.

        A related ceiling for `.semantic().where(...).include_flagged()` /
        `.include_history()` (KI-081): `Ontology.reindex()` embeds only
        *active* Text values and skips an entity with none, so an entity
        whose entire matching content is flagged/superseded/retracted is
        absent from the vector index and unreachable this way even though
        the pure-symbolic path (`_base_candidates`) would return it.
        """
        if self._embedder is None:
            raise ValidationError(
                "semantic() requires an Embedder; none was configured on this QueryBuilder"
            )
        assert self._semantic_text is not None

        query_vec = self._embedder.embed([self._semantic_text])[0]
        if not any(query_vec):
            # The Embedder contract maps text with no signal ("", "!!!") to
            # the zero vector, which sits at the same distance from every
            # unit vector: any ranking or score against it is meaningless
            # (#217).
            raise ValidationError(
                f"semantic() query text has nothing to embed: {self._semantic_text!r}"
            )
        if self._limit is None and self._min_similarity is not None:
            # ADR-0058: the threshold bounds the result, so the default
            # 200-candidate window would silently cut it short.
            overfetch = _MAX_OVERFETCH
        else:
            limit_val = self._limit if self._limit is not None else _DEFAULT_OVERFETCH
            overfetch = min(max(limit_val, _OVERFETCH_MULTIPLIER * limit_val), _MAX_OVERFETCH)
        ranked = self._backend.vector_search("entity", query_vec, overfetch)
        if self._min_similarity is not None:
            floor = self._min_similarity
            ranked = [(eid, d) for eid, d in ranked if _similarity(d) >= floor]
        distances = dict(ranked)
        ranked_ids = [entity_id for entity_id, _ in ranked]

        if self._filters:
            symbolic_ids = {
                e.id
                for e in self._backend.entities_where(
                    namespace=self._namespace,
                    concept=self._concept,
                    predicate_filters=self._qualified_filters(),
                    as_of_time=self._as_of_time,
                    include_flagged=self._include_flagged,
                    include_history=self._include_history,
                )
            }
            ranked_ids = [entity_id for entity_id in ranked_ids if entity_id in symbolic_ids]

        # No .where() to intersect with: the as_of-existence check ("did
        # this entity exist yet at as_of_time?") that entities_where() would
        # otherwise apply happens below instead, per-candidate against the
        # entity row the loop already fetches — not via a second full-concept
        # scan, which would cost O(concept size) per call regardless of the
        # (already-bounded) candidate count (KI-058 review, round 2: an
        # earlier version here did do a full entities(as_of_time=...) scan
        # and measured a 25x regression at 20k entities).
        # ADR-0059: one round trip for every candidate when the backend can,
        # instead of one get_entity() per id.
        if isinstance(self._backend, BulkEntityBackend):
            found = self._backend.get_entities(ranked_ids)
        else:
            found = {}
            for entity_id in ranked_ids:
                single = self._backend.get_entity(entity_id)
                if single is not None:
                    found[entity_id] = single
        entities = []
        for entity_id in ranked_ids:
            entity = found.get(entity_id)
            if (
                entity is not None
                and entity.namespace == self._namespace
                and entity.concept == self._concept
                and (self._as_of_time is None or entity.created_at <= self._as_of_time)
            ):
                entities.append((entity, distances[entity_id]))
        return entities

    def _apply_confidence_trust_filters(self, entities: list[Entity]) -> list[Entity]:
        """Apply .min_confidence()/.trust_at_least() as independent existential filters.

        Pushed down to the backend as a bulk `(namespace, concept)`-scoped
        lookup (KI-028) rather than one assertions()/get_principal() round
        trip per candidate entity — one SQL round trip per active filter,
        regardless of how many candidates `entities` holds or how large the
        concept is (an id-list-bound query wouldn't have that second
        property: a `WHERE id IN (...)` with one placeholder per candidate
        hits SQLite's bound-variable limit, and costs DuckDB per-parameter
        bind overhead, at real-world scale).

        When `.where()`/`.semantic()` already narrowed `entities` below the
        full concept, and that narrowed set is no larger than
        `_CANDIDATE_HINT_MAX`, the narrowed id set is also passed down as an
        optional `candidate_ids` hint (KI-037) — a backend MAY use it to
        scope the scan further (SQLite does); this is always safe even if
        ignored, since the result is re-intersected against `entities`
        below regardless. Not passed when `entities` *is* the full concept
        (no `.where()`/`.semantic()`, where the hint carries no benefit and
        SQLite would pay to encode it for nothing) or when it's narrowed but
        still large (a low-selectivity `.where()` predicate can match
        thousands of entities — past `_CANDIDATE_HINT_MAX`, encoding the
        hint costs more than the scan it would save; see that constant's
        docstring for the measured crossover).
        """
        if self._min_confidence is None and self._trust_at_least is None:
            return entities
        if not entities:
            return entities

        candidate_ids: frozenset[str] | None = None
        if (self._filters or self._semantic_text is not None) and len(
            entities
        ) <= _CANDIDATE_HINT_MAX:
            candidate_ids = frozenset(e.id for e in entities)

        qualifying_ids: set[str] | None = None

        if self._min_confidence is not None:
            qualifying_ids = self._backend.entities_meeting_confidence(
                self._namespace,
                self._concept,
                self._min_confidence,
                as_of_time=self._as_of_time,
                candidate_ids=candidate_ids,
                include_flagged=self._include_flagged,
                include_history=self._include_history,
            )

        if self._trust_at_least is not None:
            trust_ids = self._backend.entities_meeting_trust(
                self._namespace,
                self._concept,
                self._trust_at_least,
                as_of_time=self._as_of_time,
                candidate_ids=candidate_ids,
                include_flagged=self._include_flagged,
                include_history=self._include_history,
            )
            qualifying_ids = trust_ids if qualifying_ids is None else qualifying_ids & trust_ids

        assert qualifying_ids is not None
        return [e for e in entities if e.id in qualifying_ids]

    def first(self) -> Entity | None:
        """Execute query and return first matching entity.

        Returns:
            First matching entity, or None if no matches
        """
        results = self.all()
        return results[0] if results else None

    def count(self) -> int:
        """Execute query and return count of matching entities.

        Returns:
            Number of matching entities
        """
        return len(self.all())


__all__ = ["QueryBuilder", "ScoredEntity"]
