from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")]
ConnectionKey = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,47}$")]
Header = Annotated[str, StringConstraints(min_length=1, max_length=160)]
Key = Annotated[str, StringConstraints(min_length=1, max_length=512)]


class ManagedFeedSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    connection_key: ConnectionKey
    schema_name: Identifier = "public"
    table_name: Identifier
    key_column: Header

    @field_validator("key_column")
    @classmethod
    def printable_key_column(cls, value: str) -> str:
        if not value.strip() or not value.isprintable():
            raise ValueError("Use a nonempty, printable key column name.")
        return value


class Upsert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal["upsert"]
    key: Key
    values: dict[str, str]


class Delete(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal["delete"]
    key: Key


class ChangeDelivery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    columns: list[Header] = Field(min_length=1, max_length=100)
    changes: list[Annotated[Upsert | Delete, Field(discriminator="op")]] = Field(max_length=10_000)

    @model_validator(mode="after")
    def validate_rows(self):
        names = set(self.columns)
        if len(names) != len(self.columns) or any(
            not name.strip() or not name.isprintable() for name in names
        ):
            raise ValueError("Use distinct, printable CSV column names.")
        for change in self.changes:
            if not change.key.strip() or "\0" in change.key:
                raise ValueError("Each change requires a nonempty key.")
            if isinstance(change, Upsert) and (
                change.values.keys() != names
                or any("\0" in value for value in change.values.values())
            ):
                raise ValueError("Each upsert must supply text values for all delivery columns.")
        return self
