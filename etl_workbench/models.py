from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import Enum as DatabaseEnum
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class WorkflowStatus(StrEnum):
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    IN_REVIEW = "in_review"
    READY_FOR_VALIDATION = "ready_for_validation"
    VALIDATING = "validating"
    DONE = "done"
    BLOCKED = "blocked"


class TaskStatus(StrEnum):
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    COMPLETE = "complete"


class SubtaskKind(StrEnum):
    TECHNICAL_REQUIREMENT = "technical_requirement"
    DESIGN = "design"
    OTHER = "other"


class ValidationStage(StrEnum):
    ENGAGEMENT = "engagement"
    SCRIPT_PLAN = "script_plan"
    SCRIPT_REVIEW = "script_review"
    SCRIPT_EXECUTION = "script_execution"
    SCRIPT_FINDINGS = "script_findings"
    FINAL_REVIEW = "final_review"


class RunOutcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"


class ScriptRuntime(StrEnum):
    PYTHON = "python"
    PYSPARK = "pyspark"


class Base(DeclarativeBase):
    pass


class Item:
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Feature(Item, Base):
    __tablename__ = "features"

    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[WorkflowStatus] = mapped_column(
        DatabaseEnum(WorkflowStatus, native_enum=False, create_constraint=True),
        default=WorkflowStatus.TODO,
    )
    stories: Mapped[list["Story"]] = relationship(order_by=lambda: (Story.created_at, Story.id))
    validation_epic: Mapped["ValidationEpic"] = relationship()


class Story(Item, Base):
    __tablename__ = "stories"

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[WorkflowStatus] = mapped_column(
        DatabaseEnum(WorkflowStatus, native_enum=False, create_constraint=True),
        default=WorkflowStatus.TODO,
    )
    subtasks: Mapped[list["StorySubtask"]] = relationship(
        order_by=lambda: (StorySubtask.created_at, StorySubtask.id),
    )


class StorySubtask(Item, Base):
    __tablename__ = "story_subtasks"

    story_id: Mapped[UUID] = mapped_column(ForeignKey("stories.id"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[SubtaskKind] = mapped_column(
        DatabaseEnum(SubtaskKind, native_enum=False, create_constraint=True),
    )
    status: Mapped[WorkflowStatus] = mapped_column(
        DatabaseEnum(WorkflowStatus, native_enum=False, create_constraint=True),
        default=WorkflowStatus.TODO,
    )

    code_links: Mapped[list["CodeLink"]] = relationship(
        order_by=lambda: (CodeLink.created_at, CodeLink.id),
    )


class ValidationEpic(Item, Base):
    __tablename__ = "validation_epics"

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), unique=True)
    tasks: Mapped[list["ValidationTask"]] = relationship(order_by="ValidationTask.position")


class ValidationTask(Item, Base):
    __tablename__ = "validation_tasks"
    __table_args__ = (UniqueConstraint("epic_id", "stage"),)

    epic_id: Mapped[UUID] = mapped_column(ForeignKey("validation_epics.id"))
    stage: Mapped[ValidationStage] = mapped_column(
        DatabaseEnum(ValidationStage, native_enum=False, create_constraint=True),
    )
    position: Mapped[int]
    status: Mapped[TaskStatus] = mapped_column(
        DatabaseEnum(TaskStatus, native_enum=False, create_constraint=True),
        default=TaskStatus.TODO,
    )
    completion_note: Mapped[str] = mapped_column(Text, default="")
    scripts: Mapped[list["TestScript"]] = relationship(
        order_by=lambda: (TestScript.created_at, TestScript.id),
    )
    findings: Mapped[list["Finding"]] = relationship(
        order_by=lambda: (Finding.created_at, Finding.id),
    )


class FinalReviewSignoff(Item, Base):
    __tablename__ = "final_review_signoffs"
    __table_args__ = (Index("ix_final_review_history", "task_id", "created_at", "id"),)

    task_id: Mapped[UUID] = mapped_column(ForeignKey("validation_tasks.id"))
    reviewed_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    evidence_sha256: Mapped[str] = mapped_column(String(64))
    evidence: Mapped[dict] = mapped_column(JSON)
    note: Mapped[str] = mapped_column(String(500))
    reviewer: Mapped["OperatorAccount"] = relationship()


