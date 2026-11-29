from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from etl_workbench.mapping_spec import Name, Version

RuleKind = Literal["required", "unique", "allowed_values", "min_rows"]
Severity = Literal["warning", "blocking"]
RuleKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]
ColumnName = Annotated[str, StringConstraints(min_length=1, max_length=160)]
AllowedValue = Annotated[str, StringConstraints(max_length=256)]


class QualityRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: RuleKey
    title: Name
    kind: RuleKind
    severity: Severity = "blocking"
    column: ColumnName | None = None
    minimum: int | None = Field(default=None, ge=1, le=10_000)
    allowed_values: list[AllowedValue] = Field(default_factory=list, max_length=200)
    requirement_id: UUID | None = None

    @model_validator(mode="after")
    def check_parameters(self):
        if self.kind == "min_rows":
            if self.minimum is None or self.column is not None or self.allowed_values:
                raise ValueError("A minimum-row rule takes a row threshold only.")
        elif self.column is None or not self.column.strip() or not self.column.isprintable():
            raise ValueError("Column rules require a nonempty output column name.")
        elif self.minimum is not None:
            raise ValueError("Row thresholds belong to minimum-row rules.")
        elif self.kind == "allowed_values":
            if not self.allowed_values or len(set(self.allowed_values)) != len(self.allowed_values):
                raise ValueError("Enter distinct allowed text values.")
        elif self.allowed_values:
            raise ValueError("Allowed values belong to an allowed-text rule.")
        return self


class QualityPolicyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    version: Version
    rules: list[QualityRule] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def distinct_keys(self):
        if len({rule.key for rule in self.rules}) != len(self.rules):
            raise ValueError("Choose a distinct key for each rule.")
        return self


class QualityPolicySnapshot(QualityPolicyCreate):
    id: UUID
    evaluator_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
