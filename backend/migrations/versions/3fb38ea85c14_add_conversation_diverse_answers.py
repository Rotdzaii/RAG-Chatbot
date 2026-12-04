"""Store answer diversity per conversation."""

import sqlalchemy as sa
from alembic import op


revision = "3fb38ea85c14"
down_revision = "8d9636d1c45e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("diverse_answers", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("conversations", "diverse_answers")
