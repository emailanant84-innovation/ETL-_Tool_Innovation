from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from etl_workbench import models as m
from etl_workbench import schemas as s
from etl_workbench.database import Db, require
from etl_workbench.git_source import (
    GitSource,
    GitUnavailable,
    configured_git_source,
    excerpt,
    sha256,
)
from etl_workbench.mapping_engine import prepare_input
from etl_workbench.mappings import feature_mapping
from etl_workbench.quality_api import feature_policy
from etl_workbench.release_contract import HARNESS, canonical_json, fingerprint_fixture

router = APIRouter(prefix="/api", tags=["Git traceability and releases"])
Git = Annotated[GitSource, Depends(configured_git_source)]


@router.post(
    "/requirements/{requirement_id}/code-links", status_code=201, response_model=s.CodeLinkView
)
def create_code_link(requirement_id: UUID, payload: s.CodeLinkCreate, db: Db, git: Git):
    requirement = require(db, m.StorySubtask, requirement_id)
    if requirement.kind != m.SubtaskKind.TECHNICAL_REQUIREMENT:
        raise HTTPException(422, "Code links belong to technical requirements.")
    try:
        blob = git.read_blob(payload.commit_sha, payload.path)
        excerpt(blob, payload.start_line, payload.end_line)
    except (GitUnavailable, ValueError) as exc:
        raise source_error(exc) from exc

    link = m.CodeLink(
        requirement_id=requirement_id, blob_sha256=sha256(blob), **payload.model_dump()
    )
    db.add(link)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "This code range is already linked to the requirement.") from exc
    return link


@router.get("/code-links/{link_id}", response_model=s.CodeExcerpt)
def read_code_link(link_id: UUID, db: Db, git: Git):
    link = require(db, m.CodeLink, link_id)
    try:
        blob = git.read_blob(link.commit_sha, link.path)
        if sha256(blob) != link.blob_sha256:
            raise ValueError("The Git file no longer matches the recorded fingerprint.")
        source = excerpt(blob, link.start_line, link.end_line)
    except (GitUnavailable, ValueError) as exc:
        raise source_error(exc) from exc
    return s.CodeExcerpt(**s.CodeLinkView.model_validate(link).model_dump(), source=source)


def source_error(exc: GitUnavailable | ValueError) -> HTTPException:
    return HTTPException(503 if isinstance(exc, GitUnavailable) else 422, str(exc))


def source_file(git: GitSource, commit: str, path: str) -> tuple[s.ManifestFile, bytes]:
    blob = git.read_blob(commit, path)
    return s.ManifestFile(path=path, sha256=sha256(blob)), blob


@router.get(
    "/features/{feature_id}/releases",
    response_model=list[s.ReleaseView],
    response_model_exclude_unset=True,
)
def list_releases(feature_id: UUID, db: Db):
    require(db, m.Feature, feature_id)
    return db.scalars(
        select(m.Release)
        .where(m.Release.feature_id == feature_id)
        .options(selectinload(m.Release.checks))
        .order_by(m.Release.created_at.desc(), m.Release.id)
    ).all()


@router.post(
    "/features/{feature_id}/releases",
    status_code=201,
    response_model=s.ReleaseView,
    response_model_exclude_unset=True,
)
def create_release(feature_id: UUID, payload: s.ReleaseCreate, db: Db, git: Git):
    require(db, m.Feature, feature_id)
    if not (
        payload.job_path.endswith(".py")
        and payload.input_path.endswith(".csv")
        and payload.expected_path.endswith(".jsonl")
    ):
        raise HTTPException(422, "Choose a Python job, CSV input, and JSONL expected output.")
    mapping = feature_mapping(db, feature_id, payload.mapping_id) if payload.mapping_id else None
    policy = (
        feature_policy(db, feature_id, payload.quality_policy_id)
        if payload.quality_policy_id
        else None
    )
    try:
        job, job_data = source_file(git, payload.commit_sha, payload.job_path)
        compile(job_data, payload.job_path, "exec")
        input_file, input_data = source_file(git, payload.commit_sha, payload.input_path)
        prepare_input(input_data, mapping)
        expected_file, expected_data = source_file(git, payload.commit_sha, payload.expected_path)
        expected = fingerprint_fixture(expected_data)
    except SyntaxError as exc:
        raise HTTPException(422, "The job file must contain valid Python.") from exc
    except (GitUnavailable, ValueError) as exc:
        raise source_error(exc) from exc

    requirements = db.scalars(
        select(m.StorySubtask)
        .join(m.Story)
        .where(
            m.Story.feature_id == feature_id,
            m.StorySubtask.kind == m.SubtaskKind.TECHNICAL_REQUIREMENT,
        )
        .order_by(m.StorySubtask.id)
        .options(selectinload(m.StorySubtask.code_links))
    ).all()
    manifest = s.ReleaseManifest(
        mapping=mapping,
        quality_policy=policy,
        feature_id=feature_id,
        version=payload.version,
        commit_sha=payload.commit_sha,
        image_id=payload.image_id,
        harness_sha256=sha256(HARNESS.read_bytes()),
        job=job,
        input_file=input_file,
        expected_file=expected_file,
        expected_rows=expected.count,
        expected_rows_sha256=expected.sha256,
        requirements=[
            s.RequirementSnapshot(
                id=req.id,
                title=req.title,
                description=req.description,
                code_links=[
                    s.CodeLinkView.model_validate(link)
                    for link in req.code_links
                    if link.commit_sha == payload.commit_sha
                ],
            )
            for req in requirements
        ],
    ).model_dump(mode="json")
    if mapping is None:
        manifest.pop("mapping")
    if policy is None:
        manifest.pop("quality_policy")

    release = m.Release(
        feature_id=feature_id,
        version=payload.version,
        manifest=manifest,
        manifest_sha256=sha256(canonical_json(manifest)),
    )
    db.add(release)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "This release version already exists for the feature.") from exc
    return release


@router.post(
    "/releases/{release_id}/approve",
    response_model=s.ReleaseView,
    response_model_exclude_unset=True,
)
def approve_release(release_id: UUID, payload: s.ReleaseApprove, db: Db):
    release = require(db, m.Release, release_id)
    if (
        release.manifest_sha256 != payload.manifest_sha256
        or sha256(canonical_json(release.manifest)) != payload.manifest_sha256
    ):
        raise HTTPException(409, "The release manifest does not match the reviewed fingerprint.")
    db.execute(
        update(m.Release)
        .where(m.Release.id == release_id, m.Release.approved_at.is_(None))
        .values(approved_at=datetime.now(UTC))
    )
    db.commit()
    return release
