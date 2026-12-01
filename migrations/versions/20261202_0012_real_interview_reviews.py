"""Add real interview reviews."""
from alembic import op
import sqlalchemy as sa

revision = "20261202_0012"
down_revision = "20261202_0011"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "real_interview_reviews",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=True),
        sa.Column("company", sa.String(120), nullable=False),
        sa.Column("position", sa.String(120), nullable=False),
        sa.Column("role", sa.String(64), nullable=False),
        sa.Column("interview_round", sa.String(64), nullable=False),
        sa.Column("interview_date", sa.String(32), nullable=False),
        sa.Column("result", sa.String(32), nullable=False),
        sa.Column("raw_notes", sa.Text(), nullable=False),
        sa.Column("summary_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["job_posts.id"], name="fk_real_interview_reviews_job_id", ondelete="SET NULL"),
    )
    for column in ("user_id", "job_id", "created_at"):
        op.create_index(f"ix_real_interview_reviews_{column}", "real_interview_reviews", [column])


def downgrade():
    for column in ("user_id", "job_id", "created_at"):
        op.drop_index(f"ix_real_interview_reviews_{column}", table_name="real_interview_reviews")
    op.drop_table("real_interview_reviews")
