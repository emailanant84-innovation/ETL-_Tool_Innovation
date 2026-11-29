"""capture pipeline run stages

Revision ID: 0020
Revises: 0019
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pipeline_run_traces",
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("mapped_content", sa.LargeBinary(), nullable=True),
        sa.Column("mapped_sha256", sa.String(length=64), nullable=True),
        sa.Column(
            "failed_stage",
            sa.Enum(
                "RAW",
                "MAPPING",
                "SPARK",
                "QUALITY",
                "PUBLICATION",
                name="pipelinestage",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=True,
        ),
        sa.CheckConstraint(
            "(mapped_content IS NULL) = (mapped_sha256 IS NULL)", name="ck_trace_mapped_snapshot"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["pipeline_runs.id"],
        ),
        sa.PrimaryKeyConstraint("run_id"),
    )


def downgrade() -> None:
    op.drop_table("pipeline_run_traces")
