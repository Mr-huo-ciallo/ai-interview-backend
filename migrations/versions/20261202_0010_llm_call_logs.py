"""Add LLM call telemetry."""
from alembic import op
import sqlalchemy as sa

revision = "20261202_0010"
down_revision = "20261201_0009"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "llm_call_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("feature", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error_category", sa.String(64), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("total_tokens", sa.Integer(), nullable=False),
        sa.Column("token_estimated", sa.Boolean(), nullable=False),
        sa.Column("estimated_cost_cny", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    for column in ("user_id", "feature", "status", "created_at"):
        op.create_index(f"ix_llm_call_logs_{column}", "llm_call_logs", [column])


def downgrade():
    for column in ("user_id", "feature", "status", "created_at"):
        op.drop_index(f"ix_llm_call_logs_{column}", table_name="llm_call_logs")
    op.drop_table("llm_call_logs")
