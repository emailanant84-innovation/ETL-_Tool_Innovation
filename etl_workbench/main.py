from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from etl_workbench import models as m
from etl_workbench import schemas as s
from etl_workbench import script_execution
from etl_workbench.auth import AUTHENTICATED, AUTHOR, VALIDATOR, Actor
from etl_workbench.auth import router as auth_router
from etl_workbench.database import Db, build_engine, database_url, require
from etl_workbench.delivery_api import router as delivery_router
from etl_workbench.drafts_api import router as drafts_router
from etl_workbench.execution_api import router as execution_router
from etl_workbench.final_review_api import router as final_review_router
from etl_workbench.git_source import GitUnavailable, configured_git_source
from etl_workbench.ingestion_api import router as ingestion_router
from etl_workbench.lakehouse_api import router as lakehouse_router
from etl_workbench.mappings import router as mappings_router
from etl_workbench.pipeline_api import router as pipeline_router
from etl_workbench.pipeline_flow_api import router as pipeline_flow_router
from etl_workbench.production_api import router as production_router
from etl_workbench.quality_api import router as quality_router
from etl_workbench.query_api import router as query_router
from etl_workbench.releases import router as releases_router
from etl_workbench.schedule_api import router as schedule_router
from etl_workbench.script_execution_api import router as script_execution_router
from etl_workbench.sql_validation_api import router as sql_validation_router
from etl_workbench.validation import lock_final_review, stage_task, technical_requirements
from etl_workbench.verify_release import VerificationError

public_router = APIRouter(prefix="/api")
router = APIRouter(prefix="/api")


def script_view(script: m.TestScript) -> s.ScriptView:
    program = script.program
    return s.ScriptView(
        id=script.id,
        title=script.title,
        source=script.source,
        requirement_ids=[link.requirement_id for link in script.links],
        program=s.ScriptProgramView(
            runtime=program.runtime,
            commit_sha=program.commit_sha,
            path=program.path,
            source_sha256=program.source_sha256,
            harness_sha256=program.harness_sha256,
            image_id=program.image_id,
            submitted_by=program.submitter.username,
            approved_by=program.approver.username if program.approver else None,
            approved_at=s.as_utc(program.approved_at) if program.approved_at else None,
        )
        if program
        else None,
    )


def feature_view(feature: m.Feature) -> s.FeatureView:
    tasks = feature.validation_epic.tasks
    return s.FeatureView(
        **s.WorkflowView.model_validate(feature).model_dump(),
        stories=[s.StoryView.model_validate(story) for story in feature.stories],
        validation_epic=s.ValidationEpicView.model_validate(feature.validation_epic),
        scripts=[script_view(script) for task in tasks for script in task.scripts],
        findings=[
            s.FindingView.model_validate(finding) for task in tasks for finding in task.findings
        ],
    )


@public_router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/features", response_model=list[s.WorkflowView])
def list_features(db: Db):
    return db.scalars(select(m.Feature).order_by(m.Feature.created_at, m.Feature.id)).all()


@router.post("/features", status_code=201, response_model=s.FeatureView, dependencies=[AUTHOR])
def create_feature(payload: s.WorkItemCreate, db: Db):
    feature = m.Feature(
        **payload.model_dump(),
        validation_epic=m.ValidationEpic(
            tasks=[
                m.ValidationTask(stage=stage, position=index)
                for index, stage in enumerate(m.ValidationStage)
            ],
        ),
    )
    db.add(feature)
    db.commit()
    return feature_view(feature)


