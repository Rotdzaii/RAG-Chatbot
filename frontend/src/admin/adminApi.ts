import { ApiNetworkError, ApiRequestError, authorizedRequest } from '../api'

export type KnowledgeSource = {
  id: string
  is_active: boolean
  openrouter_reindex_required?: boolean
  filename: string
  mime_type: string
  source_type: 'file' | 'url'
  source_url: string | null
  created_at: string
  updated_at: string
  last_checked_at: string | null
  chunk_count: number
}

export type SourcePage = { items: KnowledgeSource[]; total: number; limit: number; offset: number }

export type AccountRole = 'system_admin' | 'admin' | 'user'
export type AdminAccount = {
  id: string
  email: string | null
  role: AccountRole
  email_verified: boolean
  status: 'active' | 'banned' | 'deleted'
}
export type AccountPage = { items: AdminAccount[]; has_next: boolean; viewer_role: AccountRole }

export async function listAccounts(token: string, page: number, filters: Record<string, string>, signal: AbortSignal): Promise<AccountPage> {
  const params = new URLSearchParams({ page: String(page) })
  for (const [key, value] of Object.entries(filters)) {
    if (value) params.set(key, value)
  }
  return (await authorizedRequest('/admin/accounts?' + params, token, { signal })).json()
}

export function changeAccountAccess(token: string, id: string, banned: boolean) {
  return authorizedRequest(`/admin/accounts/${encodeURIComponent(id)}/access`, token, {
    method: 'PATCH', body: JSON.stringify({ banned }),
  })
}

export function changeAccountRole(token: string, id: string, role: Exclude<AccountRole, 'system_admin'>) {
  return authorizedRequest(`/admin/accounts/${encodeURIComponent(id)}/role`, token, {
    method: 'PATCH', body: JSON.stringify({ role }),
  })
}

export function deleteAccount(token: string, id: string, email: string) {
  return authorizedRequest(`/admin/accounts/${encodeURIComponent(id)}`, token, {
    method: 'DELETE', body: JSON.stringify({ email }),
  })
}

export type StatisticsRange = { from: string; to: string }
export type StatisticsOutcome = 'answered' | 'partial' | 'insufficient_evidence' | 'clarification' | 'unavailable' | 'error'
export type StatisticsMeasure = { count: number | null; ratio: number | null }
export type DailyClassified = { date: string; count: number | null }
export type AdminStatistics = {
  start_date: string
  end_date: string
  timezone: string
  data_started_at: string | null
  outcome_denominator: number
  daily_classified: DailyClassified[]
  unclassified: number
  running: number
  cancelled: number
  by_outcome: Record<StatisticsOutcome, StatisticsMeasure>
  by_executed_route: Record<'internal' | 'general' | 'web' | 'mixed' | 'none', StatisticsMeasure>
  cited_answer_denominator: number
  ranked_documents: {
    document_id: string
    filename: string | null
    deleted: boolean
    count: number
    ratio: number | null
  }[]
}

export async function getStatistics(token: string, range: StatisticsRange, signal: AbortSignal): Promise<AdminStatistics> {
  const params = new URLSearchParams(range)
  return (await authorizedRequest('/admin/statistics?' + params, token, { signal })).json()
}

export async function getSource(token: string, id: string, signal?: AbortSignal): Promise<KnowledgeSource> {
  return (await authorizedRequest(`/admin/knowledge-sources/${encodeURIComponent(id)}`, token, { signal })).json()
}

export async function getSourceDownload(token: string, source: KnowledgeSource) {
  const response = await authorizedRequest(`/admin/knowledge-sources/${encodeURIComponent(source.id)}/file`, token)
  const disposition = response.headers.get('Content-Disposition') ?? ''
  const encodedName = /;\s*filename\*=UTF-8''([^;]+)/i.exec(disposition)?.[1]
  return {
    blob: await response.blob(),
    filename: encodedName ? decodeURIComponent(encodedName) : source.filename,
  }
}

export function sourceDownloadError(error: unknown) {
  if (error instanceof ApiRequestError) {
    if (error.status === 404) return 'Không tìm thấy tệp gốc cho tài liệu này.'
    if (error.status === 503) return 'Không đọc được tệp gốc trong kho lưu trữ. Hãy kiểm tra tệp đã lưu rồi thử lại.'
  }
  return adminError(error)
}

export type SourceMutation = { document_id: string; filename: string; chunk_count: number; status: 'updated' | 'unchanged' }
export async function listSources(token: string, offset = 0, sourceType = '', signal?: AbortSignal, limit = 20, active = '', filename = ''): Promise<SourcePage> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) })
  if (active) params.set('is_active', active)
  if (filename.trim()) params.set('filename', filename.trim())
  if (sourceType) params.set('source_type', sourceType)
  return (await authorizedRequest(`/admin/knowledge-sources?${params}`, token, { signal, cache: 'no-store' })).json()
}

export async function importSourceURL(token: string, url: string) {
  return (await authorizedRequest('/admin/knowledge-sources/url', token, {
    method: 'POST', body: JSON.stringify({ url }),
  })).json()
}

export async function replaceSourceFile(token: string, id: string, file: File): Promise<SourceMutation> {
  const body = new FormData()
  body.append('file', file)
  return (await authorizedRequest(`/admin/knowledge-sources/${encodeURIComponent(id)}/file`, token, { method: 'PUT', body })).json()
}

export async function deleteSource(token: string, id: string, pausedOnly = false) {
  await authorizedRequest(`/admin/knowledge-sources/${encodeURIComponent(id)}${pausedOnly ? '?paused_only=true' : ''}`, token, { method: 'DELETE' })
}

