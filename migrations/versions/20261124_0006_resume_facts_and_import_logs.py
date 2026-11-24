"""add resume facts_json and resume_import_logs table

Revision ID: 20261124_0006
Revises: 20261123_0005
Create Date: 2026-11-24 14:30:00
"""

from alembic import op
import sqlalchemy as sa


revision = "20261124_0006"
down_revision = "20261123_0005"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("resume_profiles") as batch_op:
        batch_op.add_column(sa.Column("facts_json", sa.Text(), nullable=True))

    op.create_table(
        "resume_import_logs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("file_type", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("extraction_method", sa.String(length=50), nullable=True),
        sa.Column("failure_category", sa.String(length=50), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("warning_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_resume_import_logs_user_id",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_resume_import_logs_user_id", "resume_import_logs", ["user_id"])


def downgrade():
    op.drop_index("ix_resume_import_logs_user_id", table_name="resume_import_logs")
    op.drop_table("resume_import_logs")
    with op.batch_alter_table("resume_profiles") as batch_op:
        batch_op.drop_column("facts_json")
