from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import case, select, update
from sqlalchemy.orm import Session

from etl_workbench import models as m


def stage_task(db: Session, feature_id: UUID, stage: m.ValidationStage) -> m.ValidationTask:
    task = db.scalar(
        select(m.ValidationTask)
        .join(m.ValidationEpic)
        .where(m.ValidationEpic.feature_id == feature_id, m.ValidationTask.stage == stage)
    )
    if task is None:
        raise HTTPException(404, "Feature or validation task not found.")
    return task


def lock_final_review(db: Session, epic_id: UUID, *, invalidate: bool = False) -> None:
    # Serialize evidence writes and sign-off for this epic on SQLite and PostgreSQL.
    status = m.ValidationTask.status
    if invalidate:
        status = case(
            (m.ValidationTask.status == m.TaskStatus.COMPLETE, m.TaskStatus.IN_PROGRESS.name),
            else_=m.ValidationTask.status,
        )
    db.execute(
        update(m.ValidationTask)
        .where(
            m.ValidationTask.epic_id == epic_id,
            m.ValidationTask.stage == m.ValidationStage.FINAL_REVIEW,
        )
        .values(status=status)
        .execution_options(synchronize_session=False)
    )


def technical_requirements(db: Session, feature_id: UUID, ids: list[UUID]) -> list[UUID]:
    requirements = db.scalars(
        select(m.StorySubtask.id)
        .join(m.Story)
        .where(
            m.Story.feature_id == feature_id,
            m.StorySubtask.kind == m.SubtaskKind.TECHNICAL_REQUIREMENT,
            m.StorySubtask.id.in_(ids),
        )
    ).all()
    if len(requirements) != len(ids):
        raise HTTPException(422, "Select technical requirements belonging to this feature.")
    return list(requirements)
