from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, PositiveInt
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from etl_workbench import models as m
from etl_workbench import production
from etl_workbench.auth import OPERATOR, Actor
from etl_workbench.database import Db, require
from etl_workbench.delivery_api import delivery_error
from etl_workbench.execution_api import RequestView, submit
from etl_workbench.git_source import GitUnavailable
from etl_workbench.pipeline_api import BatchView, RunView, list_batches, run_summaries, run_view
from etl_workbench.releases import Git
from etl_workbench.review_git import production_tag
from etl_workbench.schemas import Input, Record, Timestamp
from etl_workbench.verify_release import VerificationError

router = APIRouter(prefix="/api", tags=["Production execution"])


class DeployRelease(Input):
    release_id: UUID


class ProductionRequest(Input):
    deployment_id: PositiveInt
    batch_id: UUID


class PromotedRelease(Record):
    version: str
    tag: str
    promoted_at: Timestamp


class DeploymentView(BaseModel):
    id: int
    release_id: UUID
    version: str
    verification_id: UUID
    tag: str
    tag_sha: str
    commit_sha: str
    manifest_sha256: str
    deployed_by: str
    deployed_at: Timestamp


class ProductionView(BaseModel):
    active_deployment_id: int | None
    deployments: list[DeploymentView]
    promoted_releases: list[PromotedRelease]
    batches: list[BatchView]
    runs: list[RunView]
    latest_published_run_id: int | None


def deployment_view(deployment: m.ProductionDeployment) -> DeploymentView:
    return DeploymentView(
        id=deployment.id,
        release_id=deployment.release_id,
        version=deployment.release.version,
        verification_id=deployment.verification_id,
        tag=production_tag(deployment.release_id),
        tag_sha=deployment.tag_sha,
        commit_sha=deployment.commit_sha,
        manifest_sha256=deployment.manifest_sha256,
        deployed_by=deployment.deployer.username,
        deployed_at=deployment.deployed_at,
    )


@router.get("/features/{feature_id}/production", response_model=ProductionView)
def feature_production(feature_id: UUID, db: Db):
    require(db, m.Feature, feature_id)
    deployments = db.scalars(
        select(m.ProductionDeployment)
        .where(m.ProductionDeployment.feature_id == feature_id)
        .options(
            joinedload(m.ProductionDeployment.release), joinedload(m.ProductionDeployment.deployer)
        )
        .order_by(m.ProductionDeployment.id.desc())
        .limit(100)
    ).all()
    promoted = db.execute(
        select(m.Release.id, m.Release.version, m.ReleasePromotion.promoted_at)
        .join(m.ReleasePromotion, m.ReleasePromotion.release_id == m.Release.id)
        .where(m.Release.feature_id == feature_id, m.ReleasePromotion.promoted_at.is_not(None))
        .order_by(m.ReleasePromotion.promoted_at.desc(), m.Release.id)
    ).all()
    runs = db.scalars(
        run_summaries(feature_id).where(m.PipelineRun.deployment_id.is_not(None)).limit(100)
    ).all()
    active = deployments[0].id if deployments else None
    latest = (
        db.scalar(
            select(m.PipelineRun.id)
            .where(
                m.PipelineRun.deployment_id == active,
                m.PipelineRun.status == m.PipelineStatus.SUCCEEDED,
            )
            .order_by(m.PipelineRun.id.desc())
            .limit(1)
        )
        if active is not None
        else None
    )
    return ProductionView(
        active_deployment_id=active,
        deployments=[deployment_view(item) for item in deployments],
        promoted_releases=[
            PromotedRelease(
                id=release_id,
                version=version,
                tag=production_tag(release_id),
                promoted_at=promoted_at,
            )
            for release_id, version, promoted_at in promoted
        ],
        batches=list_batches(db, feature_id),
        runs=[run_view(run) for run in runs],
        latest_published_run_id=latest,
    )


@router.post(
    "/features/{feature_id}/production/deployments",
    response_model=DeploymentView,
    status_code=201,
    dependencies=[OPERATOR],
)
def deploy_release(
    feature_id: UUID, payload: DeployRelease, db: Db, git: Git, actor: Actor, response: Response
):
    release = require(db, m.Release, payload.release_id)
    if release.feature_id != feature_id:
        raise HTTPException(422, "Choose a promoted release from this feature.")
    try:
        deployment, created = production.activate(db, release, actor.id, git)
    except (GitUnavailable, VerificationError, ValueError) as exc:
        raise delivery_error(exc) from exc
    if not created:
        response.status_code = 200
    return deployment_view(deployment)


@router.post(
    "/features/{feature_id}/production/requests",
    response_model=RequestView,
    status_code=202,
    dependencies=[OPERATOR],
)
def request_production_batch(
    feature_id: UUID, payload: ProductionRequest, db: Db, actor: Actor, response: Response
):
    deployment = db.get(m.ProductionDeployment, payload.deployment_id)
    batch = require(db, m.RawBatch, payload.batch_id)
    if deployment is None or deployment.feature_id != feature_id or batch.feature_id != feature_id:
        raise HTTPException(422, "Choose the active deployment and a batch from this feature.")
    return submit(db, deployment.release, batch, actor, response, deployment=deployment)
