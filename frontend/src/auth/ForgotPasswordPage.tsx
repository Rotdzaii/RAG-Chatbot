import { useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Link, useLocation } from 'react-router'
import { PasswordRecoveryLayout } from './PasswordRecoveryLayout'
import { PASSWORD_RESET_PATH, supabase } from './supabase'

export function ForgotPasswordPage() {
  const { state } = useLocation()
  const [email, setEmail] = useState(typeof state?.email === 'string' ? state.email : '')
  const [status, setStatus] = useState<'idle' | 'sending' | 'sent' | 'error'>('idle')
  const inFlight = useRef(false)
  const busy = status === 'sending'

  async function requestReset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (inFlight.current) return
    inFlight.current = true
    setStatus('sending')
    try {
      const { error } = await supabase.auth.resetPasswordForEmail(email.trim(), {
        redirectTo: new URL(PASSWORD_RESET_PATH, window.location.origin).href,
      })
      // Use the same confirmation for existing and unknown addresses.
      const privateOutcome = error?.status === 404 || error?.status === 429 ||
        error?.code === 'user_not_found' || error?.code === 'email_not_confirmed'
      setStatus(!error || privateOutcome ? 'sent' : 'error')
    } catch {
      setStatus('error')
    } finally {
      inFlight.current = false
    }
  }

  return (
    <PasswordRecoveryLayout title="Quên mật khẩu" intro="Nhập email đăng ký để nhận liên kết đặt lại mật khẩu.">
      <form className="login-form" onSubmit={requestReset}>
        <div className="login-field">
          <label htmlFor="recovery-email">Email</label>
          <input
            id="recovery-email" name="email" type="email" autoComplete="email" inputMode="email"
            required value={email} disabled={busy}
            onChange={event => { setEmail(event.target.value); setStatus('idle') }}
          />
        </div>
        {status === 'sent' && (
          <p className="login-message login-message--success" role="status">
            Nếu email đã được đăng ký, bạn sẽ nhận được liên kết đặt lại mật khẩu. Hãy kiểm tra hộp thư đến và thư rác.
          </p>
        )}
        {status === 'error' && (
          <p className="login-message login-message--error" role="alert">
            Chưa thể xử lý yêu cầu. Vui lòng kiểm tra kết nối rồi thử lại.
          </p>
        )}
        <button className="login-submit" type="submit" disabled={busy}>
          {busy && <span className="button-spinner" aria-hidden="true" />}
          {busy ? 'Đang gửi…' : status === 'sent' ? 'Gửi lại liên kết' : 'Gửi liên kết đặt lại'}
        </button>
      </form>
      <p className="auth-mode-switch"><Link to="/login">Về đăng nhập</Link></p>
    </PasswordRecoveryLayout>
  )
}
