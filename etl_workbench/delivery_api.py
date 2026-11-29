from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from etl_workbench import models as m
from etl_workbench.auth import AUTHOR, OPERATOR, Actor
from etl_workbench.database import Db, require
from etl_workbench.git_source import GitUnavailable
from etl_workbench.pipeline import passing_verification
from etl_workbench.release_contract import canonical_json
from etl_workbench.releases import Git, source_error
from etl_workbench.review_git import (
    DeliveryConflict,
    ReviewGit,
    production_tag,
    review_branch,
    review_settings,
)
from etl_workbench.schemas import Timestamp, as_utc
from etl_workbench.verify_release import VerificationError, approved_manifest, checked_manifest

router = APIRouter(prefix="/api", tags=["Git review and production promotion"])


class ReviewView(BaseModel):
    branch: str
    target_branch: str
    compare_url: str | None
    publisher: str
    published_at: Timestamp | None


class PromotionView(BaseModel):
    tag: str
    tag_sha: str | None
    verification_id: UUID
    review_tip_sha: str
    promoter: str
    requested_at: Timestamp
    promoted_at: Timestamp | None


class DeliveryView(BaseModel):
    configured: bool
    target_branch: str
    review: ReviewView | None
    promotion: PromotionView | None


def view_delivery(db: Session, release_id: UUID) -> DeliveryView:
    settings = review_settings()
    review = db.get(m.ReleaseReview, release_id)
    promotion = db.get(m.ReleasePromotion, release_id)
    return DeliveryView(
        configured=bool(settings.remote_name),
        target_branch=review.target_branch if review else settings.target_branch,
        review=ReviewView(
            branch=review_branch(release_id),
            target_branch=review.target_branch,
            compare_url=settings.compare_url(release_id, review.target_branch),
            publisher=review.publisher.username,
            published_at=review.published_at,
        )
        if review
        else None,
        promotion=PromotionView(
            tag=production_tag(release_id),
            tag_sha=promotion.tag_sha,
            verification_id=promotion.verification_id,
            review_tip_sha=promotion.review_tip_sha,
            promoter=promotion.promoter.username,
            requested_at=promotion.requested_at,
            promoted_at=promotion.promoted_at,
        )
        if promotion
        else None,
    )


def stage_once[T: (m.ReleaseReview, m.ReleasePromotion)](db: Session, attempt: T) -> T:
    release_id = attempt.release_id
    model = type(attempt)
    existing = db.get(model, release_id)
    if existing is not None:
        return existing
    db.add(attempt)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.get(model, release_id)
        if existing is None:
            raise
        return existing
    return attempt


def check_destination(review: m.ReleaseReview, remote: ReviewGit, manifest_sha256: str) -> None:
    if review.remote_fingerprint != remote.fingerprint:
        raise DeliveryConflict(
            "Use the Git destination and target branch recorded for this release."
        )
    if review.manifest_sha256 != manifest_sha256:
        raise DeliveryConflict("The release manifest differs from the published review.")


def delivery_error(exc: GitUnavailable | VerificationError | ValueError) -> HTTPException:
    if isinstance(exc, DeliveryConflict):
        return HTTPException(409, str(exc))
    if isinstance(exc, VerificationError):
        return HTTPException(422, str(exc))
    return source_error(exc)


@router.get("/releases/{release_id}/delivery", response_model=DeliveryView)
def read_delivery(release_id: UUID, db: Db):
    require(db, m.Release, release_id)
    return view_delivery(db, release_id)


@router.post(
    "/releases/{release_id}/delivery/review", response_model=DeliveryView, dependencies=[AUTHOR]
)
def publish_review(release_id: UUID, db: Db, git: Git, actor: Actor):
    release = require(db, m.Release, release_id)
    try:
        manifest = checked_manifest(release)
        git.require_commit(manifest.commit_sha)
        remote = ReviewGit(git, review_settings())
        review = stage_once(
            db,
            m.ReleaseReview(
                release_id=release_id,
                remote_fingerprint=remote.fingerprint,
                target_branch=remote.branch,
                manifest_sha256=release.manifest_sha256,
                publisher_id=actor.id,
            ),
        )
        check_destination(review, remote, release.manifest_sha256)
        # The durable intent precedes the external write, so retries preserve attribution.
        db.commit()
        remote.publish("refs/heads/" + review_branch(release_id), manifest.commit_sha)
    except (GitUnavailable, VerificationError, ValueError) as exc:
        raise delivery_error(exc) from exc
    db.execute(
        update(m.ReleaseReview)
        .where(m.ReleaseReview.release_id == release_id, m.ReleaseReview.published_at.is_(None))
        .values(published_at=datetime.now(UTC))
    )
    db.commit()
    return view_delivery(db, release_id)


@router.post(
    "/releases/{release_id}/delivery/promote", response_model=DeliveryView, dependencies=[OPERATOR]
)
def promote_release(release_id: UUID, db: Db, git: Git, actor: Actor):
    release = require(db, m.Release, release_id)
    promotion = db.get(m.ReleasePromotion, release_id)
    if promotion is not None and promotion.promoted_at is not None:
        return view_delivery(db, release_id)

    try:
        manifest = approved_manifest(release)
        verification_id = db.scalar(
            passing_verification().where(m.Release.id == release_id).limit(1)
        )
        if verification_id is None:
            raise VerificationError("The release needs passing fixture verification.")
        review = db.get(m.ReleaseReview, release_id)
        if review is None or review.published_at is None:
            raise DeliveryConflict("Publish the review branch before promoting the release.")
        remote = ReviewGit(git, review_settings())
        digest = release.manifest_sha256
        check_destination(review, remote, digest)
        promoter_id = actor.id
        db.commit()
        reviewed_tip = remote.reviewed_tip(manifest.commit_sha)
        promotion = stage_once(
            db,
            m.ReleasePromotion(
                release_id=release_id,
                verification_id=verification_id,
                review_tip_sha=reviewed_tip,
                promoter_id=promoter_id,
                requested_at=datetime.now(UTC),
            ),
        )
        tag = production_tag(release_id)
        metadata = canonical_json(
            {
                "release_id": str(release_id),
                "feature_id": str(manifest.feature_id),
                "version": manifest.version,
                "manifest_sha256": digest,
                "verification_id": str(promotion.verification_id),
                "review_target": remote.branch,
                "review_tip_sha": promotion.review_tip_sha,
                "promoter_id": str(promotion.promoter_id),
            }
        )
        requested_at = int(as_utc(promotion.requested_at).timestamp())
        db.commit()
        tag_sha = remote.annotated_tag(tag, manifest.commit_sha, requested_at, metadata)
        remote.publish("refs/tags/" + tag, tag_sha)
    except (GitUnavailable, VerificationError, ValueError) as exc:
        raise delivery_error(exc) from exc

    db.execute(
        update(m.ReleasePromotion)
        .where(
            m.ReleasePromotion.release_id == release_id, m.ReleasePromotion.promoted_at.is_(None)
        )
        .values(tag_sha=tag_sha, promoted_at=datetime.now(UTC))
    )
    db.commit()
    return view_delivery(db, release_id)
