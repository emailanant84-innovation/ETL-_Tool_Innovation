from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Version = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$")]
FieldName = Annotated[str, StringConstraints(min_length=1, max_length=160)]
Value = Annotated[str, StringConstraints(max_length=256)]


class Definition(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LookupEntry(Definition):
    source: Value
    target: Value

    @field_validator("source", "target")
    @classmethod
    def validate_value(cls, value: str) -> str:
        if "\0" in value:
            raise ValueError("Lookup values cannot contain a NUL character.")
        return value


class ReferenceCreate(Definition):
    name: Name
    version: Version
    entries: list[LookupEntry] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def unique_keys(self):
        if len({entry.source for entry in self.entries}) != len(self.entries):
            raise ValueError("Each lookup source value must be unique.")
        return self


class ReferenceSnapshot(ReferenceCreate):
    id: UUID


class FieldRule(Definition):
    source: FieldName
    target: FieldName
    description: Annotated[str, StringConstraints(max_length=500)] = ""
    operation: Literal["copy", "trim", "uppercase", "lowercase", "lookup"] = "copy"
    reference_id: UUID | None = None
    on_unmapped: Literal["error", "keep", "blank"] = "error"

    @model_validator(mode="after")
    def check_rule(self):
        if any(not name.strip() or not name.isprintable() for name in (self.source, self.target)):
            raise ValueError("Use nonempty, printable source and target field names.")
        if self.operation == "lookup" and self.reference_id is None:
            raise ValueError("Each lookup must select a reference version.")
        if self.operation != "lookup" and (
            self.reference_id is not None or self.on_unmapped != "error"
        ):
            raise ValueError("Reference versions and unmatched handling belong to lookup fields.")
        return self


class MappingCreate(Definition):
    name: Name
    version: Version
    fields: list[FieldRule] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def unique_targets(self):
        folded = {field.target.casefold() for field in self.fields}
        if len(folded) != len(self.fields):
            raise ValueError("Target field names must be distinct, ignoring case.")
        return self


class MappingSnapshot(MappingCreate):
    id: UUID
    evaluator_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    references: list[ReferenceSnapshot]
