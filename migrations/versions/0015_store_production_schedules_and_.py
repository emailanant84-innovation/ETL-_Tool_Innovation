"""Store production schedules and dispatches

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "production_schedules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("feature_id", sa.Uuid(), nullable=False),
        sa.Column("interval_minutes", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("next_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_batch_id", sa.Uuid(), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("upstream_feature_ids", sa.JSON(), nullable=False),
        sa.Column("freshness_minutes", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["feature_id"],
            ["features.id"],
        ),
        sa.ForeignKeyConstraint(
            ["source_batch_id"],
            ["raw_batches.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("feature_id"),
    )
    op.create_table(
        "production_schedule_dispatches",
        sa.Column("schedule_id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("automatic", sa.Boolean(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "state",
            sa.Enum(
                "QUEUED",
                "DISPATCHED",
                "CANCELLED",
                "REJECTED",
                name="dispatchstate",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("detail", sa.String(length=200), nullable=False),
        sa.Column("pipeline_run_id", sa.Integer(), nullable=True),
        sa.Column("upstream_runs", sa.JSON(), nullable=False),
        sa.Column("source_batch_id", sa.Uuid(), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("upstream_feature_ids", sa.JSON(), nullable=False),
        sa.Column("freshness_minutes", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["deployment_id"],
            ["production_deployments.id"],
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["pipeline_runs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["schedule_id"],
            ["production_schedules.id"],
        ),
        sa.ForeignKeyConstraint(
            ["source_batch_id"],
            ["raw_batches.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("pipeline_run_id"),
    )
    op.create_index(
        op.f("ix_production_schedule_dispatches_deployment_id"),
        "production_schedule_dispatches",
        ["deployment_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_production_schedule_dispatches_schedule_id"),
        "production_schedule_dispatches",
        ["schedule_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_production_schedule_dispatches_schedule_id"),
        table_name="production_schedule_dispatches",
    )
    op.drop_index(
        op.f("ix_production_schedule_dispatches_deployment_id"),
        table_name="production_schedule_dispatches",
    )
    op.drop_table("production_schedule_dispatches")
    op.drop_table("production_schedules")
