"""Add persistent asynchronous jobs."""
from alembic import op
import sqlalchemy as sa

revision = "20261202_0011"
down_revision = "20261202_0010"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "async_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("job_type", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("stage_label", sa.String(128), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
    )
    for column in ("user_id", "job_type", "status", "created_at"):
        op.create_index(f"ix_async_jobs_{column}", "async_jobs", [column])


def downgrade():
    for column in ("user_id", "job_type", "status", "created_at"):
        op.drop_index(f"ix_async_jobs_{column}", table_name="async_jobs")
    op.drop_table("async_jobs")
