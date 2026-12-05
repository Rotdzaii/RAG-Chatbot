import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Link, useNavigate } from 'react-router'
import vluLogo from '../assets/vlu-logo.svg'
import { AuthLoadingScreen } from './AuthLoadingScreen'
import { PasswordField } from './PasswordField'
import { finishInvitationCallback, invitationAccessToken, invitationCallbackFailed, supabase } from './supabase'
import { useAuth } from './useAuth'

const invitationKey = 'vlu.pending-invitation-user'

export function AcceptInvitePage() {
  const { session, isLoading } = useAuth()
  const navigate = useNavigate()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const sessionUserId = session?.user.id
  const fromInvitation = !!session && session.access_token === invitationAccessToken
  const mayAccept = !invitationCallbackFailed && !!session && (
    fromInvitation || (!invitationAccessToken && sessionStorage.getItem(invitationKey) === session.user.id)
  )

  useEffect(() => {
    if (fromInvitation && sessionUserId) sessionStorage.setItem(invitationKey, sessionUserId)
  }, [fromInvitation, sessionUserId])

  async function accept(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!mayAccept || busy) return
    const fields = new FormData(event.currentTarget)
    const password = String(fields.get('password') ?? '')
    if (password.length < 8 || password !== fields.get('confirmation')) {
      setError('Nhập mật khẩu ít nhất 8 ký tự và xác nhận trùng khớp.')
      return
    }
    setBusy(true)
    setError('')
    try {
      const { error: failure } = await supabase.auth.updateUser({ password })
      if (failure) {
        setError('Chưa đặt được mật khẩu. Kiểm tra yêu cầu mật khẩu hoặc liên hệ quản trị viên.')
        return
      }
      finishInvitationCallback()
      sessionStorage.removeItem(invitationKey)
      navigate('/chat', { replace: true })
    } catch {
      setError('Không kết nối được dịch vụ xác thực. Vui lòng thử lại.')
    } finally {
      setBusy(false)
    }
  }

  if (isLoading) return <AuthLoadingScreen />
  return <div className="access-feedback">
    <Link to="/"><img src={vluLogo} width="148" alt="Đại học Văn Lang" /></Link>
    <main>
      <h1>Chấp nhận lời mời</h1>
      {mayAccept ? <form onSubmit={accept}>
        <p>Đặt mật khẩu cho {session.user.email} để sử dụng tài khoản.</p>
        <PasswordField id="invite-password" name="password" label="Mật khẩu mới" autoComplete="new-password" disabled={busy} />
        <PasswordField id="invite-confirmation" name="confirmation" label="Xác nhận mật khẩu" autoComplete="new-password" disabled={busy} />
        {error && <p role="alert">{error}</p>}
        <button type="submit" className="access-feedback__button" disabled={busy}>
          {busy ? 'Đang lưu…' : 'Lưu mật khẩu'}
        </button>
      </form> : <>
        <p role="alert">Liên kết mời không hợp lệ hoặc đã hết hạn. Hãy liên hệ quản trị viên nếu cần lời mời mới.</p>
        <Link className="access-feedback__chat" to="/login">Về đăng nhập</Link>
      </>}
    </main>
  </div>
}
