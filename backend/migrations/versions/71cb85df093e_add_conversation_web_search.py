"""Store web search preferences and grounded web replies."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision = "71cb85df093e"
down_revision = "4e1c2a9f71d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column(
        "web_search_enabled", sa.Boolean(), server_default=sa.false(), nullable=False,
    ))
    op.add_column("messages", sa.Column("web_answer", JSONB(), nullable=True))
    op.add_column("messages", sa.Column("pending_web_question", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "pending_web_question")
    op.drop_column("messages", "web_answer")
    op.drop_column("conversations", "web_search_enabled")
