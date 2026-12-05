"""Check current Auth access in the Supabase Data API's chat policies."""

from alembic import op

revision = "c92e5b614f38"
down_revision = "872af61ce104"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            -- A standalone RAG database has auth.uid() for migration compatibility,
            -- but serves chat only via the backend, which checks Supabase Auth.
            IF to_regclass('auth.users') IS NULL THEN
                RETURN;
            END IF;
            CREATE SCHEMA rag_account_security;
            CREATE FUNCTION rag_account_security.can_access_chat() RETURNS boolean
            LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
            AS $fn$
                SELECT EXISTS (
                    SELECT 1 FROM auth.users
                    WHERE id = (SELECT auth.uid())
                        AND deleted_at IS NULL
                        AND (banned_until IS NULL OR banned_until <= now())
                )
            $fn$;
            REVOKE ALL ON FUNCTION rag_account_security.can_access_chat() FROM PUBLIC;
            GRANT USAGE ON SCHEMA rag_account_security TO authenticated;
            GRANT EXECUTE ON FUNCTION rag_account_security.can_access_chat() TO authenticated;
            CREATE POLICY conversations_current_account_access ON public.conversations
                AS RESTRICTIVE FOR ALL TO authenticated
                USING ((SELECT rag_account_security.can_access_chat()))
                WITH CHECK ((SELECT rag_account_security.can_access_chat()));
            CREATE POLICY messages_current_account_access ON public.messages
                AS RESTRICTIVE FOR ALL TO authenticated
                USING ((SELECT rag_account_security.can_access_chat()))
                WITH CHECK ((SELECT rag_account_security.can_access_chat()));
        END $$;
    """)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS messages_current_account_access ON public.messages")
    op.execute("DROP POLICY IF EXISTS conversations_current_account_access ON public.conversations")
    op.execute("DROP FUNCTION IF EXISTS rag_account_security.can_access_chat()")
    op.execute("DROP SCHEMA IF EXISTS rag_account_security")
