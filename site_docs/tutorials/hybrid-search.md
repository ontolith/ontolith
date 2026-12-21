# Hybrid Search

Full source:
[`examples/hybrid_search.py`](https://github.com/ontolith/ontolith/blob/main/examples/hybrid_search.py)

This tutorial combines vector similarity search with symbolic filters and
provenance-confidence floors — all through the same `QueryBuilder`.

## Indexing

Vectors enter the index through exactly one path: `reindex()`. No write
call auto-embeds — this is deliberate, so embedding cost is under your
control:

```python
kb = Ontology.connect(db_path)  # embedder defaults to a lightweight HashingEmbedder
n = kb.reindex("Researcher")  # embeds new or changed Researchers' Text content
```

`reindex()` concatenates each entity's `Text`-typed active-assertion values
and embeds that as one string. Call it again after adding more `Text`
assertions and it picks up the new content. It only re-embeds entities whose
text changed since their last embedding, so a repeat call with nothing new
returns 0 and costs no embedding work. Switching to an embedder with a
different `name` or dimension re-embeds everything automatically; if you
change an embedder's model but keep its name, call `kb.reindex(force=True)`
(or `ontolith reindex --force`). An entity whose `Text` assertions have all
been retracted has its vector removed, so it stops matching semantic queries.
Like added text, this takes effect at the next `reindex()`. A real deployment
would configure a production `Embedder` (any class implementing the
`Embedder` protocol) instead of the default `HashingEmbedder`, which exists
so examples and tests don't need to download an ML model.

## Semantic search

```python
kb.query("Researcher").semantic("programming languages").limit(2).all()
```

## Similarity scores and thresholds

`.all()` returns only the entities. To see how close each one is, end the
query with `.scored()` instead. It returns the same entities in the same
order, each as a `ScoredEntity` with a `similarity` (cosine, from -1 to 1;
higher is closer) and the backend's raw L2 `distance`:

```python
for hit in kb.query("Researcher").semantic("programming languages").limit(2).scored():
    print(hit.entity.natural_key, round(hit.similarity, 3))
```

To keep only close matches, for example to find likely duplicates, pass a
threshold:

```python
kb.query("Claim").semantic(new_claim_text, min_similarity=0.85).scored()
```

The threshold applies before `.where()`, the confidence and trust filters
and `.limit()`. Without a `.limit()`, a threshold query considers the 1,000
nearest embeddings instead of the usual 200. That is still a ceiling: matches
beyond the 1,000 nearest are dropped without a warning. With a `.limit(n)`,
only the `10 × n` nearest are considered, so combined with a selective
`.where()` a limited query can return fewer results than an unlimited one.
Embeddings are stored as 32-bit floats, so a score is exact only to about
`1e-6`; don't rely on a match landing exactly on the threshold. Scores come
from each entity's embedding as of the last `reindex()`, so they reflect
current content even under `.as_of()`.

The same `similarity` field and `min_similarity` parameter are available on
REST `POST /query`, GraphQL `query` (`minSimilarity`), the MCP
`ontolith.query` tool and the CLI (`--min-similarity`).

## Intersecting with a symbolic filter

```python
kb.query("Researcher").semantic("kernels").where(h_index__gte=10).limit(5).all()
```

As implemented (ADR-0020), this runs **vector search first** with an
overfetch, then intersects that candidate set with the symbolic `.where()`
filter, preserving vector-rank order — not a symbolic prefilter reranked by
vector distance. The practical effect: `.limit(n)` bounds the *final*,
post-intersection result count, not the number of candidates considered.

This is a deliberate bounded-cost tradeoff, not free: the overfetch window
is 10× your own `.limit()` (200 if you set none), capped at 1000 candidates,
so a genuine symbolic match ranked *below* that window in the global
vector ranking is silently missed —
exactness is traded for a predictable p95 query cost.

## Filtering by provenance, not just content

`.min_confidence()`/`.trust_at_least()` filter on the *provenance* of an
entity's assertions, independent of `.semantic()`/`.where()`:

```python
kb.query("Researcher").min_confidence(0.8).all()
```

This keeps an entity if **at least one** of its assertions was recorded at
or above the threshold — not all of them. If every assertion about a given
researcher was recorded at `confidence=0.4`, that researcher is excluded;
if even one assertion (say, their name) was recorded at `confidence=1.0`,
they're kept. `.trust_at_least(level)` works the same way, filtering on the
*asserting principal's* trust level (accounting for delegation's `min()`
rule, ADR-0033) rather than confidence.

Chain everything together for a genuinely hybrid query — meaning matches,
symbolic constraints, and provenance floors, all in one call:

```python
kb.query("Researcher").semantic("kernels").where(h_index__gte=10).min_confidence(0.8).all()
```
