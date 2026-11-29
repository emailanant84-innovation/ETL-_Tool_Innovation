"""Store production deployments and scope their execution records.

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

EXECUTION_TABLES = ("execution_requests", "pipeline_runs")


def upgrade() -> None:
    op.create_table(
        "production_deployments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("feature_id", sa.Uuid(), sa.ForeignKey("features.id"), nullable=False),
        sa.Column(
            "release_id", sa.Uuid(), sa.ForeignKey("release_promotions.release_id"), nullable=False
        ),
        sa.Column("verification_id", sa.Uuid(), sa.ForeignKey("release_checks.id"), nullable=False),
        sa.Column("tag_sha", sa.String(64), nullable=False),
        sa.Column("commit_sha", sa.String(64), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("deployed_by", sa.Uuid(), sa.ForeignKey("operator_accounts.id"), nullable=False),
        sa.Column("deployed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_production_deployments_feature_id", "production_deployments", ["feature_id"]
    )
    for table in EXECUTION_TABLES:
        constraint = f"fk_{table}_deployment"
        if op.get_context().dialect.name == "sqlite":
            # SQLite can add a nullable reference inline without rebuilding populated tables.
            op.execute(
                f"ALTER TABLE {table} ADD COLUMN deployment_id INTEGER "
                f"CONSTRAINT {constraint} REFERENCES production_deployments (id)"
            )
        else:
            op.add_column(
                table,
                sa.Column(
                    "deployment_id",
                    sa.Integer(),
                    sa.ForeignKey("production_deployments.id", name=constraint),
                    nullable=True,
                ),
            )
        op.create_index(f"ix_{table}_deployment_id", table, ["deployment_id"])


def downgrade() -> None:
    for table in EXECUTION_TABLES:
        op.drop_index(f"ix_{table}_deployment_id", table_name=table)
        op.drop_column(table, "deployment_id")
    op.drop_index("ix_production_deployments_feature_id", table_name="production_deployments")
    op.drop_table("production_deployments")
