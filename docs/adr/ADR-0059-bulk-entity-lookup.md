# ADR-0059: Optional Bulk Entity Lookup for Storage Backends

**Status**: Accepted
**Date**: 2026-12-08
**Deciders**: Ontolith Core Team
**Related**: ADR-0019 (SemVer policy), ADR-0056 (optional `RedactionBackend` capability), ADR-0058 (similarity scores), issue #216

---

## Context

A `.semantic()` query gets ranked ids from `StorageBackend.vector_search` and then turns each one into an `Entity` with `get_entity(id)`, one call per id. That was bounded at 200 calls for a query without `.limit()`. Since ADR-0058, a `min_similarity` query without `.limit()` considers up to 1,000 candidates, so it can make up to 1,000 calls.

Measured at 3,000 entities with the default `HashingEmbedder`, in one process, alternating the two lookup paths over the same data (p95, 60 runs each):

| Backend | Query | One call per id | One bulk call |
|---|---|---|---|
| SQLite | `.limit(10)` | 3.6 ms | 3.2 ms |
| SQLite | no limit (200 candidates) | 6.6 ms | 4.8 ms |
| SQLite | threshold, no limit (1,000) | 21.3 ms | 16.1 ms |
| DuckDB | `.limit(10)` | 60.9 ms | 38.2 ms |
| DuckDB | no limit (200 candidates) | 68.8 ms | 45.1 ms |
| DuckDB | threshold, no limit (1,000) | 321.8 ms | 143.8 ms |

Each DuckDB query has a much higher fixed cost than a SQLite query, so DuckDB gains the most.

`StorageBackend` is a `typing.Protocol` frozen at 1.0 (ADR-0019). Adding a required method would break any third-party backend written against it.

## Decision

1. **A separate, optional protocol.** `BulkEntityBackend` in `ontolith.store.base`, exported from `ontolith.store`, `@runtime_checkable`, with one method: `get_entities(entity_ids: Sequence[str]) -> dict[str, Entity]`. It returns the entities that exist, keyed by id. A missing id is absent, never an error, and duplicates are allowed. Ordering is the caller's job. Implementations must accept at least 1,000 ids in one call. This follows the precedent of `RedactionBackend` (ADR-0056).
2. **Both shipped backends implement it** with one query. SQLite passes the ids as a JSON array through `json_each`, so its bound-variable limit doesn't apply. DuckDB passes a list through `unnest`. Both patterns are already used elsewhere in each backend.
3. **The query builder prefers it.** `QueryBuilder._semantic_candidates` uses `get_entities` when `isinstance(backend, BulkEntityBackend)` and otherwise falls back to one `get_entity` per id, as before. Results are identical either way: same entities, same order, same scores.

`StorageBackend` is unchanged, and no storage or `format_version` change is needed. It ships in a minor release.

## Rationale

**Why not add the method to `StorageBackend`.** Doing so would make every existing third-party backend fail a static `StorageBackend` check, which is a breaking change under ADR-0019. An optional capability keeps them working unchanged and lets them opt in.

**Why only the semantic path.** It is the only query path that fetches hundreds of entities by id in a loop, and the one #216 measured. Two reference plugins also look up an entity per assertion (the RDF exporter and the required-fields validator), but through `Ontology.get_entity`, inside batch jobs rather than interactive queries. They are left as they are. The method is general, so they or another caller can adopt it later without a new ADR.

## Consequences

**Positive**
- Semantic queries make one entity lookup instead of up to 1,000. On DuckDB, every semantic query gets faster.
- Third-party backends keep working unchanged and can implement one method to get the same speed-up.

**Negative / follow-ups**
- A second code path in the query builder. The conformance vectors run the fallback against the shipped backends wrapped to hide `get_entities`, and check that both paths give the same results.
- A backend that implements `get_entities` with fewer than 1,000 ids per call breaks the contract; nothing checks this at runtime.

**Tests:** vectors on both backends for `get_entities` (missing and duplicate ids, empty input, 1,550 ids in one call) and for the semantic-query fallback, including a vector whose entity doesn't exist.

## Alternatives Considered

- **Add `get_entities` to `StorageBackend` with a default implementation.** A `Protocol` can carry a method body, but only for classes that subclass it explicitly. Structural implementations, which is what the port invites, would still fail the type check.
- **Fold entity hydration into `vector_search`.** That would change an existing port method's return type, which is a breaking change, and would couple vector search to the entity table.
