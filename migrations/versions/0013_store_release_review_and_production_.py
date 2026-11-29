"""Store release review and production promotions

Revision ID: 0013
Revises: 0012
"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "release_reviews",
        sa.Column("release_id", sa.Uuid(), nullable=False),
        sa.Column("remote_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("target_branch", sa.String(length=255), nullable=False),
        sa.Column("manifest_sha256", sa.String(length=64), nullable=False),
        sa.Column("publisher_id", sa.Uuid(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["publisher_id"],
            ["operator_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["release_id"],
            ["releases.id"],
        ),
        sa.PrimaryKeyConstraint("release_id"),
    )
    op.create_table(
        "release_promotions",
        sa.Column("release_id", sa.Uuid(), nullable=False),
        sa.Column("verification_id", sa.Uuid(), nullable=False),
        sa.Column("review_tip_sha", sa.String(length=64), nullable=False),
        sa.Column("promoter_id", sa.Uuid(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tag_sha", sa.String(length=64), nullable=True),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(tag_sha IS NULL) = (promoted_at IS NULL)", name="ck_promotion_completion"
        ),
        sa.ForeignKeyConstraint(
            ["promoter_id"],
            ["operator_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["release_id"],
            ["release_reviews.release_id"],
        ),
        sa.ForeignKeyConstraint(
            ["verification_id"],
            ["release_checks.id"],
        ),
        sa.PrimaryKeyConstraint("release_id"),
    )


def downgrade() -> None:
    op.drop_table("release_promotions")
    op.drop_table("release_reviews")
