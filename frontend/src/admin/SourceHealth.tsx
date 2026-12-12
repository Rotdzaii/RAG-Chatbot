import { useCallback } from 'react'
import { authorizedRequest } from '../api'
import { useAdminResource } from './adminHooks'

type Report = {
  active: number
  profile: string
  chunks: number
  compatible_vectors: number
  warnings: { id: string; filename: string; issues: string[] }[]
}
type Budget = { status: string; remaining_usd?: number }

const issues: Record<string, string> = {
  empty: 'chưa có nội dung được lập chỉ mục',
  missing_chunks: 'thiếu đoạn văn bản',
  missing_vectors: 'thiếu vector',
  profile: 'chỉ mục khác cấu hình embedding hiện tại',
  duplicate: 'trùng nội dung với tài liệu đang bật',
  versions: 'các đoạn thuộc nhiều phiên bản',
  major: 'chưa xác định được ngành',
  code: 'chưa đọc được mã ngành',
  cohort: 'chưa đọc được khóa hoặc năm tuyển sinh',
  conflict: 'thông tin ngành, mã hoặc khóa chưa nhất quán',
}

const budgetMessages: Record<string, string> = {
  credentials: 'Cần kiểm tra khóa API',
  forbidden: 'Kiểm tra quyền truy cập và hạn mức',
  budget: 'Yêu cầu vượt ngân sách',
  exhausted: 'Đã hết hạn mức',
  rate_limit: 'Đang bị giới hạn tần suất',
  timeout: 'Quá thời gian kiểm tra',
  unavailable: 'Chưa kiểm tra được hạn mức',
  uncapped: 'Khóa không đặt hạn mức riêng',
  available: 'Hạn mức còn lại',
  low: 'Sắp hết hạn mức (còn tối đa 10%)',
}

function budgetText(budget: Budget) {
  const left = budget.remaining_usd
  const amount = left === undefined ? '' : left > 0 && left < 0.01 ? ' · dưới 0,01 USD' :
    ' · ' + left.toLocaleString('vi-VN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' USD'
  return 'OpenRouter · ' + (budgetMessages[budget.status] ?? budgetMessages.unavailable) + amount
}

export function SourceHealth({ token, revision, onFailure }: {
  token: string; revision: number; onFailure: (error: unknown) => void
}) {
  const loadHealth = useCallback(async (signal: AbortSignal): Promise<Report> =>
    (await authorizedRequest('/admin/rag-health', token, { signal, cache: 'no-store' })).json(), [token])
  const loadBudget = useCallback(async (signal: AbortSignal): Promise<Budget> =>
    (await authorizedRequest('/admin/openrouter-budget', token, { signal, cache: 'no-store' })).json(), [token])
  const key = JSON.stringify([token, revision])
  const health = useAdminResource(key, loadHealth, onFailure)
  const budget = useAdminResource(key, loadBudget, onFailure)
  const report = health.data
  const status = budget.data?.status
  const warning = health.error || budget.error || report?.warnings.length || report?.active === 0 ||
    (status && !['disabled', 'available', 'uncapped'].includes(status))
  return <details className={'admin-source-health' + (warning ? ' admin-source-health--warning' : '')}>
    <summary>
      <strong>{report ? report.active ? 'Chỉ mục · ' + report.compatible_vectors + '/' + report.chunks + ' vector tương thích'
        : 'Chưa có tài liệu đang sử dụng' : health.loading ? 'Đang kiểm tra chỉ mục…' : 'Chưa kiểm tra được chỉ mục'}</strong>
      {!!report?.warnings.length && <strong> · {report.warnings.length} tài liệu cần kiểm tra</strong>}
      {status !== 'disabled' && <span>{budget.data ? budgetText(budget.data) : budget.loading ?
        'Đang kiểm tra hạn mức…' : 'Chưa kiểm tra được hạn mức OpenRouter'}</span>}
    </summary>
    {report && <p>{report.active} tài liệu đang sử dụng · <code>{report.profile}</code></p>}
    {!!report?.warnings.length && <ul>{report.warnings.map(item =>
      <li key={item.id}><strong>{item.filename}</strong> — {item.issues.map(code => issues[code] ?? code).join(', ')}</li>
    )}</ul>}
    {health.error && <p>Hãy tải lại danh sách để kiểm tra chỉ mục.</p>}
    {status !== 'disabled' && <p>Hạn mức áp dụng cho khóa API. Xem <a href="https://openrouter.ai/settings/credits"
      target="_blank" rel="noopener noreferrer">số dư tài khoản trên OpenRouter</a>.</p>}
  </details>
}
