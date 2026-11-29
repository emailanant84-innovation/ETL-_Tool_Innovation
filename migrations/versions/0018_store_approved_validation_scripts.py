"""store approved validation scripts and executions

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "script_programs",
        sa.Column("script_id", sa.Uuid(), nullable=False),
        sa.Column(
            "runtime",
            sa.Enum(
                "PYTHON", "PYSPARK", name="scriptruntime", native_enum=False, create_constraint=True
            ),
            nullable=False,
        ),
        sa.Column("commit_sha", sa.String(length=64), nullable=False),
        sa.Column("path", sa.String(length=512), nullable=False),
        sa.Column("source_sha256", sa.String(length=64), nullable=False),
        sa.Column("harness_sha256", sa.String(length=64), nullable=False),
        sa.Column("image_id", sa.String(length=71), nullable=False),
        sa.Column("submitted_by", sa.Uuid(), nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(approved_by IS NULL) = (approved_at IS NULL)", name="ck_script_approval_completion"
        ),
        sa.CheckConstraint("approved_by <> submitted_by", name="ck_script_independent_approval"),
        sa.ForeignKeyConstraint(
            ["approved_by"],
            ["operator_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["script_id"],
            ["test_scripts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["submitted_by"],
            ["operator_accounts.id"],
        ),
        sa.PrimaryKeyConstraint("script_id"),
    )
    op.create_table(
        "script_executions",
        sa.Column("script_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("pipeline_run_id", sa.Integer(), nullable=True),
        sa.Column("snapshot_sha256", sa.String(length=64), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column(
            "state",
            sa.Enum(
                "QUEUED",
                "RUNNING",
                "SUCCEEDED",
                "FAILED",
                "CANCELLED",
                "INTERRUPTED",
                name="executionstate",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column(
            "outcome",
            sa.Enum(
                "PASSED",
                "FAILED",
                "BLOCKED",
                name="runoutcome",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=True,
        ),
        sa.Column("detail", sa.String(length=240), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(batch_id IS NULL) <> (pipeline_run_id IS NULL)", name="ck_script_execution_snapshot"
        ),
        sa.ForeignKeyConstraint(
            ["batch_id"],
            ["raw_batches.id"],
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["pipeline_runs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["operator_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["script_id"],
            ["script_programs.script_id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_script_executions_queue",
        "script_executions",
        ["state", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_script_executions_script_id"), "script_executions", ["script_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_script_executions_script_id"), table_name="script_executions")
    op.drop_index("ix_script_executions_queue", table_name="script_executions")
    op.drop_table("script_executions")
    op.drop_table("script_programs")
