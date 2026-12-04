"""Join both released histories and validate their shared object-key column."""

from alembic import op

revision = "a7216c09ef35"
down_revision = ("71cb85df093e", "bc75e83d4210")
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'source_file_versions'
                    AND column_name = 'storage_object_key' AND data_type = 'character varying'
                    AND character_maximum_length = 138 AND is_nullable = 'YES' AND column_default IS NULL
            ) THEN
                RAISE EXCEPTION 'Unexpected schema for source_file_versions.storage_object_key';
            END IF;
        END $$;
    """)


def downgrade() -> None:
    pass
