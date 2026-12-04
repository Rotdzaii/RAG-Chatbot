import { useCallback, useState } from 'react'
import { listAccounts } from './adminApi'
import { useAdminResource } from './adminHooks'

const statusLabels = {
  active: 'Đã xác thực',
  banned: 'Đã khóa',
  unconfirmed: 'Chờ xác thực',
  deleted: 'Đã xóa',
}

export function AdminAccounts({ token, onFailure }: { token: string; onFailure: (error: unknown) => void }) {
  const [input, setInput] = useState('')
  const [email, setEmail] = useState('')
  const [page, setPage] = useState(1)
  const [attempt, setAttempt] = useState(0)
  const load = useCallback((signal: AbortSignal) => listAccounts(token, page, email, signal), [token, page, email])
  const { loading, error, data } = useAdminResource(JSON.stringify([page, email, attempt]), load, onFailure)

  return <section aria-labelledby="accounts-title">
    <header className="admin-section-heading"><h1 id="accounts-title">Tài khoản</h1></header>
    <div className="admin-register admin-account-register">
      <form className="admin-register__toolbar" role="search" onSubmit={event => {
        event.preventDefault()
        setEmail(input.trim())
        setPage(1)
      }}>
        <label className="admin-field">
          <span className="visually-hidden">Tìm theo email</span>
          <input type="search" value={input} maxLength={254} autoComplete="off" placeholder="Tìm theo email…"
            onChange={event => setInput(event.target.value)} />
        </label>
        <button type="submit" className="admin-button">Tìm kiếm</button>
      </form>
      {loading && <p className="admin-empty" role="status">Đang tải tài khoản…</p>}
      {error && <div className="admin-empty"><p role="alert">{error}</p>
        <button className="admin-button" onClick={() => setAttempt(value => value + 1)}>Thử lại</button>
      </div>}
      {data && <>
        {data.items.length ? <table className="admin-account-table" aria-label="Danh sách tài khoản">
          <thead><tr><th scope="col">Email</th><th scope="col">Trạng thái</th></tr></thead>
          <tbody>{data.items.map(account => <tr key={account.id}>
            <td>{account.email || 'Chưa có email'}</td><td>{statusLabels[account.status]}</td>
          </tr>)}</tbody>
        </table> : <p className="admin-empty" role="status">{email ? 'Không tìm thấy tài khoản phù hợp.' : 'Chưa có tài khoản trên trang này.'}</p>}
        <nav className="admin-pagination" aria-label="Phân trang tài khoản">
          <span>Trang {page}</span>
          <div><button className="admin-button" disabled={page === 1} onClick={() => setPage(page - 1)}>Trang trước</button>
            <button className="admin-button" disabled={!data.has_next} onClick={() => setPage(page + 1)}>Trang sau</button></div>
        </nav>
      </>}
    </div>
  </section>
}
