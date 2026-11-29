from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from etl_workbench.models import (
    RunOutcome,
    SubtaskKind,
    TaskStatus,
    ValidationStage,
    WorkflowStatus,
)

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)]
PlanNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkItemCreate(Input):
    title: Title
    description: Description = ""


class SubtaskCreate(WorkItemCreate):
    kind: SubtaskKind


class WorkflowUpdate(Input):
    status: WorkflowStatus


class TaskUpdate(Input):
    status: TaskStatus


class PlanUpdate(TaskUpdate):
    completion_note: PlanNote


class ScriptCreate(Input):
    title: Title
    source: Annotated[str, StringConstraints(min_length=1, max_length=100_000)]
    requirement_ids: list[UUID] = Field(min_length=1, max_length=100)

    @field_validator("source")
    @classmethod
    def require_content(cls, source: str) -> str:
        if not source.strip():
            raise ValueError("Enter the test script.")
        return source

    @field_validator("requirement_ids")
    @classmethod
    def require_unique_ids(cls, ids: list[UUID]) -> list[UUID]:
        if len(ids) != len(set(ids)):
            raise ValueError("Select each requirement once.")
        return ids


class RunCreate(Input):
    outcome: RunOutcome
    notes: Description = ""


class Record(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID


class WorkItemView(Record):
    title: str
    description: str


class WorkflowView(WorkItemView):
    status: WorkflowStatus


class SubtaskView(WorkflowView):
    kind: SubtaskKind


class StoryView(WorkflowView):
    subtasks: list[SubtaskView]


class FindingView(WorkItemView):
    status: TaskStatus


class ScriptView(Record):
    title: str
    source: str
    requirement_ids: list[UUID]


class ValidationTaskView(Record):
    stage: ValidationStage
    status: TaskStatus
    completion_note: str


class ValidationEpicView(Record):
    tasks: list[ValidationTaskView]


class FeatureView(WorkflowView):
    stories: list[StoryView]
    validation_epic: ValidationEpicView
    scripts: list[ScriptView]
    findings: list[FindingView]


class RunView(Record):
    script_id: UUID
    outcome: RunOutcome
    notes: str
    created_at: datetime
    script_title: str
