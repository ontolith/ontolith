"""#189: as dsl_refs.py, without `from __future__ import annotations`.

Annotations are evaluated at class creation here, so `Ref["X"]` must also
work at runtime for a target that is not defined yet.
"""

from ontolith.schema import Concept, Ref, Relation, SchemaIR, Text, compile_schema


class Person(Concept):
    name: Text
    employer: Ref["Organization"] = Relation(temporality="time_varying")
    manager: Ref["Person"] | None = Relation()


class Organization(Concept):
    name: Text


SCHEMA: SchemaIR = compile_schema("default", 1, Person, Organization)
