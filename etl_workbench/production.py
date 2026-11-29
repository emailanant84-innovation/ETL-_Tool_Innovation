"""Activate promoted artifacts and validate their deployment before a production run."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from etl_workbench import models as m
from etl_workbench import pipeline, verify_release
from etl_workbench.database import lock_scheduler
from etl_workbench.git_source import GitSource
from etl_workbench.review_git import DeliveryConflict, ReviewGit, production_tag, review_settings
from etl_workbench.schemas import ReleaseManifest


def active_deployment(db: Session, feature_id: UUID) -> m.ProductionDeployment | None:
    return db.scalar(
        select(m.ProductionDeployment)
        .where(m.ProductionDeployment.feature_id == feature_id)
        .order_by(m.ProductionDeployment.id.desc())
        .limit(1)
    )


def promoted_artifact(
    db: Session, release: m.Release
) -> tuple[m.ReleasePromotion, m.ReleaseReview]:
    promotion = db.get(m.ReleasePromotion, release.id)
    review = db.get(m.ReleaseReview, release.id)
    if (
        promotion is None
        or not promotion.promoted_at
        or not promotion.tag_sha
        or review is None
        or not review.published_at
        or review.manifest_sha256 != release.manifest_sha256
    ):
        raise DeliveryConflict("Promote the exact release before deploying it to production.")
    return promotion, review


def verified_promotion(
    db: Session, release: m.Release
) -> tuple[ReleaseManifest, m.ReleasePromotion, m.ReleaseReview]:
    manifest = verify_release.approved_manifest(release)
    promotion, review = promoted_artifact(db, release)
    qualifying_check = db.scalar(
        pipeline.passing_verification(promotion.verification_id)
        .where(m.Release.id == release.id)
        .limit(1)
    )
    if qualifying_check is None:
        raise verify_release.VerificationError("The promoted fixture verification is unavailable.")
    return manifest, promotion, review


def activate(
    db: Session, release: m.Release, actor_id: UUID, git: GitSource
) -> tuple[m.ProductionDeployment, bool]:
    manifest, promotion, review = verified_promotion(db, release)
    release_id = release.id
    remote = ReviewGit(git, review_settings())
    if remote.fingerprint != review.remote_fingerprint:
        raise DeliveryConflict("Use the Git destination recorded for the release promotion.")
    tag_sha = promotion.tag_sha
    db.commit()
    if remote.ref("refs/tags/" + production_tag(release_id)) != tag_sha:
        raise DeliveryConflict("The production tag differs from the recorded promotion.")

    lock_scheduler(db)
    manifest, promotion, review = verified_promotion(db, release)
    if promotion.tag_sha != tag_sha or review.remote_fingerprint != remote.fingerprint:
        raise DeliveryConflict("The promotion changed during deployment. Reload and try again.")
    current = active_deployment(db, release.feature_id)
    if (
        current is not None
        and current.release_id == release_id
        and current.tag_sha == tag_sha
        and current.manifest_sha256 == release.manifest_sha256
        and current.verification_id == promotion.verification_id
    ):
        db.commit()
        return current, False

    deployment = m.ProductionDeployment(
        feature_id=release.feature_id,
        release_id=release_id,
        verification_id=promotion.verification_id,
        tag_sha=tag_sha,
        commit_sha=manifest.commit_sha,
        manifest_sha256=release.manifest_sha256,
        deployed_by=actor_id,
        deployed_at=datetime.now(UTC),
    )
    db.add(deployment)
    db.commit()
    return deployment, True


def require_active(db: Session, deployment: m.ProductionDeployment, release: m.Release) -> None:
    current = active_deployment(db, deployment.feature_id)
    if current is None or current.id != deployment.id:
        raise DeliveryConflict(
            "The active production deployment changed. Select its latest release."
        )
    promotion, _ = promoted_artifact(db, release)
    if (
        deployment.feature_id != release.feature_id
        or deployment.release_id != release.id
        or deployment.manifest_sha256 != release.manifest_sha256
        or deployment.commit_sha != release.manifest.get("commit_sha")
        or deployment.tag_sha != promotion.tag_sha
        or deployment.verification_id != promotion.verification_id
    ):
        raise DeliveryConflict("The deployment no longer matches the promoted release.")