@router.get("/features/{feature_id}", response_model=s.FeatureView)
def get_feature(feature_id: UUID, db: Db):
    epic = selectinload(m.Feature.validation_epic).selectinload(m.ValidationEpic.tasks)
    feature = db.scalar(
        select(m.Feature)
        .where(m.Feature.id == feature_id)
        .options(
            selectinload(m.Feature.stories)
            .selectinload(m.Story.subtasks)
            .selectinload(m.StorySubtask.code_links),
            epic.selectinload(m.ValidationTask.scripts).selectinload(m.TestScript.links),
            epic.selectinload(m.ValidationTask.scripts).selectinload(m.TestScript.program),
            epic.selectinload(m.ValidationTask.findings),
        )
    )
    if feature is None:
        raise HTTPException(404, "Feature not found.")
    view = feature_view(feature)
    for task in view.validation_epic.tasks:
        if task.stage != m.ValidationStage.FINAL_REVIEW or task.status != m.TaskStatus.COMPLETE:
            continue
        signed = db.scalar(
            select(m.FinalReviewSignoff.id).where(m.FinalReviewSignoff.task_id == task.id).limit(1)
        )
        if signed is None:
            task.status = m.TaskStatus.IN_PROGRESS
    return view


@router.patch("/features/{feature_id}/status", response_model=s.WorkflowView, dependencies=[AUTHOR])
def update_feature(feature_id: UUID, payload: s.WorkflowUpdate, db: Db):
    feature = require(db, m.Feature, feature_id)
    feature.status = payload.status
    db.commit()
    return feature


@router.post(
    "/features/{feature_id}/stories",
    status_code=201,
    response_model=s.StoryView,
    dependencies=[AUTHOR],
)
def create_story(feature_id: UUID, payload: s.WorkItemCreate, db: Db):
    require(db, m.Feature, feature_id)
    story = m.Story(feature_id=feature_id, **payload.model_dump())
    db.add(story)
    db.commit()
    return story


@router.patch("/stories/{story_id}/status", response_model=s.WorkflowView, dependencies=[AUTHOR])
def update_story(story_id: UUID, payload: s.WorkflowUpdate, db: Db):
    story = require(db, m.Story, story_id)
    story.status = payload.status
    db.commit()
    return story


@router.post(
    "/stories/{story_id}/subtasks",
    status_code=201,
    response_model=s.SubtaskView,
    dependencies=[AUTHOR],
)
def create_subtask(story_id: UUID, payload: s.SubtaskCreate, db: Db):
    story = require(db, m.Story, story_id)
    if payload.kind == m.SubtaskKind.TECHNICAL_REQUIREMENT:
        task = stage_task(db, story.feature_id, m.ValidationStage.FINAL_REVIEW)
        lock_final_review(db, task.epic_id, invalidate=True)
    subtask = m.StorySubtask(story_id=story_id, **payload.model_dump())
    db.add(subtask)
    db.commit()
    return subtask


@router.patch("/subtasks/{subtask_id}/status", response_model=s.SubtaskView, dependencies=[AUTHOR])
def update_subtask(subtask_id: UUID, payload: s.WorkflowUpdate, db: Db):
    subtask = require(db, m.StorySubtask, subtask_id)
    subtask.status = payload.status
    db.commit()
    return subtask


@router.put(
    "/features/{feature_id}/script-plan",
    response_model=s.ValidationTaskView,
    dependencies=[VALIDATOR],
)
def update_script_plan(feature_id: UUID, payload: s.PlanUpdate, db: Db):
    task = stage_task(db, feature_id, m.ValidationStage.SCRIPT_PLAN)
    task.status = payload.status
    task.completion_note = payload.completion_note
    db.commit()
    return task


@router.patch(
    "/validation-tasks/{task_id}/status",
    response_model=s.ValidationTaskView,
    dependencies=[VALIDATOR],
)
def update_validation_task(task_id: UUID, payload: s.TaskUpdate, db: Db):
    task = require(db, m.ValidationTask, task_id)
    if task.stage == m.ValidationStage.FINAL_REVIEW:
        if payload.status == m.TaskStatus.COMPLETE:
            raise HTTPException(409, "Use Final Review sign-off to complete this task.")
        lock_final_review(db, task.epic_id)
        db.refresh(task)
    task.status = payload.status
    db.commit()
    return task


