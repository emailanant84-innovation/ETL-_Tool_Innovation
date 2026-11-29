"""Store requirement linked SQL validation checks and evidence

Revision ID: 0017
Revises: 0016
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sql_validation_checks",
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("query_id", sa.Uuid(), nullable=False),
        sa.Column("query_revision", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("sql", sa.Text(), nullable=False),
        sa.Column("expected_count", sa.BigInteger(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["operator_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["query_id"],
            ["saved_snapshot_queries.id"],
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["validation_tasks.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_sql_validation_checks_task_id"), "sql_validation_checks", ["task_id"], unique=False
    )
    op.create_table(
        "sql_validation_requirements",
        sa.Column("check_id", sa.Uuid(), nullable=False),
        sa.Column("requirement_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["check_id"],
            ["sql_validation_checks.id"],
        ),
        sa.ForeignKeyConstraint(
            ["requirement_id"],
            ["story_subtasks.id"],
        ),
        sa.PrimaryKeyConstraint("check_id", "requirement_id"),
    )
    op.create_table(
        "sql_validation_runs",
        sa.Column("check_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("pipeline_run_id", sa.Integer(), nullable=True),
        sa.Column("snapshot_sha256", sa.String(length=64), nullable=False),
        sa.Column("executed_by", sa.Uuid(), nullable=False),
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
            nullable=False,
        ),
        sa.Column("observed_count", sa.BigInteger(), nullable=True),
        sa.Column("detail", sa.String(length=240), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(batch_id IS NULL) <> (pipeline_run_id IS NULL)", name="ck_sql_validation_snapshot"
        ),
        sa.ForeignKeyConstraint(
            ["batch_id"],
            ["raw_batches.id"],
        ),
        sa.ForeignKeyConstraint(
            ["check_id"],
            ["sql_validation_checks.id"],
        ),
        sa.ForeignKeyConstraint(
            ["executed_by"],
            ["operator_accounts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["pipeline_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_sql_validation_runs_check_id"), "sql_validation_runs", ["check_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_sql_validation_runs_check_id"), table_name="sql_validation_runs")
    op.drop_table("sql_validation_runs")
    op.drop_table("sql_validation_requirements")
    op.drop_index(op.f("ix_sql_validation_checks_task_id"), table_name="sql_validation_checks")
    op.drop_table("sql_validation_checks")
