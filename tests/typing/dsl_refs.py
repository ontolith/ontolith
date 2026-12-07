"""#189: class-DSL relations must pass `mypy --strict` without suppressions.

Checked by CI's mypy step. Covers forward references, mutual and self
references, optional relations and `time_varying` relations, with
`from __future__ import annotations` (see dsl_refs_eager.py for without).

The quotes in `Ref["X"]` are required: annotations are evaluated when each
concept class is created, before a forward-referenced target exists, so
ruff's UP037 ("remove quotes") must stay off in schema modules.
"""

# ruff: noqa: UP037

from __future__ import annotations

from ontolith.schema import Concept, Ref, Relation, SchemaIR, Text, compile_schema


class Person(Concept):
    name: Text
    employer: Ref["Organization"] = Relation(inverse="employees", temporality="time_varying")
    manager: Ref["Person"] | None = Relation()


class Organization(Concept):
    name: Text
    employees: Ref["Person"] = Relation(inverse="employer", cardinality="many")


SCHEMA: SchemaIR = compile_schema("default", 1, Person, Organization)
