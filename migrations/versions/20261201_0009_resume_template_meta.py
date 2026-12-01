"""Store source template metadata and optional DOCX master."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "20261201_0009"
down_revision = "20261201_0008"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("resume_profiles", sa.Column("source_template_meta_json", sa.Text(), nullable=True))
    op.add_column("resume_profiles", sa.Column("source_docx_blob", sa.LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=True))

def downgrade():
    op.drop_column("resume_profiles", "source_docx_blob")
    op.drop_column("resume_profiles", "source_template_meta_json")
