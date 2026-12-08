# ADR-0061: Remove Stale Vectors in `reindex()`

**Status**: Accepted
**Date**: 2026-12-08
**Deciders**: Ontolith Core Team
**Related**: SPEC §11.3, ADR-0019 (SemVer policy), ADR-0020 (vector index), ADR-0056 (redaction), ADR-0059, ADR-0060, KI-120, KI-121, issue #220

---

## Context

`reindex()` skips an entity with no active Text assertions, and (KI-120) an entity whose text embeds to the zero vector. Skipping is right for an entity that was never indexed. But an entity indexed earlier keeps its old vector when all of its Text assertions are retracted, or when its text changes to something with nothing to embed. That vector keeps matching `.semantic()` queries, scored against content the entity no longer has (KI-121).

`StorageBackend` has `vector_upsert` and `vector_search`, and no way to remove a vector. Adding one to the port would break third-party backends under the 1.0 freeze (ADR-0019).

## Decision

1. **An optional capability, `VectorDeleteBackend`,** in `ontolith.store.base` and exported from `ontolith.store`, `@runtime_checkable`, like `BulkEntityBackend` (ADR-0059) and `FingerprintedVectorBackend` (ADR-0060). It has one method: `vector_delete(scope, ids) -> int`, which removes the vectors of `ids` in `scope` together with any fingerprints, and returns how many vectors it removed. Duplicate ids and ids with no vector are allowed.
2. **Both shipped backends implement it.**
   - SQLite deletes the fingerprint rows, the `vec0` rows (by rowid, through `vector_id_map`) and the `vector_id_map` rows in one transaction.
   - DuckDB deletes the fingerprints first, then the vectors, so a failure part-way never leaves a fingerprint without its vector (ADR-0060's contract).
   - A scope with no vectors yet returns 0.
3. **`reindex()` uses it.** It collects every entity it looks at and doesn't embed (no Text content, or text that embeds to the zero vector) and removes their vectors in one `vector_delete` call. `concept=` limits this to that concept, as it limits embedding. Removed vectors are not counted in the return value, which stays "entities embedded by this call" (ADR-0060).
4. **Without the capability,** `reindex()` leaves the vector in place, as before.

`StorageBackend` is unchanged, and there is no storage table or `format_version` change. It ships in a minor release.

## Rationale

**Why remove rather than overwrite.** Overwriting with a zero vector would leave a vector at similarity 0.5 to every query, which is the bug KI-120 fixed.

**Why in `reindex()`.** `reindex()` is the only path that writes vectors from text (ADR-0020). A retraction doesn't re-embed, so it doesn't remove either; the index catches up on the next `reindex()`, as it does for added text.

**Why not a byte-level guarantee.** A stale vector is a correctness problem, not a legal-erasure one. SQLite's `vec0` leaves deleted vectors' bytes in its chunk tables until the file is compacted. Removing personal data from the file is erasure's job, which rebuilds the vector tables and vacuums (ADR-0056).

## Consequences

**Positive**
- An entity whose text is retracted stops matching semantic queries after the next `reindex()`.
- If the text returns, its fingerprint is gone too, so the next `reindex()` embeds it again.

**Negative / follow-ups**
- `reindex()` calls `vector_delete` for every entity without text on every call, including ones that never had a vector. It is one call per `reindex()`, and ids with no vector cost one indexed lookup each, so the cost is small next to embedding.
- Between a retraction and the next `reindex()`, the stale vector still matches, as added text is still missing from search until then. This is unchanged and documented.

**Tests:** vectors on both backends for retracting all text, text that embeds to nothing, text returning, `vector_delete` with duplicate, missing and no ids and on a scope with no vectors, the fingerprint going with the vector, the concept filter, and the fallback on a backend without the capability.

## Alternatives Considered

- **Add `vector_delete` to `FingerprintedVectorBackend`.** That capability is unreleased, so it could still change, but removing vectors has nothing to do with fingerprints, and a backend may want one without the other.
- **Filter stale vectors at query time** by checking that each hit still has Text content. That puts a per-hit assertion read on every semantic query, and the stale vector would stay in the index for ever.
