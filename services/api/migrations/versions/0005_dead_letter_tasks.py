"""Create persistent records for exhausted Celery tasks."""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0005_dead_letter_tasks"
down_revision: str | None = "0004_job_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dead_letter_tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("task_name", sa.String(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=False),
        sa.Column("payload", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dead_letter_tasks_task_id",
        "dead_letter_tasks",
        ["task_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_dead_letter_tasks_task_id", table_name="dead_letter_tasks")
    op.drop_table("dead_letter_tasks")
