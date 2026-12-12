"""Store conversation read state and its version."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "287bf726c1ee"
down_revision = "c92e5b614f38"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("read_status", sa.String(8), server_default="read", nullable=False))
    op.add_column("conversations", sa.Column("read_version", sa.Integer(), server_default="0", nullable=False))
    op.add_column("messages", sa.Column("reply_read_state", sa.JSON().with_variant(JSONB(), "postgresql")))
    op.create_check_constraint(
        "ck_conversations_read_status", "conversations", "read_status IN ('read', 'reply', 'manual')",
    )


def downgrade() -> None:
    op.drop_column("messages", "reply_read_state")
    op.drop_constraint("ck_conversations_read_status", "conversations", type_="check")
    op.drop_column("conversations", "read_version")
    op.drop_column("conversations", "read_status")
