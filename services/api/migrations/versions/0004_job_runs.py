"""Create durable state for scheduled jobs."""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0004_job_runs"
down_revision: str | None = "0003_telemetry_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "job_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job_name", sa.String(), nullable=False),
        sa.Column("target_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_job_runs_status",
        ),
    )
    op.create_index(
        "ix_job_runs_job_name_target_date",
        "job_runs",
        ["job_name", "target_date"],
    )


def downgrade() -> None:
    op.drop_index("ix_job_runs_job_name_target_date", table_name="job_runs")
    op.drop_table("job_runs")