export function sourceFile(file: File): File {
  if (!/\.(pdf|txt)$/i.test(file.name)) throw new Error('Chọn tài liệu PDF hoặc TXT.')
  if (!file.size) throw new Error('Tài liệu đang trống. Hãy chọn file khác.')
  if (file.size > 10 * 1024 * 1024) throw new Error('Tài liệu vượt quá 10 MiB. Hãy chọn file nhỏ hơn.')
  return new File([file], file.name, { type: /\.pdf$/i.test(file.name) ? 'application/pdf' : 'text/plain' })
}

export function adminError(error: unknown): string {
  if (error instanceof ApiNetworkError) return 'Không kết nối được máy chủ. Kiểm tra kết nối rồi thử lại.'
  if (error instanceof ApiRequestError) {
    if (error.status === 409) {
      const match = /^Duplicate file (name|content) \((active|paused)\): (.+)$/u.exec(error.message)
      if (match) {
        const [, kind, state, name] = match
        const tab = state === 'paused' ? 'Tạm ngưng' : 'Đang sử dụng'
        const hint = kind === 'name' ? 'Đổi tên tệp mới hoặc dùng “Thay file” để cập nhật tài liệu cũ.'
          : state === 'paused' ? 'Chọn “Mở lại” để dùng tài liệu đã lưu.' : 'Hãy dùng tài liệu đã lưu.'
        return (kind === 'content' ? 'Trùng nội dung' : 'Trùng tên') + ' với “' + name + '” trong mục ' + tab + '. ' + hint
      }
    }
    if (error.status === 400 || error.status === 422) {
      const page = /^No text recognized by OCR on PDF page (\d+)$/.exec(error.message)
      if (page) return `Không đọc được chữ trong ảnh ở trang ${page[1]}. Hãy dùng bản PDF rõ hơn hoặc có lớp văn bản.`
    }
    if (error.status === 503) {
      if (error.message.startsWith('PDF OCR requires')) {
        return 'Chưa đủ công cụ nhận dạng chữ. Hãy kiểm tra Tesseract và gói tiếng Việt, tiếng Anh trên máy chủ.'
      }
      if (error.message === 'PDF OCR timed out') {
        return 'Đã hết thời gian nhận dạng chữ trong PDF. Tệp chưa được lập chỉ mục. Hãy thử bản PDF có lớp văn bản.'
      }
      if (error.message.startsWith('PDF OCR ')) {
        return 'Không thể nhận dạng chữ trong PDF. Hãy kiểm tra tệp và nhật ký OCR trên máy chủ.'
      }
      const ingestionMessages: Record<string, string> = {
        'Embedding rate limited': 'Dịch vụ tạo chỉ mục đang giới hạn tần suất. Hãy chờ rồi thử lại.',
        'Embedding credentials': 'Không xác thực được khóa API của dịch vụ embedding.',
        'Embedding forbidden': 'Dịch vụ embedding từ chối truy cập. Kiểm tra quyền và hạn mức.',
        'Embedding budget': 'Yêu cầu tạo chỉ mục vượt ngân sách. Kiểm tra hạn mức và số dư.',
        'Embedding timeout': 'Dịch vụ tạo chỉ mục phản hồi quá chậm. Hãy thử lại sau.',
        'Embedding unavailable': 'Không thể tạo chỉ mục cho tài liệu. Hãy kiểm tra dịch vụ embedding.',
        'Source file storage is read-only': 'Kho tệp đang ở chế độ chỉ đọc. Admin chưa thể thêm hoặc thay tệp.',
        'Source file storage write failed': 'Không thể lưu tệp gốc. Hãy kiểm tra cấu hình kho tệp.',
        'Database unavailable': 'Không kết nối hoặc ghi được vào cơ sở dữ liệu.',
      }
      if (Object.hasOwn(ingestionMessages, error.message)) return ingestionMessages[error.message]
    }
    const messages: Record<number, string> = {
      400: 'Dữ liệu chưa hợp lệ. Kiểm tra tài liệu hoặc địa chỉ liên kết.',
      404: 'Tài liệu không còn tồn tại. Hãy tải lại danh sách.',
      409: 'Tài liệu đã tồn tại hoặc vừa được thay đổi. Hãy tải lại danh sách trước khi thử lại.',
      413: 'Tài liệu vượt giới hạn 10 MiB. Hãy chọn tài liệu nhỏ hơn.',
      415: 'Định dạng không được hỗ trợ. Hãy dùng PDF, TXT hoặc trang web VLU có nội dung văn bản.',
      422: 'Không đọc được nội dung hợp lệ. Kiểm tra tài liệu, mã hóa UTF-8 của TXT hoặc liên kết.',
      502: 'Không tải được tài liệu từ liên kết. Kiểm tra địa chỉ và thử lại sau.',
      503: 'Dịch vụ tạm thời chưa sẵn sàng. Hãy thử lại sau.',
    }
    return messages[error.status] ?? 'Thao tác chưa hoàn tất. Hãy tải lại danh sách để kiểm tra trước khi thử lại.'
  }
  return 'Thao tác chưa hoàn tất. Hãy thử lại sau.'
}

export async function setSourceStatus(token: string, id: string, active: boolean, reindex = false) {
  return (await authorizedRequest(`/admin/knowledge-sources/${encodeURIComponent(id)}/status`, token, {
    method: 'PATCH', body: JSON.stringify({ is_active: active, reindex_openrouter: active && reindex ? true : undefined }),
  })).json()
}
