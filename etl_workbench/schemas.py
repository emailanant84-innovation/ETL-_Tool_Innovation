from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from etl_workbench.git_source import COMMIT_PATTERN
from etl_workbench.mapping_spec import MappingSnapshot
from etl_workbench.models import (
    RunOutcome,
    ScriptRuntime,
    SubtaskKind,
    TaskStatus,
    ValidationStage,
    VerificationOutcome,
    WorkflowStatus,
)
from etl_workbench.quality_spec import QualityPolicySnapshot

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)]
PlanNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
GitCommit = Annotated[str, StringConstraints(pattern=COMMIT_PATTERN)]
GitPath = Annotated[str, StringConstraints(min_length=1, max_length=512)]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
ImageId = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]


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


class RequirementSelection(Input):
    requirement_ids: list[UUID] = Field(min_length=1, max_length=100)

    @field_validator("requirement_ids")
    @classmethod
    def require_unique_ids(cls, ids: list[UUID]) -> list[UUID]:
        if len(ids) != len(set(ids)):
            raise ValueError("Select each requirement once.")
        return ids


class ScriptProgramInput(Input):
    runtime: ScriptRuntime
    commit_sha: GitCommit
    path: GitPath


class ScriptCreate(RequirementSelection):
    title: Title
    source: Annotated[str, StringConstraints(min_length=1, max_length=100_000)] | None = None
    program: ScriptProgramInput | None = None

    @model_validator(mode="after")
    def require_one_source(self):
        if self.program is None and not (self.source or "").strip():
            raise ValueError("Enter the test script or choose a committed file.")
        if self.program is not None and self.source is not None:
            raise ValueError("Submit one script source.")
        return self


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


class CodeLinkView(Record):
    requirement_id: UUID
    commit_sha: str
    path: str
    start_line: int
    end_line: int
    blob_sha256: str


class SubtaskView(WorkflowView):
    kind: SubtaskKind
    code_links: list[CodeLinkView]


class StoryView(WorkflowView):
    subtasks: list[SubtaskView]


class FindingView(WorkItemView):
    status: TaskStatus


class ScriptProgramView(BaseModel):
    runtime: ScriptRuntime
    commit_sha: str
    path: str
    source_sha256: str
    harness_sha256: str
    image_id: str
    submitted_by: str
    approved_by: str | None
    approved_at: datetime | None


class ScriptView(Record):
    title: str
    source: str
    requirement_ids: list[UUID]
    program: ScriptProgramView | None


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


ReleaseVersion = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$")]


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


Timestamp = Annotated[datetime, AfterValidator(as_utc)]


class CodeLinkCreate(Input):
    commit_sha: GitCommit
    path: GitPath
    start_line: int = Field(ge=1, le=1_000_000)
    end_line: int = Field(ge=1, le=1_000_000)


class CodeExcerpt(CodeLinkView):
    source: str


class ReleaseCreate(Input):
    quality_policy_id: UUID | None = None
    mapping_id: UUID | None = None
    version: ReleaseVersion
    commit_sha: GitCommit
    job_path: GitPath
    input_path: GitPath
    expected_path: GitPath
    image_id: ImageId


class ReleaseApprove(Input):
    manifest_sha256: Digest


class ManifestFile(Input):
    path: GitPath
    sha256: Digest


class RequirementSnapshot(Input):
    id: UUID
    title: str
    description: str
    code_links: list[CodeLinkView]


class ReleaseManifest(Input):
    quality_policy: QualityPolicySnapshot | None = None
    mapping: MappingSnapshot | None = None
    feature_id: UUID
    version: ReleaseVersion
    commit_sha: GitCommit
    image_id: ImageId
    harness_sha256: Digest
    job: ManifestFile
    input_file: ManifestFile
    expected_file: ManifestFile
    expected_rows: int
    expected_rows_sha256: Digest
    requirements: list[RequirementSnapshot]


class ReleaseCheckView(Record):
    outcome: VerificationOutcome
    detail: str
    actual_rows: int | None
    actual_sha256: str | None
    created_at: Timestamp


class OperatorIdentity(BaseModel, from_attributes=True):
    id: UUID
    username: str


class ReleaseAuthorizationView(BaseModel, from_attributes=True):
    submitter: OperatorIdentity
    submitted_at: Timestamp
    approver: OperatorIdentity | None
    approved_manifest_sha256: str | None
    legacy_approved_at: Timestamp | None


class ReleaseView(Record):
    version: str
    manifest_sha256: str
    manifest: ReleaseManifest
    approved_at: Timestamp | None
    authorization: ReleaseAuthorizationView | None
    checks: list[ReleaseCheckView]