class TestScript(Item, Base):
    __tablename__ = "test_scripts"

    task_id: Mapped[UUID] = mapped_column(ForeignKey("validation_tasks.id"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    source: Mapped[str] = mapped_column(Text)
    program: Mapped["ScriptProgram | None"] = relationship(back_populates="script")
    links: Mapped[list["ScriptRequirementLink"]] = relationship(
        cascade="all, delete-orphan",
        order_by="ScriptRequirementLink.requirement_id",
    )


class ScriptRequirementLink(Base):
    __tablename__ = "script_requirement_links"

    script_id: Mapped[UUID] = mapped_column(ForeignKey("test_scripts.id"), primary_key=True)
    requirement_id: Mapped[UUID] = mapped_column(
        ForeignKey("story_subtasks.id"),
        primary_key=True,
        index=True,
    )


class Finding(Item, Base):
    __tablename__ = "findings"

    task_id: Mapped[UUID] = mapped_column(ForeignKey("validation_tasks.id"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[TaskStatus] = mapped_column(
        DatabaseEnum(TaskStatus, native_enum=False, create_constraint=True),
        default=TaskStatus.TODO,
    )


class ScriptRun(Item, Base):
    __tablename__ = "script_runs"

    script_id: Mapped[UUID] = mapped_column(ForeignKey("test_scripts.id"), index=True)
    outcome: Mapped[RunOutcome] = mapped_column(
        DatabaseEnum(RunOutcome, native_enum=False, create_constraint=True),
    )
    notes: Mapped[str] = mapped_column(Text, default="")


class ScriptProgram(Base):
    __tablename__ = "script_programs"
    __table_args__ = (
        CheckConstraint(
            "(approved_by IS NULL) = (approved_at IS NULL)", name="ck_script_approval_completion"
        ),
        CheckConstraint("approved_by <> submitted_by", name="ck_script_independent_approval"),
    )

    script_id: Mapped[UUID] = mapped_column(ForeignKey("test_scripts.id"), primary_key=True)
    runtime: Mapped[ScriptRuntime] = mapped_column(
        DatabaseEnum(ScriptRuntime, native_enum=False, create_constraint=True),
    )
    commit_sha: Mapped[str] = mapped_column(String(64))
    path: Mapped[str] = mapped_column(String(512))
    source_sha256: Mapped[str] = mapped_column(String(64))
    harness_sha256: Mapped[str] = mapped_column(String(64))
    image_id: Mapped[str] = mapped_column(String(71))
    submitted_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("operator_accounts.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    script: Mapped["TestScript"] = relationship(back_populates="program")
    submitter: Mapped["OperatorAccount"] = relationship(foreign_keys=[submitted_by])
    approver: Mapped["OperatorAccount | None"] = relationship(foreign_keys=[approved_by])


class CodeLink(Item, Base):
    __tablename__ = "code_links"
    __table_args__ = (
        UniqueConstraint(
            "requirement_id",
            "commit_sha",
            "path",
            "start_line",
            "end_line",
            name="uq_code_link_location",
        ),
    )

    requirement_id: Mapped[UUID] = mapped_column(ForeignKey("story_subtasks.id"), index=True)
    commit_sha: Mapped[str] = mapped_column(String(64))
    path: Mapped[str] = mapped_column(String(512))
    start_line: Mapped[int]
    end_line: Mapped[int]
    blob_sha256: Mapped[str] = mapped_column(String(64))


class Release(Item, Base):
    __tablename__ = "releases"
    __table_args__ = (UniqueConstraint("feature_id", "version", name="uq_feature_release_version"),)

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    version: Mapped[str] = mapped_column(String(48))
    manifest: Mapped[dict] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checks: Mapped[list["ReleaseCheck"]] = relationship(
        order_by=lambda: (ReleaseCheck.created_at.desc(), ReleaseCheck.id),
    )
    authorization: Mapped["ReleaseAuthorization | None"] = relationship()


class VerificationOutcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"


class ReleaseCheck(Item, Base):
    __tablename__ = "release_checks"

    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"), index=True)
    outcome: Mapped[VerificationOutcome] = mapped_column(
        DatabaseEnum(VerificationOutcome, native_enum=False, create_constraint=True),
    )
    detail: Mapped[str] = mapped_column(String(200))
    actual_rows: Mapped[int | None]
    actual_sha256: Mapped[str | None] = mapped_column(String(64))


class RawBatch(Item, Base):
    __tablename__ = "raw_batches"
    __table_args__ = (UniqueConstraint("feature_id", "sha256", name="uq_feature_batch_sha256"),)

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    filename: Mapped[str] = mapped_column(String(200))
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    row_count: Mapped[int]
    columns: Mapped[list[str]] = mapped_column(JSON)


class PipelineStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class PipelineStage(StrEnum):
    RAW = "raw"
    MAPPING = "mapping"
    SPARK = "spark"
    QUALITY = "quality"
    PUBLICATION = "publication"


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"

    # Monotonic attempt IDs order publications even if overlapping jobs finish out of order.
    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("raw_batches.id"), index=True)
    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"), index=True)
    verification_id: Mapped[UUID] = mapped_column(ForeignKey("release_checks.id"))
    deployment_id: Mapped[int | None] = mapped_column(
        ForeignKey("production_deployments.id", name="fk_pipeline_runs_deployment"), index=True
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[PipelineStatus] = mapped_column(
        DatabaseEnum(PipelineStatus, native_enum=False, create_constraint=True),
    )
    detail: Mapped[str] = mapped_column(String(200))
    output: Mapped[list[dict] | None] = mapped_column(JSON(none_as_null=True), deferred=True)
    output_rows: Mapped[int | None]
    output_sha256: Mapped[str | None] = mapped_column(String(64))
    batch: Mapped["RawBatch"] = relationship()
    release: Mapped["Release"] = relationship()
    flow_trace: Mapped["PipelineRunTrace | None"] = relationship()
    control: Mapped["PipelineRunControl | None"] = relationship()


class PipelineRunTrace(Base):
    __tablename__ = "pipeline_run_traces"
    __table_args__ = (
        CheckConstraint(
            "(mapped_content IS NULL) = (mapped_sha256 IS NULL)", name="ck_trace_mapped_snapshot"
        ),
    )

    run_id: Mapped[int] = mapped_column(ForeignKey("pipeline_runs.id"), primary_key=True)
    mapped_content: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    mapped_sha256: Mapped[str | None] = mapped_column(String(64))
    failed_stage: Mapped[PipelineStage | None] = mapped_column(
        DatabaseEnum(PipelineStage, native_enum=False, create_constraint=True),
    )


class PipelineRunControl(Base):
    __tablename__ = "pipeline_run_controls"
    __table_args__ = (
        CheckConstraint(
            "(requested_by IS NULL) = (requested_at IS NULL)", name="ck_pipeline_stop_request"
        ),
        CheckConstraint(
            "stopped_at IS NULL OR requested_at IS NOT NULL", name="ck_pipeline_stop_acknowledged"
        ),
    )

    run_id: Mapped[int] = mapped_column(ForeignKey("pipeline_runs.id"), primary_key=True)
    requested_by: Mapped[UUID | None] = mapped_column(ForeignKey("operator_accounts.id"))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requester: Mapped["OperatorAccount | None"] = relationship()


class ReferenceVersion(Item, Base):
    __tablename__ = "reference_versions"
    __table_args__ = (
        UniqueConstraint("feature_id", "name", "version", name="uq_feature_reference_version"),
    )

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    version: Mapped[str] = mapped_column(String(48))
    entries: Mapped[list[dict]] = mapped_column(JSON)


class MappingVersion(Item, Base):
    __tablename__ = "mapping_versions"
    __table_args__ = (
        UniqueConstraint("feature_id", "name", "version", name="uq_feature_mapping_version"),
    )

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    version: Mapped[str] = mapped_column(String(48))
    definition: Mapped[dict] = mapped_column(JSON)


class SchedulerLock(Base):
    __tablename__ = "scheduler_lock"

    id: Mapped[int] = mapped_column(primary_key=True)


class ScheduleInputs:
    source_batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("raw_batches.id"))
    priority: Mapped[int]
    upstream_feature_ids: Mapped[list[str]] = mapped_column(JSON)
    freshness_minutes: Mapped[int]


class ScheduleSettings(ScheduleInputs):
    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), unique=True)
    interval_minutes: Mapped[int]
    enabled: Mapped[bool]
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PipelineSchedule(Item, ScheduleSettings, Base):
    __tablename__ = "pipeline_schedules"

    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"))


class ProductionSchedule(Item, ScheduleSettings, Base):
    __tablename__ = "production_schedules"


class DispatchState(StrEnum):
    QUEUED = "queued"
    DISPATCHED = "dispatched"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


class DispatchRecord(ScheduleInputs):
    automatic: Mapped[bool]
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[DispatchState] = mapped_column(
        DatabaseEnum(DispatchState, native_enum=False, create_constraint=True),
    )
    detail: Mapped[str] = mapped_column(String(200))
    pipeline_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id"), unique=True)
    upstream_runs: Mapped[list[dict]] = mapped_column(JSON, default=list)


class ScheduleDispatch(Item, DispatchRecord, Base):
    __tablename__ = "schedule_dispatches"

    schedule_id: Mapped[UUID] = mapped_column(ForeignKey("pipeline_schedules.id"), index=True)
    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"))
    run: Mapped["PipelineRun | None"] = relationship()


class ProductionScheduleDispatch(Item, DispatchRecord, Base):
    __tablename__ = "production_schedule_dispatches"

    schedule_id: Mapped[UUID] = mapped_column(ForeignKey("production_schedules.id"), index=True)
    deployment_id: Mapped[int] = mapped_column(ForeignKey("production_deployments.id"), index=True)
    deployment: Mapped["ProductionDeployment"] = relationship()
    run: Mapped["PipelineRun | None"] = relationship()

    @property
    def release_id(self) -> UUID:
        return self.deployment.release_id


class LakehouseDataset(Item, Base):
    __tablename__ = "lakehouse_datasets"

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    artifact_key: Mapped[str] = mapped_column(String(80), unique=True)
    raw_batch_id: Mapped[UUID] = mapped_column(ForeignKey("raw_batches.id"), index=True)
    pipeline_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id"), unique=True)
    input_dataset_id: Mapped[UUID | None] = mapped_column(ForeignKey("lakehouse_datasets.id"))
    warehouse_id: Mapped[str] = mapped_column(String(64))
    table_name: Mapped[str] = mapped_column(String(128))
    snapshot_id: Mapped[int] = mapped_column(BigInteger)
    data_sha256: Mapped[str] = mapped_column(String(64))
    row_count: Mapped[int]
    columns: Mapped[list[str]] = mapped_column(JSON)


class QualityPolicyVersion(Item, Base):
    __tablename__ = "quality_policy_versions"
    __table_args__ = (
        UniqueConstraint("feature_id", "name", "version", name="uq_feature_quality_policy_version"),
    )

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    version: Mapped[str] = mapped_column(String(48))
    evaluator_sha256: Mapped[str] = mapped_column(String(64))
    rules: Mapped[list[dict]] = mapped_column(JSON)


class FindingState(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"


class QualityResult(Item, Base):
    __tablename__ = "quality_results"
    __table_args__ = (UniqueConstraint("pipeline_run_id", "rule_key", name="uq_run_quality_rule"),)

    pipeline_run_id: Mapped[int] = mapped_column(ForeignKey("pipeline_runs.id"), index=True)
    rule_key: Mapped[str] = mapped_column(String(64))
    rule_title: Mapped[str] = mapped_column(String(120))
    severity: Mapped[str] = mapped_column(String(8))
    requirement_id: Mapped[UUID | None] = mapped_column(ForeignKey("story_subtasks.id"))
    violations: Mapped[int]
    sample_rows: Mapped[list[int]] = mapped_column(JSON)
    detail: Mapped[str] = mapped_column(String(200))
    finding_state: Mapped[FindingState | None] = mapped_column(
        DatabaseEnum(FindingState, native_enum=False, create_constraint=True),
    )
    assignee: Mapped[str] = mapped_column(String(120), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    revision: Mapped[int] = mapped_column(default=0)
    run: Mapped["PipelineRun"] = relationship()


class IngestionSource(Item, Base):
    __tablename__ = "ingestion_sources"
    __table_args__ = (
        UniqueConstraint("feature_id", "name", name="uq_feature_ingestion_source_name"),
    )

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    checkpoint: Mapped[int]
    managed: Mapped["ManagedFeed | None"] = relationship()


class SourceSchemaVersion(Item, Base):
    __tablename__ = "source_schema_versions"
    __table_args__ = (
        UniqueConstraint("source_id", "version", name="uq_ingestion_source_schema_version"),
    )

    source_id: Mapped[UUID] = mapped_column(ForeignKey("ingestion_sources.id"), index=True)
    version: Mapped[int]
    columns: Mapped[list[str]] = mapped_column(JSON)
    schema_sha256: Mapped[str] = mapped_column(String(64))


class IngestionState(StrEnum):
    ACCEPTED = "accepted"
    HELD = "held"
    REJECTED = "rejected"


class IngestionReceipt(Item, Base):
    __tablename__ = "ingestion_receipts"
    __table_args__ = (
        UniqueConstraint(
            "source_id",
            "sequence",
            "sha256",
            name="uq_ingestion_source_sequence_payload",
        ),
    )

    source_id: Mapped[UUID] = mapped_column(ForeignKey("ingestion_sources.id"), index=True)
    sequence: Mapped[int]
    filename: Mapped[str] = mapped_column(String(200))
    sha256: Mapped[str] = mapped_column(String(64))
    columns: Mapped[list[str]] = mapped_column(JSON)
    row_count: Mapped[int]
    state: Mapped[IngestionState] = mapped_column(
        DatabaseEnum(IngestionState, native_enum=False, create_constraint=True),
    )
    drift: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    review_note: Mapped[str] = mapped_column(Text, default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    staged_csv: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    schema_id: Mapped[UUID | None] = mapped_column(ForeignKey("source_schema_versions.id"))
    raw_batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("raw_batches.id"), index=True)
    managed_delivery: Mapped["ManagedDelivery | None"] = relationship()


class ManagedFeed(Base):
    __tablename__ = "managed_feeds"

    source_id: Mapped[UUID] = mapped_column(ForeignKey("ingestion_sources.id"), primary_key=True)
    connection_key: Mapped[str] = mapped_column(String(48))
    schema_name: Mapped[str] = mapped_column(String(63))
    table_name: Mapped[str] = mapped_column(String(63))
    key_column: Mapped[str] = mapped_column(String(160))


class ManagedDelivery(Base):
    __tablename__ = "managed_deliveries"

    receipt_id: Mapped[UUID] = mapped_column(ForeignKey("ingestion_receipts.id"), primary_key=True)
    payload_sha256: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON, deferred=True)
    upsert_count: Mapped[int]
    delete_count: Mapped[int]


class OperatorRole(StrEnum):
    VIEWER = "viewer"
    AUTHOR = "author"
    VALIDATOR = "validator"
    OPERATOR = "operator"
    APPROVER = "approver"


class OperatorAccount(Item, Base):
    __tablename__ = "operator_accounts"

    username: Mapped[str] = mapped_column(String(64), unique=True)
    token_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    roles: Mapped[list[str]] = mapped_column(JSON)
    enabled: Mapped[bool] = mapped_column(default=True)


class OperatorSession(Base):
    __tablename__ = "operator_sessions"

    token_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"), index=True)
    credential_sha256: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    account: Mapped["OperatorAccount"] = relationship()


class ReleaseAuthorization(Base):
    __tablename__ = "release_authorizations"
    __table_args__ = (
        CheckConstraint(
            "approved_by IS NULL OR approved_by <> submitted_by",
            name="ck_release_independent_approver",
        ),
        CheckConstraint(
            "(approved_by IS NULL) = (approved_manifest_sha256 IS NULL)",
            name="ck_release_approval_fingerprint",
        ),
    )

    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"), primary_key=True)
    submitted_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[UUID | None] = mapped_column(ForeignKey("operator_accounts.id"))
    approved_manifest_sha256: Mapped[str | None] = mapped_column(String(64))
    legacy_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitter: Mapped["OperatorAccount"] = relationship(foreign_keys=[submitted_by])
    approver: Mapped["OperatorAccount | None"] = relationship(foreign_keys=[approved_by])


class ExecutionState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class ExecutionRequest(Item, Base):
    __tablename__ = "execution_requests"
    __table_args__ = (Index("ix_execution_requests_queue", "state", "created_at", "id"),)

    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"), index=True)
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("raw_batches.id"))
    deployment_id: Mapped[int | None] = mapped_column(
        ForeignKey("production_deployments.id", name="fk_execution_requests_deployment"), index=True
    )
    requested_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    state: Mapped[ExecutionState] = mapped_column(
        DatabaseEnum(ExecutionState, native_enum=False, create_constraint=True),
    )
    detail: Mapped[str] = mapped_column(String(200))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_check_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("release_checks.id"), unique=True
    )
    pipeline_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id"), unique=True)
    release: Mapped["Release"] = relationship()
    batch: Mapped["RawBatch | None"] = relationship()
    requester: Mapped["OperatorAccount"] = relationship()
    deployment: Mapped["ProductionDeployment | None"] = relationship()
    run: Mapped["PipelineRun | None"] = relationship()


class ScriptExecution(Item, Base):
    __tablename__ = "script_executions"
    __table_args__ = (
        CheckConstraint(
            "(batch_id IS NULL) <> (pipeline_run_id IS NULL)", name="ck_script_execution_snapshot"
        ),
        Index("ix_script_executions_queue", "state", "created_at", "id"),
    )

    script_id: Mapped[UUID] = mapped_column(ForeignKey("script_programs.script_id"), index=True)
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("raw_batches.id"))
    pipeline_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id"))
    snapshot_sha256: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    state: Mapped[ExecutionState] = mapped_column(
        DatabaseEnum(ExecutionState, native_enum=False, create_constraint=True),
    )
    outcome: Mapped[RunOutcome | None] = mapped_column(
        DatabaseEnum(RunOutcome, native_enum=False, create_constraint=True),
    )
    detail: Mapped[str] = mapped_column(String(240))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    program: Mapped["ScriptProgram"] = relationship()
    requester: Mapped["OperatorAccount"] = relationship()


