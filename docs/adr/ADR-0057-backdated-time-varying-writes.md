# ADR-0057: A Backdated `time_varying` Write Does Not Supersede a Later Value

**Status**: Accepted
**Date**: 2026-12-05
**Deciders**: Ontolith Core Team
**Related**: SPEC §10.2 (temporal supersession), SPEC §5.3 (validity window), ADR-0050 (`supersedes` hint for `cardinality="many"`), ADR-0054 (idempotent re-assertion), KI-118, issue #206

---

## Context

SPEC §10.2 supersedes every active assertion whose window overlaps the incoming one and whose value differs, closing it at the incoming `valid_from`. That reads correctly when writes arrive in valid-time order. It does not when an older value is recorded after a newer one. With `status = "new"` from 2026-03-01 already active, writing `status = "old"` from 2026-01-01 overlaps it (the incoming window is open-ended), so:

- the newer value is superseded and the older one becomes current, and
- the newer assertion is closed at 2026-01-01, a `valid_to` earlier than its own `valid_from`.

Importers that replay history out of order, or merge two entities' histories, hit this. Today the only workaround is not to write the older value, which loses that history.

## Decision

For a `cardinality="single"` `time_varying` property:

1. **Only earlier-or-equal starts are superseded.** Among the overlapping, differing active assertions, those whose `valid_from` is at or before the incoming `valid_from` are superseded as before (closed at the incoming `valid_from`). An equal start is still a same-instant replacement, as today.
2. **A later start bounds the incoming window.** Overlapping, differing assertions that start after the incoming one are left untouched. The incoming assertion's `valid_to` is set to the earliest such `valid_from` before it is persisted, so it covers exactly the gap up to the newer value.
3. **Superseded history takes part.** Already-superseded assertions on the same `(subject, predicate)` follow rules 1 and 2 too. Writing A from Jan, then B from Mar, leaves A superseded with window [Jan, Mar); a later write C from Feb falls inside it. A's `valid_to` is pulled back to Feb, C's `supersedes` links to A and a `superseded` event is recorded on A with C as successor. B's own `supersedes` link to A is left as it is. A superseded assertion starting after the incoming one bounds the incoming window like an active one does. `valid_to` and successor links are the fields the append-only rule lets change (SPEC §5).
4. **Routing result.** `Supersede` gains an optional `close_incoming_at` field (default `None`), and `route()` an optional `superseded` argument (default `None`, read only for single-value `time_varying`). `targets` may be empty when only later-starting assertions overlap, and may name already-superseded rows; active targets come first, so `supersedes` links to a current predecessor when there is one. Both additions have defaults, so existing calls keep working, but a caller of the public `route()` that handles `Supersede` must now apply `close_incoming_at` and must not assume `targets[0]` exists.
5. **Idempotence (ADR-0054).** A retry of the same backdated write arrives open-ended but was persisted with a closed window. When routing closes the incoming window, the repeat check runs again against the closed window, so the retry returns the existing assertion instead of writing a second one. The check is on what would be persisted: two writes that differ only in a `valid_to` that routing cuts away collapse into one, and the second one's confidence and rationale are dropped, as ADR-0054 already does for any repeat.
6. **`cardinality="many"` with a `supersedes` hint (ADR-0050).** A hint naming an assertion that starts after the incoming one is refused with `ValidationError`: superseding it would close its window before it begins. Without a hint, `"many"` values coexist as before.

A `None` `valid_from` is treated as "always started" in routing, though in practice validation defaults it to `asserted_at`.

## Rationale

**Why truncate rather than refuse.** Refusing would leave importers where they are today: unable to record the older value. Truncation records exactly what the two writes jointly say, an older value until the newer one begins, and keeps the newer value current.

**Why the earliest later start.** Any later start inside the incoming window would otherwise overlap the incoming assertion. Closing at the earliest one, with superseded history taking part (rule 3), keeps differing values for the property disjoint in valid time. A Hypothesis property drives random write sequences through both backends and checks exactly this.

**Why only differing values bound the window.** Supersession itself only applies to differing values (SPEC §10.2); a same-value overlap is corroboration and is left as it is today.

## Consequences

**Positive**
- No assertion ends with `valid_to < valid_from` through routing.
- Out-of-order history can be recorded without replacing the current value.

**Negative / follow-ups**
- **Behavior change.** A backdated write used to replace the current value; it now fills the earlier gap. This is the bug fix, noted in the CHANGELOG under Fixed.
- Rows already written with `valid_to < valid_from` by earlier releases are not repaired: assertions are append-only.
- One extra read of the superseded assertions on `(subject, predicate)` per single-value `time_varying` write.
- Out of scope, unchanged: an incoming assertion with an explicit `valid_to` still closes an earlier, open-ended value at its `valid_from`, without restoring that value after the incoming window ends.
- Out of scope: the incoming window is cut at the earliest later start even when the later assertion's own window is closed. Writing C with an explicit [Jan, Apr) over B [Feb, Mar) persists C as [Jan, Feb), and C's [Mar, Apr) part is dropped without an error. Splitting the write into several assertions would preserve it; that is a larger change and is left for a follow-up.
- Retracting the assertion that cut a window does not re-open it. With B from Mar and a backdated C cut to [Jan, Mar), retracting B leaves C ending at Mar, and an open-ended retry of C then routes to a second, open-ended active C. This matches the existing rule that a retraction never re-opens anything.
- Retraction could separately leave `valid_to < valid_from`, by closing a future-dated assertion at the retraction time. That is outside routing; it was fixed separately as KI-119.

**Tests:** conformance vectors on both backends for the issue's repro, a gap fill trimming its superseded predecessor and a retried backdated write; pure routing vectors for a write between two values, the earliest-later-start bound, same-start supersession, a same-value later assertion and the `"many"` hint refusal; Hypothesis properties that no supersession target starts after the incoming assertion, that a closed incoming window ends after it starts, and, end to end on both backends, that random write sequences never leave an inverted window or two overlapping differing values.

## Alternatives Considered

- **Refuse the backdated write.** Simple and safe, but loses history importers need to keep.
- **Supersede the later value and truncate nothing.** Today's behavior; produces inverted windows.
- **Split the incoming assertion into several windows.** Would keep the parts of an explicit window that lie after a closed later assertion (see Consequences), but turns one write into several assertions. Deferred.
- **Leave superseded history alone.** Simpler, but a gap fill would overlap the superseded predecessor it lands in, and `as_of` would show two values for the same instant.
