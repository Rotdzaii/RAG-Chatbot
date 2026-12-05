import { createClient } from '@supabase/supabase-js'
import type { SupabaseClient } from '@supabase/supabase-js'

function requireEnvironmentVariable(name: string, value: string | undefined) {
  if (!value) {
    throw new Error(`Missing required environment variable: ${name}`)
  }

  return value
}

const supabaseUrl = requireEnvironmentVariable(
  'VITE_SUPABASE_URL',
  import.meta.env.VITE_SUPABASE_URL,
)
const supabasePublishableKey = requireEnvironmentVariable(
  'VITE_SUPABASE_PUBLISHABLE_KEY',
  import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY,
)

// Capture the invitation before the Auth client removes the callback fragment.
const inviteFragment = window.location.pathname === '/accept-invite'
  ? new URLSearchParams(window.location.hash.slice(1)) : null
export let invitationAccessToken = inviteFragment?.get('type') === 'invite'
  ? inviteFragment.get('access_token') : null
export const invitationCallbackFailed = !!inviteFragment && (
  inviteFragment.has('error') || new URLSearchParams(window.location.search).has('error')
)

export function finishInvitationCallback() {
  invitationAccessToken = null
}

export const supabase: SupabaseClient = createClient(
  supabaseUrl,
  supabasePublishableKey,
  {
    auth: {
      persistSession: true,
      autoRefreshToken: true,
      detectSessionInUrl: true,
    },
  },
)
