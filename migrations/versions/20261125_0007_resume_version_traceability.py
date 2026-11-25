"""add tailored_meta_json and updated_at to resume_versions

Revision ID: 20261125_0007
Revises: 20261124_0006
Create Date: 2026-11-25 20:18:00
"""

from alembic import op
import sqlalchemy as sa


revision = "20261125_0007"
down_revision = "20261124_0006"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("resume_versions") as batch_op:
        batch_op.add_column(sa.Column("tailored_meta_json", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("updated_at", sa.DateTime(), nullable=True))


def downgrade():
    with op.batch_alter_table("resume_versions") as batch_op:
        batch_op.drop_column("updated_at")
        batch_op.drop_column("tailored_meta_json")
