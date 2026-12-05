import { useCallback, useEffect, useId, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { gsap } from 'gsap'
import { ApiNetworkError, ApiRequestError, QuestionAuthenticationError } from '../api'
import { AdminActionMenu } from './AdminActionMenu'
import { AdminDialog } from './AdminDialog'
import { adminError, changeAccountAccess, changeAccountRole, deleteAccount, inviteAccount, listAccounts } from './adminApi'
import type { AccountRole, AdminAccount } from './adminApi'
import { useAdminMutation, useAdminResource } from './adminHooks'

const statusLabels = { active: 'Được truy cập', banned: 'Đã khóa', deleted: 'Đã xóa' }
const roleLabels = { system_admin: 'Quản trị hệ thống', admin: 'Admin', user: 'Người dùng' }
const accountActions = {
  lock: {
    title: 'Khóa tài khoản',
    description: 'Tài khoản sẽ bị chặn từ yêu cầu API tiếp theo, kể cả khi đang đăng nhập.',
    success: 'Đã khóa tài khoản',
  },
  unlock: {
    title: 'Mở khóa tài khoản',
    description: 'Người dùng có thể đăng nhập lại sau khi mở khóa.',
    success: 'Đã mở khóa tài khoản',
  },
  promote: {
    title: 'Cấp quyền admin',
    description: 'Người dùng sẽ có quyền truy cập trang quản trị.',
    success: 'Đã cấp quyền admin cho',
  },
  demote: {
    title: 'Thu hồi quyền admin',
    description: 'Quyền gọi API admin sẽ hết hiệu lực từ yêu cầu kế tiếp.',
    success: 'Đã thu hồi quyền admin của',
  },
  delete: {
    title: 'Xóa tài khoản',
    description: 'Thao tác này xóa quyền đăng nhập và dữ liệu định danh trong Supabase Auth. Lịch sử chat và tệp đã lưu được giữ lại. Không thể khôi phục tài khoản Auth qua ứng dụng.',
    success: 'Đã xóa tài khoản',
  },
}
type AccountAction = keyof typeof accountActions
type AccountDialog = { kind: 'invite' } | { kind: AccountAction; account: AdminAccount }

function availableActions(account: AdminAccount, viewer: AccountRole): AccountAction[] {
  if (account.status === 'deleted') return []
  if (account.role === 'admin') return viewer === 'system_admin' ? ['demote'] : []
  if (account.role !== 'user') return []
  const actions: AccountAction[] = [account.status === 'banned' ? 'unlock' : 'lock']
  if (viewer === 'system_admin') {
    if (account.status === 'active') actions.push('promote')
    if (account.email) actions.push('delete')
  }
  return actions
}

function accountLoadError(error: unknown) {
  return error instanceof ApiNetworkError ? adminError(error) : 'Không tải được danh sách tài khoản. Hãy thử lại.'
}

function accountActionError(error: unknown) {
  if (error instanceof ApiRequestError) {
    if (error.message === 'System admin access required') return 'Thao tác này yêu cầu quyền quản trị hệ thống.'
    return error.message
  }
  return adminError(error)
}

function AccountRow({ account, viewer, onAction }: {
  account: AdminAccount
  viewer: AccountRole
  onAction: (kind: AccountAction) => void
}) {
  const email = account.email || 'Chưa có email'
  const domainStart = email.indexOf('@')
  const initials = account.email?.split('@')[0].match(/[\p{L}\p{N}]/gu)?.slice(0, 2).join('').toUpperCase()
  const actions = availableActions(account, viewer)
  const emailId = useId()
  const statusId = emailId + '-access'
  const warningId = emailId + '-unverified'
  return <tr role="row" data-access={account.status}>
    <th role="rowheader" scope="row" className="admin-account-identity" aria-labelledby={emailId}
      aria-describedby={account.email_verified ? statusId : `${statusId} ${warningId}`}>
      <div className="admin-account-identity__content">
        <span className="admin-account-avatar">
          <span className="admin-account-initials" aria-hidden="true">{initials || '–'}</span>
          {!account.email_verified && <span id={warningId} className="admin-account-unverified" role="img"
            aria-label="Email chưa xác thực" title="Email chưa xác thực">!</span>}
        </span>
        <div className="admin-account-identity__text">
          <span id={emailId}>{domainStart > 0 ? <>{email.slice(0, domainStart)}<wbr />{email.slice(domainStart)}</> : email}</span>
          <span id={statusId} className={`admin-account-status admin-account-status--${account.status}`}>
            {statusLabels[account.status]}
          </span>
        </div>
      </div>
    </th>
    <td role="cell">
      <span className="admin-account-mobile-label" aria-hidden="true">Vai trò</span>
      <span className={`admin-account-tag admin-account-tag--${account.role}`}>{roleLabels[account.role]}</span>
    </td>
    <td role="cell" className="admin-account-actions">
      {actions.length > 0
        ? <AdminActionMenu label={`Thao tác với ${account.email || account.id}`}
          items={actions.map(action => ({ action, label: accountActions[action].title, danger: action === 'delete' }))}
          onAction={onAction} />
        : <span className="admin-account-no-actions" aria-label="Không có thao tác">—</span>}
    </td>
  </tr>
}

export function AdminAccounts({ token, onFailure }: { token: string; onFailure: (error: unknown) => void }) {
  const [filters, setFilters] = useState<Record<string, string>>({})
  const [page, setPage] = useState(1)
  const [attempt, setAttempt] = useState(0)
  const [dialog, setDialog] = useState<AccountDialog>()
  const feedback = useRef<HTMLParagraphElement>(null)
  const load = useCallback((signal: AbortSignal) => listAccounts(token, page, filters, signal), [token, page, filters])
  const { loading, error, data } = useAdminResource(JSON.stringify([page, filters, attempt]), load, onFailure, accountLoadError)
  const mutation = useAdminMutation(failure => {
    if (failure instanceof QuestionAuthenticationError
      || (failure instanceof ApiRequestError && failure.message === 'Admin access required')) onFailure(failure)
  })
  const { message, pending, error: actionError } = mutation
  const filtered = Object.values(filters).some(Boolean)
  const invite = dialog?.kind === 'invite'
  const account = dialog && dialog.kind !== 'invite' ? dialog.account : undefined
  const details = dialog && dialog.kind !== 'invite' ? accountActions[dialog.kind] : undefined
  const deleting = dialog?.kind === 'delete'

  useEffect(() => {
    const notice = feedback.current
    if (!message || !notice) return
    if (document.activeElement === document.body) notice.focus({ preventScroll: true })
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    const context = gsap.context(() => {
      gsap.from(notice, { opacity: 0, y: -4, duration: 0.18, ease: 'power1.out', clearProps: 'opacity,transform' })
    }, notice)
    return () => context.revert()
  }, [message])

  function applyFilters(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    setFilters({
      email: String(fields.get('email') ?? '').trim(),
      role: String(fields.get('role') ?? ''),
    })
    setPage(1)
  }

  function openDialog(value: AccountDialog) {
    mutation.clear()
    setDialog(value)
  }

  function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!dialog || pending) return
    const selection = dialog
    const email = invite ? String(new FormData(event.currentTarget).get('email') ?? '').trim() : ''
    void mutation.run(async () => {
      if (selection.kind === 'invite') {
        await inviteAccount(token, email)
        return `Đã gửi lời mời đến ${email}.`
      }
      const { account, kind } = selection
      switch (kind) {
        case 'lock':
        case 'unlock':
          await changeAccountAccess(token, account.id, kind === 'lock')
          break
        case 'promote':
        case 'demote':
          await changeAccountRole(token, account.id, kind === 'promote' ? 'admin' : 'user')
          break
        case 'delete':
          await deleteAccount(token, account.id, account.email!)
          break
      }
      return `${accountActions[kind].success} ${account.email || account.id}.`
    }, () => {
      if (selection.kind === 'invite') setPage(1)
      if (selection.kind === 'delete' && page > 1 && data?.items.length === 1) setPage(page - 1)
      setDialog(undefined)
      setAttempt(value => value + 1)
    }, accountActionError)
  }

  return <section aria-labelledby="accounts-title">
    <header className="admin-section-heading admin-accounts-heading">
      <div>
        <h1 id="accounts-title">Tài khoản</h1>
        <p>Quản lý quyền và trạng thái truy cập.</p>
      </div>
      <button type="button" className="admin-button admin-button--primary"
        onClick={() => openDialog({ kind: 'invite' })}>
        <span className="admin-account-add-icon" aria-hidden="true">+</span> Mời người dùng
      </button>
    </header>
    {message && <p ref={feedback} tabIndex={-1}
      className="admin-feedback admin-feedback--success admin-account-feedback" role="status">{message}</p>}
    <div className="admin-register admin-account-register">
      <form className="admin-account-filters" role="search" aria-label="Tìm tài khoản"
        onSubmit={applyFilters} onReset={() => { setFilters({}); setPage(1) }}>
        <label className="admin-field admin-account-search">
          <span>Tìm theo email</span>
          <input name="email" type="search" maxLength={254} autoComplete="off" placeholder="Nhập email" />
        </label>
        <label className="admin-field admin-account-role-filter"><span id="account-role-filter">Vai trò</span><select name="role" aria-labelledby="account-role-filter">
          <option value="">Tất cả</option>
          {Object.entries(roleLabels).map(([role, label]) => <option key={role} value={role}>{label}</option>)}
        </select></label>
        <div className="admin-account-filter-buttons">
          <button type="submit" className="admin-button">Tìm kiếm</button>
          {filtered && <button type="reset" className="admin-button admin-account-clear">Bỏ lọc</button>}
        </div>
      </form>
      {loading && <p className="admin-empty admin-account-empty" role="status">Đang tải tài khoản…</p>}
      {error && <div className="admin-empty admin-account-empty"><p role="alert">{error}</p>
        <button type="button" className="admin-button" onClick={() => setAttempt(value => value + 1)}>Thử lại</button>
      </div>}
      {data && <>
        {data.items.length > 0 ? <table className="admin-account-table" role="table" aria-label="Danh sách tài khoản">
          <thead role="rowgroup"><tr role="row">
            {['Tài khoản', 'Vai trò', 'Thao tác'].map(title =>
              <th key={title} role="columnheader" scope="col">{title}</th>)}
          </tr></thead>
          <tbody role="rowgroup">{data.items.map(account =>
            <AccountRow key={account.id} account={account} viewer={data.viewer_role}
              onAction={kind => openDialog({ kind, account })} />
          )}</tbody>
        </table> : <div className="admin-empty admin-account-empty" role="status">
          <h3>{filtered ? 'Không tìm thấy tài khoản phù hợp.' : 'Chưa có tài khoản.'}</h3>
          {filtered && <p>Thử email khác hoặc bỏ bộ lọc.</p>}
        </div>}
        <nav className="admin-pagination admin-account-pagination" aria-label="Phân trang tài khoản">
          <span>Trang {page}</span>
          <div>
            <button type="button" className="admin-button" disabled={page === 1} onClick={() => setPage(page - 1)}>Trang trước</button>
            <button type="button" className="admin-button" disabled={!data.has_next} onClick={() => setPage(page + 1)}>Trang sau</button>
          </div>
        </nav>
      </>}
    </div>
    {dialog && <AdminDialog title={details?.title ?? 'Mời người dùng'} busy={pending}
      onClose={() => setDialog(undefined)}>
      <form className="admin-account-dialog" onSubmit={confirm}>
        <div className="admin-dialog-body">
          {invite && <>
            <label className="admin-field">
              <span>Email người nhận</span>
              <input name="email" type="email" required maxLength={254} disabled={pending}
                aria-describedby={actionError ? 'account-invite-hint account-action-error' : 'account-invite-hint'}
                data-dialog-initial-focus />
            </label>
            <p id="account-invite-hint" className="admin-account-invite-hint">Người nhận sẽ nhận email để đặt mật khẩu.</p>
          </>}
          {account && details && <>
            <div className="admin-account-target">
              <span>Tài khoản</span>
              <strong>{account.email || account.id}</strong>
            </div>
            <p className={deleting ? 'admin-account-delete-note' : undefined}>{details.description}</p>
          </>}
          {actionError && <p id="account-action-error" className="admin-field-error" role="alert">{actionError}</p>}
        </div>
        <div className="admin-dialog__actions">
          <button type="button" className="admin-button" disabled={pending} onClick={() => setDialog(undefined)}
            data-dialog-initial-focus={deleting ? true : undefined}>Hủy</button>
          <button type="submit" className="admin-button admin-button--primary" disabled={pending}>
            {pending ? 'Đang xử lý…' : details?.title ?? 'Gửi lời mời'}
          </button>
        </div>
      </form>
    </AdminDialog>}
  </section>
}
