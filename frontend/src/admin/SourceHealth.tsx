import { useEffect } from 'react'
import { ApiNetworkError, ApiRequestError, authorizedRequest, QuestionAuthenticationError } from '../api'

type Report = { active: number; warnings: { issues: string[] }[] }
type Budget = { status: string }

const issues = new Map([
  ['empty', 'chưa có nội dung được lập chỉ mục'],
  ['missing_chunks', 'thiếu đoạn văn bản'],
  ['missing_vectors', 'thiếu vector'],
  ['profile', 'chỉ mục khác cấu hình embedding hiện tại'],
  ['duplicate', 'trùng nội dung với tài liệu đang bật'],
  ['versions', 'các đoạn thuộc nhiều phiên bản'],
  ['major', 'chưa xác định được ngành'],
  ['code', 'chưa đọc được mã ngành'],
  ['cohort', 'chưa đọc được khóa hoặc năm tuyển sinh'],
  ['conflict', 'thông tin ngành, mã hoặc khóa chưa nhất quán'],
])
const indexErrors = new Set(['empty', 'missing_chunks', 'missing_vectors', 'profile', 'versions'])

const budgetMessages = new Map([
  ['credentials', 'Cần kiểm tra khóa API'],
  ['forbidden', 'Kiểm tra quyền truy cập và hạn mức'],
  ['budget', 'Yêu cầu vượt ngân sách'],
  ['exhausted', 'Đã hết hạn mức'],
  ['rate_limit', 'Đang bị giới hạn tần suất'],
  ['timeout', 'Quá thời gian kiểm tra'],
  ['unavailable', 'Chưa kiểm tra được hạn mức'],
  ['low', 'Sắp hết hạn mức (còn tối đa 10%)'],
])

// Only log known codes. The admin can match warnings[i] in the Network response
// without copying filenames, provider responses or credentials into the console.
function logReport(report: Report) {
  if (report.active === 0) console.warn('[RAG] rag-health · Chưa có tài liệu đang sử dụng.')
  report.warnings.forEach(({ issues: codes }, index) => {
    const details = codes.map(code => issues.has(code) ? code + ' — ' + issues.get(code) : 'Cảnh báo chưa xác định')
    const message = '[RAG] rag-health · warnings[' + index + '] · ' + details.join(' · ')
    if (codes.some(code => indexErrors.has(code))) console.error(message)
    else console.warn(message)
  })
}

function logBudget({ status }: Budget) {
  if (['disabled', 'available', 'uncapped'].includes(status)) return
  const code = budgetMessages.has(status) ? status : 'unavailable'
  const message = '[RAG] OpenRouter · ' + code + ' — ' + budgetMessages.get(code)
  if (code === 'low') console.warn(message)
  else console.error(message)
}

export function SourceHealth({ token, revision, onFailure }: {
  token: string; revision: number; onFailure: (error: unknown) => void
}) {
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    async function check<T>(endpoint: string, log: (data: T) => void) {
      try {
        const response = await authorizedRequest('/admin/' + endpoint, token, { signal, cache: 'no-store' })
        const data = await response.json()
        if (!signal.aborted) log(data)
      } catch (error) {
        if (signal.aborted) return
        onFailure(error)
        const reason = error instanceof ApiRequestError ? 'HTTP ' + error.status
          : error instanceof QuestionAuthenticationError ? 'HTTP 401'
          : error instanceof ApiNetworkError ? 'Lỗi kết nối' : 'Phản hồi không hợp lệ'
        console.error('[RAG] ' + endpoint + ' · ' + reason)
      }
    }
    void check('rag-health', logReport)
    void check('openrouter-budget', logBudget)
    return () => controller.abort()
  }, [token, revision, onFailure])
  return null
}
