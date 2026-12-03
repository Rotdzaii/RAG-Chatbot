import { useEffect, useId, useRef, useState } from 'react'
import { useAuth } from './useAuth'
import { Link, useLocation } from 'react-router'
import { useAdminAccess } from './useAdminAccess'
import { clearPendingQuestion } from '../chat/pendingQuestion'
import { ChatSettings } from './ChatSettings'
import type { ChatSettingsProps } from './ChatSettings'

export function AccountControl({ chatSettings }: { chatSettings?: ChatSettingsProps }) {
  const { user, signOut } = useAuth()
  const { status, retry } = useAdminAccess()
  const location = useLocation()
  const [isPending, setIsPending] = useState(false)
  const [errorMessage, setErrorMessage] = useState('')
  const [view, setView] = useState<'menu' | 'settings' | null>(null)
  const account = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const panelId = useId()
  const email = user?.email ?? ''
  const accountInitial = email.trim().charAt(0).toLocaleUpperCase('vi') || 'V'
  const avatar = <span className="account-avatar" aria-hidden="true">{accountInitial}</span>
  const emailLabel = email && <span className="account-email" title={email}>{email}</span>

  useEffect(() => {
    if (!view) return
    function closeOutside(event: PointerEvent) {
      if (event.target instanceof Node && !account.current?.contains(event.target)) setView(null)
    }
    document.addEventListener('pointerdown', closeOutside)
    return () => document.removeEventListener('pointerdown', closeOutside)
  }, [view])

  async function handleSignOut() {
    if (isPending) return

    setIsPending(true)
    setErrorMessage('')

    try {
      const { error } = await signOut()

      if (error) {
        setErrorMessage('Không thể đăng xuất. Vui lòng thử lại.')
      } else {
        clearPendingQuestion()
        // Supabase may already have unmounted this control via the auth gate.
        // A fresh guest page also releases every in-memory conversation draft.
        window.location.replace('/')
      }
    } catch {
      setErrorMessage('Không thể đăng xuất. Vui lòng thử lại.')
    } finally {
      setIsPending(false)
    }
  }

  return (
    <div className="account-control" ref={account} onKeyDown={event => {
      if (event.key !== 'Escape' || !view) return
      event.stopPropagation()
      setView(null)
      trigger.current?.focus({ preventScroll: true })
    }}>
      {status === 'admin' && !location.pathname.startsWith('/admin') && <Link className="account-admin-link" to="/admin">Mở trang quản trị</Link>}
      {status === 'checking' && !location.pathname.startsWith('/admin') && <span className="account-access-status" role="status">Đang xác nhận quyền…</span>}
      {status === 'error' && !location.pathname.startsWith('/admin') && <div className="account-access-status"><span>Chưa xác nhận được quyền.</span> <button type="button" onClick={retry}>Thử lại</button></div>}
      {status === 'expired' && !location.pathname.startsWith('/admin') && <Link className="account-admin-link" to="/login">Xác thực lại phiên đăng nhập</Link>}
      <div className="account-control__row">
        {chatSettings ? (
          <>
            <button
              ref={trigger}
              className="account-trigger"
              type="button"
              aria-label="Tài khoản"
              aria-expanded={view !== null}
              aria-controls={view ? panelId : undefined}
              title="Tài khoản"
              onClick={() => setView(current => current ? null : 'menu')}
            >
              {avatar}
              <span className="account-trigger__identity">
                <span>Tài khoản</span>
                {emailLabel}
              </span>
              <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
                <path d="m4 10 4-4 4 4" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
            {view === 'menu' && (
              <div className="account-panel" id={panelId}>
                <button className="account-panel__action" type="button" onClick={() => setView('settings')}>
                  Cài đặt
                </button>
              </div>
            )}
            {view === 'settings' && (
              <section className="account-panel" id={panelId} aria-label="Cài đặt">
                <ChatSettings {...chatSettings} />
              </section>
            )}
          </>
        ) : <>{avatar}{emailLabel}</>}
        <button
          className="logout-button"
          type="button"
          disabled={isPending}
          aria-label={isPending ? 'Đang đăng xuất' : 'Đăng xuất'}
          title={isPending ? 'Đang đăng xuất' : 'Đăng xuất'}
          aria-describedby={errorMessage ? 'logout-error' : undefined}
          onClick={() => void handleSignOut()}
        >
          <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
            <path d="M8 4H4.75A1.75 1.75 0 0 0 3 5.75v8.5C3 15.22 3.78 16 4.75 16H8M12.5 6.5 16 10l-3.5 3.5M7 10h9" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className="logout-button__label">{isPending ? 'Đang đăng xuất…' : 'Đăng xuất'}</span>
        </button>
      </div>
      {errorMessage && <p className="logout-error" id="logout-error" role="alert">{errorMessage}</p>}
    </div>
  )
}
