"""record stop requests for pipeline runs

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pipeline_run_controls",
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(requested_by IS NULL) = (requested_at IS NULL)", name="ck_pipeline_stop_request"
        ),
        sa.CheckConstraint(
            "stopped_at IS NULL OR requested_at IS NOT NULL", name="ck_pipeline_stop_acknowledged"
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["operator_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["pipeline_runs.id"],
        ),
        sa.PrimaryKeyConstraint("run_id"),
    )


def downgrade() -> None:
    op.drop_table("pipeline_run_controls")