@router.post(
    "/features/{feature_id}/scripts",
    status_code=201,
    response_model=s.ScriptView,
    dependencies=[VALIDATOR],
)
def create_script(feature_id: UUID, payload: s.ScriptCreate, db: Db, actor: Actor):
    task = stage_task(db, feature_id, m.ValidationStage.SCRIPT_EXECUTION)
    requirements = technical_requirements(db, feature_id, payload.requirement_ids)
    source, program = payload.source, None
    if payload.program is not None:
        try:
            source, program = script_execution.pin_program(
                configured_git_source(), payload.program, actor.id
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (GitUnavailable, VerificationError) as exc:
            raise HTTPException(503, str(exc)) from exc
    script = m.TestScript(
        task_id=task.id,
        title=payload.title,
        source=source,
        program=program,
        links=[m.ScriptRequirementLink(requirement_id=item_id) for item_id in requirements],
    )
    lock_final_review(db, task.epic_id, invalidate=True)
    db.add(script)
    db.commit()
    return script_view(script)


@router.post(
    "/features/{feature_id}/findings",
    status_code=201,
    response_model=s.FindingView,
    dependencies=[VALIDATOR],
)
def create_finding(feature_id: UUID, payload: s.WorkItemCreate, db: Db):
    task = stage_task(db, feature_id, m.ValidationStage.SCRIPT_FINDINGS)
    lock_final_review(db, task.epic_id, invalidate=True)
    finding = m.Finding(task_id=task.id, **payload.model_dump())
    db.add(finding)
    db.commit()
    return finding


@router.patch(
    "/findings/{finding_id}/status", response_model=s.FindingView, dependencies=[VALIDATOR]
)
def update_finding(finding_id: UUID, payload: s.TaskUpdate, db: Db):
    finding = require(db, m.Finding, finding_id)
    task = require(db, m.ValidationTask, finding.task_id)
    lock_final_review(db, task.epic_id)
    db.refresh(finding)
    if finding.status != payload.status:
        lock_final_review(db, task.epic_id, invalidate=True)
    finding.status = payload.status
    db.commit()
    return finding


def run_view(run: m.ScriptRun, script_title: str) -> s.RunView:
    return s.RunView(
        id=run.id,
        script_id=run.script_id,
        outcome=run.outcome,
        notes=run.notes,
        created_at=run.created_at if run.created_at.tzinfo else run.created_at.replace(tzinfo=UTC),
        script_title=script_title,
    )


@router.post(
    "/scripts/{script_id}/runs", status_code=201, response_model=s.RunView, dependencies=[VALIDATOR]
)
def record_script_run(script_id: UUID, payload: s.RunCreate, db: Db):
    script = require(db, m.TestScript, script_id)
    if script.program is None:
        task = require(db, m.ValidationTask, script.task_id)
        lock_final_review(db, task.epic_id, invalidate=True)
    run = m.ScriptRun(script_id=script_id, created_at=datetime.now(UTC), **payload.model_dump())
    db.add(run)
    db.commit()
    return run_view(run, script.title)


@router.get("/features/{feature_id}/runs", response_model=list[s.RunView])
def list_script_runs(feature_id: UUID, db: Db):
    task = stage_task(db, feature_id, m.ValidationStage.SCRIPT_EXECUTION)
    runs = db.execute(
        select(m.ScriptRun, m.TestScript.title)
        .join(m.TestScript)
        .where(m.TestScript.task_id == task.id)
        .order_by(m.ScriptRun.created_at.desc(), m.ScriptRun.id)
    )
    return [run_view(run, title) for run, title in runs]


def create_app(url: str | None = None, *, serve_web: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = build_engine(url or database_url())
        app.state.engine = engine
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(title="Enterprise ETL Workbench", version="0.1.0", lifespan=lifespan)
    app.include_router(public_router)
    app.include_router(auth_router)
    for protected in (
        router,
        releases_router,
        pipeline_router,
        pipeline_flow_router,
        production_router,
        mappings_router,
        lakehouse_router,
        quality_router,
        query_router,
        sql_validation_router,
        script_execution_router,
        final_review_router,
        ingestion_router,
        schedule_router,
        execution_router,
        drafts_router,
        delivery_router,
    ):
        app.include_router(protected, dependencies=[AUTHENTICATED])
    web_dist = Path(__file__).resolve().parents[1] / "web" / "dist"
    if serve_web and web_dist.is_dir():
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="workbench")
    return app


app = create_app(serve_web=True)
