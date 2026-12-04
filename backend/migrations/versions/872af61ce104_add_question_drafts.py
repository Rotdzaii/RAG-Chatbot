"""Retain explicitly stopped turns and arbitrate stop versus completion."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "872af61ce104"
down_revision = "a7216c09ef35"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("messages", sa.Column("stop_details", postgresql.JSONB(), nullable=True))
    op.create_table(
        "question_drafts",
        sa.Column("user_id", sa.UUID(), primary_key=True),
        sa.Column("request_id", sa.UUID(), primary_key=True),
        sa.Column("attempt_id", sa.UUID(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
    )
    op.execute("ALTER TABLE question_drafts ENABLE ROW LEVEL SECURITY")


def downgrade():
    op.drop_table("question_drafts")
    op.drop_column("messages", "stop_details")