class CodeDraft(Item, Base):
    __tablename__ = "code_drafts"

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    title: Mapped[str] = mapped_column(String(120))
    job_path: Mapped[str] = mapped_column(String(512))
    base_commit: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    creator: Mapped["OperatorAccount"] = relationship()


class ReleaseReview(Base):
    __tablename__ = "release_reviews"

    release_id: Mapped[UUID] = mapped_column(ForeignKey("releases.id"), primary_key=True)
    remote_fingerprint: Mapped[str] = mapped_column(String(64))
    target_branch: Mapped[str] = mapped_column(String(255))
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    publisher_id: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    publisher: Mapped["OperatorAccount"] = relationship()


class ReleasePromotion(Base):
    __tablename__ = "release_promotions"
    __table_args__ = (
        CheckConstraint(
            "(tag_sha IS NULL) = (promoted_at IS NULL)", name="ck_promotion_completion"
        ),
    )

    release_id: Mapped[UUID] = mapped_column(
        ForeignKey("release_reviews.release_id"), primary_key=True
    )
    verification_id: Mapped[UUID] = mapped_column(ForeignKey("release_checks.id"))
    review_tip_sha: Mapped[str] = mapped_column(String(64))
    promoter_id: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    tag_sha: Mapped[str | None] = mapped_column(String(64))
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    promoter: Mapped["OperatorAccount"] = relationship()


