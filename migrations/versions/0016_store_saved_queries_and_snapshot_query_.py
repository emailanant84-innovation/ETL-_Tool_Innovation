"""Store saved queries and snapshot query history

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "saved_snapshot_queries",
        sa.Column("feature_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("sql", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["feature_id"],
            ["features.id"],
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["operator_accounts.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("feature_id", "name", name="uq_snapshot_query_feature_name"),
    )
    op.create_index(
        op.f("ix_saved_snapshot_queries_feature_id"),
        "saved_snapshot_queries",
        ["feature_id"],
        unique=False,
    )
    op.create_table(
        "snapshot_query_runs",
        sa.Column("feature_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("pipeline_run_id", sa.Integer(), nullable=True),
        sa.Column("snapshot_sha256", sa.String(length=64), nullable=False),
        sa.Column("sql", sa.Text(), nullable=False),
        sa.Column("executed_by", sa.Uuid(), nullable=False),
        sa.Column("returned_rows", sa.Integer(), nullable=False),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(batch_id IS NULL) <> (pipeline_run_id IS NULL)", name="ck_query_snapshot"
        ),
        sa.ForeignKeyConstraint(
            ["batch_id"],
            ["raw_batches.id"],
        ),
        sa.ForeignKeyConstraint(
            ["executed_by"],
            ["operator_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["feature_id"],
            ["features.id"],
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["pipeline_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_snapshot_query_runs_feature_id"),
        "snapshot_query_runs",
        ["feature_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_snapshot_query_runs_feature_id"), table_name="snapshot_query_runs")
    op.drop_table("snapshot_query_runs")
    op.drop_index(op.f("ix_saved_snapshot_queries_feature_id"), table_name="saved_snapshot_queries")
    op.drop_table("saved_snapshot_queries")
