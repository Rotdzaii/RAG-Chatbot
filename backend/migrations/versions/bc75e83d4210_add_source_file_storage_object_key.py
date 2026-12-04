"""Source-filename release based directly on the statistics schema."""

from migrations.storage_object_key import add_key, drop_key_unless_other_branch_owns_it

revision = "bc75e83d4210"
down_revision = "8d9636d1c45e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    add_key()


def downgrade() -> None:
    drop_key_unless_other_branch_owns_it(("4e1c2a9f71d0", "71cb85df093e"))