class ProductionDeployment(Base):
    __tablename__ = "production_deployments"

    id: Mapped[int] = mapped_column(primary_key=True)
    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    release_id: Mapped[UUID] = mapped_column(ForeignKey("release_promotions.release_id"))
    verification_id: Mapped[UUID] = mapped_column(ForeignKey("release_checks.id"))
    tag_sha: Mapped[str] = mapped_column(String(64))
    commit_sha: Mapped[str] = mapped_column(String(64))
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    deployed_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    deployed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    release: Mapped["Release"] = relationship(
        primaryjoin="foreign(ProductionDeployment.release_id) == Release.id", viewonly=True
    )
    deployer: Mapped["OperatorAccount"] = relationship()


class SavedSnapshotQuery(Item, Base):
    __tablename__ = "saved_snapshot_queries"
    __table_args__ = (
        UniqueConstraint("feature_id", "name", name="uq_snapshot_query_feature_name"),
    )

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    sql: Mapped[str] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(default=1)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    editor: Mapped["OperatorAccount"] = relationship()


class SnapshotQueryRun(Item, Base):
    __tablename__ = "snapshot_query_runs"
    __table_args__ = (
        CheckConstraint(
            "(batch_id IS NULL) <> (pipeline_run_id IS NULL)", name="ck_query_snapshot"
        ),
    )

    feature_id: Mapped[UUID] = mapped_column(ForeignKey("features.id"), index=True)
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("raw_batches.id"))
    pipeline_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id"))
    snapshot_sha256: Mapped[str] = mapped_column(String(64))
    sql: Mapped[str] = mapped_column(Text)
    executed_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    returned_rows: Mapped[int]
    truncated: Mapped[bool]
    executor: Mapped["OperatorAccount"] = relationship()


