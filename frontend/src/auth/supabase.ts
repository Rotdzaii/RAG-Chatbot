import { createClient, isAuthRetryableFetchError } from '@supabase/supabase-js'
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

export const PASSWORD_RESET_PATH = '/reset-password'
const resetPage = window.location.pathname.replace(/\/+$/, '').toLowerCase() === PASSWORD_RESET_PATH
const recoveryRedirect = new URLSearchParams(window.location.hash.slice(1)).get('type') === 'recovery'

// An Auth recovery redirect can land on the configured Site URL.
if (recoveryRedirect && !resetPage) {
  window.history.replaceState(window.history.state, '', PASSWORD_RESET_PATH + window.location.search + window.location.hash)
}

export const supabase: SupabaseClient = createClient(
  supabaseUrl,
  supabasePublishableKey,
  {
    auth: {
      persistSession: true,
      autoRefreshToken: true,
      detectSessionInUrl: !resetPage && !recoveryRedirect,
    },
  },
)

type RecoveryAuth = SupabaseClient['auth']

export type PasswordRecoveryResult =
  | { status: 'ready'; auth: RecoveryAuth; expiresAt: number }
  | { status: 'invalid' | 'unavailable' }

let recoveryAttempt: Promise<PasswordRecoveryResult> | undefined

function clearRecoveryUrl(url: URL) {
  const current = window.location
  // The SDK can remove the hash itself after accepting the callback.
  if (current.pathname === url.pathname && current.search === url.search &&
      (!current.hash || current.hash === url.hash) && current.href !== url.origin + PASSWORD_RESET_PATH) {
    window.history.replaceState(window.history.state, '', PASSWORD_RESET_PATH)
  }
}

export async function loadPasswordRecovery(): Promise<PasswordRecoveryResult> {
  if (recoveryAttempt) return recoveryAttempt

  const url = new URL(window.location.href)
  const fragment = new URLSearchParams(url.hash.slice(1))
  if (url.search || fragment.getAll('type').length !== 1 || fragment.get('type') !== 'recovery' ||
      !fragment.get('access_token')) {
    clearRecoveryUrl(url)
    return { status: 'invalid' }
  }

  // Let Supabase verify the callback in a session isolated from the app login.
  const { auth } = createClient(supabaseUrl, supabasePublishableKey, {
    auth: {
      storageKey: 'vlu-password-recovery',
      persistSession: false,
      autoRefreshToken: false,
      detectSessionInUrl: true,
    },
  })

  recoveryAttempt = auth.initialize().then(async ({ error }): Promise<PasswordRecoveryResult> => {
    if (error) return { status: isAuthRetryableFetchError(error) ? 'unavailable' : 'invalid' }

    const { data: { session }, error: sessionError } = await auth.getSession()
    if (isAuthRetryableFetchError(sessionError)) return { status: 'unavailable' }
    if (!session?.expires_at || session.expires_at * 1000 <= Date.now()) return { status: 'invalid' }
    return { status: 'ready', auth, expiresAt: session.expires_at * 1000 }
  }).catch((): PasswordRecoveryResult => ({ status: 'unavailable' }))
    .finally(() => clearRecoveryUrl(url))
  return recoveryAttempt
}

export function finishPasswordRecovery(auth: RecoveryAuth) {
  recoveryAttempt = undefined
  void auth.signOut({ scope: 'local' }).catch(() => undefined)
}
