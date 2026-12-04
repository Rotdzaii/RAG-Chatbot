"""DDL shared by the two released source-filename branches."""

from alembic import op


def add_key():
    op.execute("ALTER TABLE source_file_versions ADD COLUMN IF NOT EXISTS storage_object_key VARCHAR(138)")


def drop_key_unless_other_branch_owns_it(other_revisions):
    # Alembic keeps a version row for each active branch until their merge point.
    revisions = ", ".join(f"'{revision}'" for revision in other_revisions)
    op.execute(f"""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM alembic_version WHERE version_num IN ({revisions})) THEN
                ALTER TABLE source_file_versions DROP COLUMN storage_object_key;
            END IF;
        END $$;
    """)