class SqlValidationCheck(Item, Base):
    __tablename__ = "sql_validation_checks"

    task_id: Mapped[UUID] = mapped_column(ForeignKey("validation_tasks.id"), index=True)
    query_id: Mapped[UUID] = mapped_column(ForeignKey("saved_snapshot_queries.id"))
    query_revision: Mapped[int]
    name: Mapped[str] = mapped_column(String(100))
    sql: Mapped[str] = mapped_column(Text)
    expected_count: Mapped[int] = mapped_column(BigInteger)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    links: Mapped[list["SqlValidationRequirement"]] = relationship(
        order_by="SqlValidationRequirement.requirement_id",
    )


class SqlValidationRequirement(Base):
    __tablename__ = "sql_validation_requirements"

    check_id: Mapped[UUID] = mapped_column(ForeignKey("sql_validation_checks.id"), primary_key=True)
    requirement_id: Mapped[UUID] = mapped_column(ForeignKey("story_subtasks.id"), primary_key=True)


class SqlValidationRun(Item, Base):
    __tablename__ = "sql_validation_runs"
    __table_args__ = (
        CheckConstraint(
            "(batch_id IS NULL) <> (pipeline_run_id IS NULL)", name="ck_sql_validation_snapshot"
        ),
    )

    check_id: Mapped[UUID] = mapped_column(ForeignKey("sql_validation_checks.id"), index=True)
    batch_id: Mapped[UUID | None] = mapped_column(ForeignKey("raw_batches.id"))
    pipeline_run_id: Mapped[int | None] = mapped_column(ForeignKey("pipeline_runs.id"))
    snapshot_sha256: Mapped[str] = mapped_column(String(64))
    executed_by: Mapped[UUID] = mapped_column(ForeignKey("operator_accounts.id"))
    outcome: Mapped[RunOutcome] = mapped_column(
        DatabaseEnum(RunOutcome, native_enum=False, create_constraint=True)
    )
    observed_count: Mapped[int | None] = mapped_column(BigInteger)
    detail: Mapped[str] = mapped_column(String(240))
    executor: Mapped["OperatorAccount"] = relationship()
