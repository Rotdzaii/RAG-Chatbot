"""Record the immutable Supabase object key for each source file version."""

from migrations.storage_object_key import add_key, drop_key_unless_other_branch_owns_it


revision = "4e1c2a9f71d0"
down_revision = "3fb38ea85c14"
branch_labels = None
depends_on = None


def upgrade() -> None:
    add_key()


def downgrade() -> None:
    drop_key_unless_other_branch_owns_it(("bc75e83d4210",))
