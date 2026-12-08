# ADR-0060: Skip Unchanged Entities in `reindex()`

**Status**: Accepted
**Date**: 2026-12-08
**Deciders**: Ontolith Core Team
**Related**: SPEC §11.3, ADR-0019 (SemVer policy), ADR-0020 (vector index), ADR-0052 (storage-format migrations), ADR-0056 (redaction), ADR-0058, ADR-0059, issues #214 and #220

---

## Context

`Ontology.reindex()` is the only way vectors enter the index (ADR-0020). It re-embeds every entity on every call. With the default `HashingEmbedder` that is cheap, but with a model-backed embedder it makes frequent reindexing slow and costly even when almost nothing changed. #214 asks for unchanged entities to be skipped.

Skipping needs a record of what each stored vector was embedded from. The vector alone can't tell us: re-embedding to compare would cost as much as the work being saved.

## Decision

1. **Fingerprint.** For each entity, `reindex()` computes a SHA-256 over a JSON array of a recipe version (`"v1"`), the embedder's `name` and `dim`, and the entity's concatenated text (the same string it embeds). An entity whose stored fingerprint matches is skipped. A different embedder `name` or `dim` changes every fingerprint, so switching embedders re-embeds everything without any extra step. Bumping the recipe version in a later release does the same once.
2. **`reindex(concept=None, *, force=False)`.** `force=True` re-embeds every entity regardless of fingerprints. It is the escape hatch for an embedder whose model changed while its `name` stayed the same. The CLI gains `ontolith reindex --force`.
3. **Return value.** Still an `int`, still "entities embedded by this call", which now excludes unchanged ones: a call with nothing to do returns 0. The type and signature stay compatible (ADR-0019); callers that compared the result to their entity count will see a different number, and the CHANGELOG says so.
4. **An optional capability, `FingerprintedVectorBackend`,** in `ontolith.store.base` and exported from `ontolith.store`, `@runtime_checkable`, like `BulkEntityBackend` (ADR-0059) and `RedactionBackend` (ADR-0056):
   - `vector_fingerprints(scope, ids) -> dict[str, str]`: stored fingerprints, keyed by id; ids without one are absent.
   - `vector_upsert_fingerprinted(scope, id, vec, fingerprint)`: writes the vector and records its fingerprint.
   - Contract: a plain `vector_upsert` clears the id's fingerprint, so a vector written any other way is never taken as current; a failure part-way through a fingerprinted write leaves no fingerprint rather than one for a vector that wasn't written; erasure removes erased entities' fingerprints.
   
   On a backend without the capability, `reindex()` re-embeds everything, as before.
5. **Storage.** Both shipped backends add a `vector_fingerprint(scope, id, fingerprint)` table, created with `CREATE TABLE IF NOT EXISTS`. Following ADR-0056's precedent, a brand-new table needs no `format_version` bump and no migration. On SQLite the vector and fingerprint are written in one transaction. DuckDB writes them in an order that keeps the contract without a transaction: a fingerprinted write stores the vector first, a plain write clears the fingerprint first.
6. **Erasure.** On SQLite, `_remove_vectors` deletes the erased ids' fingerprint rows inside the erasure transaction, before the file is compacted. A fingerprint is derived from the erased text, so it is personal data in the same sense as the vector.

`StorageBackend` is unchanged and there is no `format_version` change. It ships in a minor release.

## Rationale

**Why a hash of the embedded text, not of the assertions.** The text is exactly what the vector depends on. Hashing assertion ids or `asserted_at` values would re-embed an entity whenever an assertion was superseded by an identical value, and would miss nothing that the text catches.

**Why the embedder identity is in the fingerprint.** It removes the separate "did the embedder change?" bookkeeping the issue asked about. The `name` is the only identity the `Embedder` protocol offers, so `force` covers a model change that keeps it.

**Why a plain `vector_upsert` clears the fingerprint.** Without it, a vector written outside `reindex()` (by erasure's re-embedding step, a plugin, or a direct backend call) would sit next to a fingerprint describing a different vector, and `reindex()` would skip it forever.

**Why optional.** Adding methods to `StorageBackend` would break third-party backends under the 1.0 freeze (ADR-0019). Without the capability they keep today's behaviour.

## Consequences

**Positive**
- Repeated `reindex()` calls cost one fingerprint lookup plus the per-entity text reads, and embed only what changed.
- Switching embedders is handled without user action.

**Negative / follow-ups**
- `reindex()` still reads every entity's assertions to build its text; only the embedding is skipped. That read is the remaining cost with a cheap embedder.
- An entity whose text embeds to the zero vector gets no vector (KI-120), so it gets no fingerprint either and is passed to the embedder again on every call, though not counted. Recording a fingerprint without a vector would break the capability's contract; such entities are expected to be rare.
- The fingerprint is an unsalted hash, so someone with the database file can test a guess of an entity's text against it. The vector and the text itself sit in the same file, so this exposes nothing new, and erasure removes it.
- An older build opening a file written by this one ignores the table. If it then reindexes, its plain upserts don't clear fingerprints, and a newer build could skip an entity whose vector the older build replaced. The older build embeds the same text, so the vector stays correct unless the embedder differs between the two builds; `reindex(force=True)` repairs it.
- An entity whose text is fully retracted keeps its old vector, as before; tracked as #220 and addressed by ADR-0061.

**Tests:** vectors on both backends for skipping unchanged entities, re-embedding changed and new ones, an embedder change, `force`, the concept filter, a plain upsert clearing the fingerprint, `vector_fingerprints` with missing and duplicate ids, the fallback on a backend without the capability, and, on SQLite, erasure removing the fingerprint row and its bytes from the database file.

## Alternatives Considered

- **A `fingerprint` column on `vector_id_map`.** Fewer tables on SQLite, but it changes an existing table, which needs a `format_version` bump and a migration (ADR-0052), and DuckDB has no such table.
- **Track changes from the assertion log** (re-embed entities with assertions newer than the last reindex). Needs a stored high-water mark per scope and misses embedder changes; retractions and supersessions would need special cases. The fingerprint covers all of these at once.
- **Return a result object** (`embedded`, `unchanged`, `skipped`). More informative, but it changes `reindex()`'s return type, which is a breaking change.
