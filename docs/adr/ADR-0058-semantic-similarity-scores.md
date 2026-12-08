# ADR-0058: Similarity Scores and a Threshold for Semantic Queries

**Status**: Accepted
**Date**: 2026-12-07
**Deciders**: Ontolith Core Team
**Related**: SPEC §11.3 (hybrid retrieval), ADR-0019 (SemVer policy), KI-058 (semantic ranking is not bitemporal), KI-081, issue #196

---

## Context

`QueryBuilder.semantic(text)` ranks entities by vector distance, but `.all()` returns only the entities. A caller cannot tell "nearest, but unrelated" from "nearly identical", so it cannot apply a threshold. Deduplication and collision checks ("claims within cosine 0.85 of this new one") need exactly that. The only way to get distances today is `kb.backend.vector_search(...)`, which skips the query builder (no `.where()`, `.as_of()`, confidence or trust filters) and depends on a backend method rather than a public API.

The backends already compute the number. `StorageBackend.vector_search` returns `(id, distance)` with L2 distance, and the `Embedder` contract requires unit-normalized vectors, so cosine similarity is `1 − d²/2` on every backend.

A second gap: a `.semantic()` query with no `.limit()` considers only the 200 nearest vectors (ten times a default of 20). That is acceptable for "show me the best matches", but wrong for "everything above a threshold".

## Decision

1. **Threshold.** `semantic(text, *, min_similarity=None)`. When set, only candidates with cosine similarity at or above it are kept. It is applied to the vector ranking before `.where()` intersection, the confidence and trust filters and `.limit()`. In the SDK it must be a real number (not a `bool`), finite and in [-1, 1]; anything else raises `ValidationError`. REST and MCP coerce JSON input the way they already do for `min_confidence` and `limit` (so `"0.5"` is read as 0.5), then apply the same check.
2. **Scores.** A terminal `QueryBuilder.scored() -> list[ScoredEntity]`, with `ScoredEntity(entity, similarity, distance)`, a frozen dataclass exported from `ontolith.query`. It returns the same entities, in the same order, as `.all()`. `similarity` is cosine similarity, `1 − distance²/2` clamped to [-1, 1]; `distance` is the backend's L2 distance. Calling `scored()` without `.semantic()` raises `ValidationError`. `.all()`, `.first()` and `.count()` are unchanged and honor `min_similarity`.
3. **Candidate window.** With `min_similarity` set and no `.limit()`, the vector search considers up to the existing 1,000-candidate ceiling instead of 200, since the threshold bounds the result. With `.limit()`, the existing overfetch rule applies. Matches beyond the ceiling are not returned; this is documented.
4. **Interfaces.** REST `POST /query`, GraphQL `query`, MCP `ontolith.query` and CLI `query` accept `min_similarity` (`--min-similarity`, `minSimilarity` in GraphQL) and report each entity's `similarity` on a semantic query. In REST and GraphQL `similarity` is a new nullable field, `null` on a non-semantic query; in MCP the key is present only on semantic queries; the CLI appends `similarity=0.912`. Raw distance stays SDK-only. Passing `min_similarity` without `semantic` is a `ValidationError` on every interface.

Everything is additive: no storage change, no `format_version` change, no port change. It ships in a minor release.

## Rationale

**Why cosine first.** Thresholds people reason about are cosine thresholds, and higher-is-closer reads naturally. Cosine does not depend on the backend's metric, so a threshold stays portable if a backend ever ranks by something other than L2. The raw distance stays available in the SDK for anyone who needs it.

**Why both a threshold and scores.** Scores let a caller see how close each match is. The threshold has to run before `.limit()` and is what makes "everything within 0.85" expressible without guessing a large limit.

**Why a separate terminal method.** Changing the return type of `.all()` would break every caller. A new method keeps `.all()` as it is (ADR-0019).

## Consequences

**Positive**
- Deduplication and collision checks run through the query builder, with `.where()`, `.as_of()` and the confidence and trust filters.
- Agents using MCP get the same ability.

**Negative / follow-ups**
- Scores inherit KI-058: they come from each entity's current embedding, not its content at `as_of` time.
- Scores are only as meaningful as the embedder. A third-party embedder that breaks the unit-normalization contract gives wrong similarities; the clamp keeps them in range but does not make them right.
- A threshold query considers at most 1,000 nearest vectors; matches beyond them are dropped without a warning. It also fetches up to 1,000 entity rows one by one, so its cost grows with the number of matches (about 17 ms p95 at 3,000 entities on SQLite with the default embedder, against about 3 ms without a threshold). A bulk entity lookup would remove that; it is out of scope here.
- Embeddings are stored as 32-bit floats, so a score is exact only to about 1e-6. A match sitting exactly on the threshold can fall just below it. No tolerance is added: it would quietly change what the threshold means. The backends round differently (SQLite computes the distance from a 32-bit query vector, DuckDB in 64-bit), so the same match can score a few times 1e-8 apart on the two; "portable" above means independent of the distance metric, not bit-identical.
- Reindexing cost (re-embedding unchanged entities) is out of scope; tracked as issue #214 and addressed by ADR-0060.

**Tests:** vectors on both backends for `scored()` order and values, `min_similarity` filtering with and without `.limit()` and `.where()`, the 200-candidate default being lifted by a threshold, invalid thresholds, `scored()` without `.semantic()`, and each interface's new parameter and field.

## Alternatives Considered

- **Return `(Entity, float)` tuples.** Smaller, but a named type documents which number is which and leaves room to add fields.
- **Lead with raw L2 distance.** Exact, but lower-is-closer thresholds like 0.55 are hard to reason about and tie callers to the metric.
- **Scores only, with no threshold.** A threshold applied by the caller can't run before `.limit()`.
