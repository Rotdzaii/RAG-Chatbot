"""Record the immutable Supabase object key for each source file version."""

import sqlalchemy as sa
from alembic import op


revision = "4e1c2a9f71d0"
down_revision = "3fb38ea85c14"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "source_file_versions",
        sa.Column("storage_object_key", sa.String(length=138), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("source_file_versions", "storage_object_key")
