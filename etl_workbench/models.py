from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, func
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


class TestScript(Item, Base):
    __tablename__ = "test_scripts"

    task_id: Mapped[UUID] = mapped_column(ForeignKey("validation_tasks.id"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    source: Mapped[str] = mapped_column(Text)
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
