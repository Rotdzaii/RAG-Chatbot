import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { isAuthSessionMissingError } from '@supabase/supabase-js'
import { Link } from 'react-router'
import { PasswordField } from './PasswordField'
import { PasswordRecoveryLayout } from './PasswordRecoveryLayout'
import { finishPasswordRecovery, loadPasswordRecovery } from './supabase'
import type { PasswordRecoveryResult } from './supabase'

const MIN_PASSWORD_LENGTH = 8
type ResetError = { field?: 'password' | 'confirmation'; message: string }

export function ResetPasswordPage() {
  const [recovery, setRecovery] = useState<PasswordRecoveryResult | { status: 'checking' | 'complete' }>({ status: 'checking' })
  const [error, setError] = useState<ResetError>()
  const [busy, setBusy] = useState(false)
  const inFlight = useRef(false)

  useEffect(() => {
    let active = true
    void loadPasswordRecovery().then(result => {
      if (active) setRecovery(result)
    }).catch(() => {
      if (active) setRecovery({ status: 'unavailable' })
    })
    return () => { active = false }
  }, [])

  async function resetPassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (recovery.status !== 'ready' || inFlight.current) return
    const { auth, expiresAt } = recovery
    if (expiresAt <= Date.now()) {
      finishPasswordRecovery(auth)
      setRecovery({ status: 'invalid' })
      return
    }

    const fields = new FormData(event.currentTarget)
    const password = String(fields.get('password') ?? '')
    if (password.length < MIN_PASSWORD_LENGTH) {
      setError({ field: 'password', message: 'Nhập mật khẩu có ít nhất 8 ký tự.' })
      return
    }
    if (password !== fields.get('confirmation')) {
      setError({ field: 'confirmation', message: 'Mật khẩu xác nhận chưa khớp.' })
      return
    }

    inFlight.current = true
    setBusy(true)
    setError(undefined)
    try {
      const { error: failure } = await auth.updateUser({ password })
      if (!failure) {
        finishPasswordRecovery(auth)
        setRecovery({ status: 'complete' })
      } else if (isAuthSessionMissingError(failure) || failure.status === 401 || failure.code === 'session_not_found') {
        finishPasswordRecovery(auth)
        setRecovery({ status: 'invalid' })
      } else if (failure.code === 'weak_password' || failure.code === 'same_password') {
        setError({ field: 'password', message: 'Hãy chọn mật khẩu mạnh hơn và khác mật khẩu hiện tại.' })
      } else {
        setError({ message: 'Chưa thể cập nhật mật khẩu. Vui lòng thử lại.' })
      }
    } catch {
      setError({ message: 'Chưa thể cập nhật mật khẩu. Vui lòng kiểm tra kết nối rồi thử lại.' })
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  if (recovery.status === 'checking') {
    return (
      <PasswordRecoveryLayout title="Đặt lại mật khẩu" intro="Vui lòng chờ trong khi liên kết được xác thực.">
        <p className="recovery-status" role="status">Đang xác thực liên kết…</p>
      </PasswordRecoveryLayout>
    )
  }

  if (recovery.status === 'complete') {
    return (
      <PasswordRecoveryLayout title="Đã cập nhật mật khẩu" intro="Bạn có thể đăng nhập bằng mật khẩu mới.">
        <Link className="login-submit recovery-action" to="/login" replace>Về đăng nhập</Link>
      </PasswordRecoveryLayout>
    )
  }

  if (recovery.status !== 'ready') {
    const unavailable = recovery.status === 'unavailable'
    return (
      <PasswordRecoveryLayout
        title={unavailable ? 'Chưa thể xác thực liên kết' : 'Liên kết không còn hiệu lực'}
        intro={unavailable
          ? 'Kiểm tra kết nối rồi yêu cầu một liên kết đặt lại mới.'
          : 'Liên kết có thể đã hết hạn hoặc đã được sử dụng. Hãy yêu cầu một liên kết mới.'}
      >
        <Link className="login-submit recovery-action" to="/forgot-password" replace>Yêu cầu liên kết mới</Link>
        <p className="auth-mode-switch"><Link to="/login">Về đăng nhập</Link></p>
      </PasswordRecoveryLayout>
    )
  }

  return (
    <PasswordRecoveryLayout title="Đặt mật khẩu mới" intro="Chọn mật khẩu có ít nhất 8 ký tự cho tài khoản của bạn.">
      <form className="login-form" onSubmit={resetPassword}>
        <div className="login-field">
          <PasswordField
            id="reset-password" name="password" label="Mật khẩu mới" autoComplete="new-password" disabled={busy}
            invalid={error?.field === 'password'} describedBy={error?.field === 'password' ? 'recovery-password-error' : undefined}
          />
          {error?.field === 'password' && (
            <p className="login-message login-message--error" id="recovery-password-error" role="alert">{error.message}</p>
          )}
        </div>
        <div className="login-field">
          <PasswordField
            id="reset-confirmation" name="confirmation" label="Xác nhận mật khẩu mới" autoComplete="new-password" disabled={busy}
            invalid={error?.field === 'confirmation'} describedBy={error?.field === 'confirmation' ? 'recovery-confirmation-error' : undefined}
          />
          {error?.field === 'confirmation' && (
            <p className="login-message login-message--error" id="recovery-confirmation-error" role="alert">{error.message}</p>
          )}
        </div>
        {error && !error.field && <p className="login-message login-message--error" role="alert">{error.message}</p>}
        <button className="login-submit" type="submit" disabled={busy}>
          {busy && <span className="button-spinner" aria-hidden="true" />}
          {busy ? 'Đang lưu…' : 'Lưu mật khẩu mới'}
        </button>
      </form>
      <p className="auth-mode-switch"><Link to="/login">Về đăng nhập</Link></p>
    </PasswordRecoveryLayout>
  )
}
