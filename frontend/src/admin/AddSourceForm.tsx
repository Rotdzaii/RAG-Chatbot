import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiRequestError, uploadDocument } from '../api'
import { adminError, importSourceURL, sourceFile } from './adminApi'
import type { useAdminMutation } from './adminHooks'

const maxFiles = 10
const maxBatchMiB = 50
const bytesPerMiB = 1024 * 1024

type Item = {
  file: File
  state: 'waiting' | 'sending' | 'done' | 'failed' | 'invalid'
  error?: string
}

function fileKey(file: File) {
  return file.name.normalize('NFKC').trim().replace(/\s+/gu, ' ').toLowerCase()
}

function prepare(file: File): Item {
  try {
    return { file: sourceFile(file), state: 'waiting' }
  } catch (error) {
    return { file, state: 'invalid', error: error instanceof Error ? error.message : 'Tài liệu chưa hợp lệ.' }
  }
}

// A bad file must not block its siblings. Pause on service, network or session errors.
function fileSpecific(error: unknown) {
  return error instanceof ApiRequestError && (
    [400, 409, 413, 415, 422].includes(error.status) ||
    (error.status === 503 && ['PDF OCR timed out', 'PDF OCR rendering or decoding failed',
      'PDF OCR page count mismatch'].includes(error.message))
  )
}

type Props = {
  token: string
  mutation: ReturnType<typeof useAdminMutation>
  onClose: () => void
  reload: () => void
}

export function AddSourceForm({ token, mutation, onClose, reload }: Props) {
  const [mode, setMode] = useState('file')
  const [url, setURL] = useState('')
  const [items, setItems] = useState<Item[]>([])
  const [validation, setValidation] = useState('')
  const [stopping, setStopping] = useState(false)
  const stop = useRef(false)
  const busy = mutation.pending
  const selectedBytes = items.reduce((sum, item) => sum + item.file.size, 0)
  const batch = mode === 'file' && items.length > 1
  const done = items.filter(item => item.state === 'done').length
  const pending = items.filter(item => item.state === 'waiting' || item.state === 'failed')
  const sending = items.find(item => item.state === 'sending')

  useEffect(() => () => { stop.current = true }, [])
  useEffect(() => {
    if (!busy || !batch) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [batch, busy])

  function select(files: FileList | null) {
    if (!files?.length) return
    const keys = new Set(items.map(item => fileKey(item.file)))
    const additions: File[] = []
    let bytes = selectedBytes
    let duplicates = 0
    // Validate the entire new selection before changing the existing queue.
    for (let i = 0; i < files.length; i++) {
      const file = files[i]
      const key = fileKey(file)
      if (keys.has(key)) {
        duplicates++
        continue
      }
      if (items.length + additions.length >= maxFiles) {
        setValidation(`Chưa thêm các tệp vừa chọn. Mỗi lượt tối đa ${maxFiles} tệp. Hãy chọn ít tệp hơn.`)
        return
      }
      bytes += file.size
      if (bytes > maxBatchMiB * bytesPerMiB) {
        setValidation(`Chưa thêm các tệp vừa chọn. Tổng dung lượng vượt ${maxBatchMiB} MiB. Hãy chia thành nhiều lượt.`)
        return
      }
      keys.add(key)
      additions.push(file)
    }
    setItems([...items, ...additions.map(prepare)])
    setValidation(duplicates ? `Đã bỏ qua tệp trùng tên trong danh sách chọn (${duplicates} tệp).` : '')
    setStopping(false)
    mutation.clear()
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setValidation('')
    if (mode === 'url') {
      let parsed: URL
      try { parsed = new URL(url.trim()) } catch { setValidation('Nhập địa chỉ URL hợp lệ.'); return }
      if (parsed.protocol !== 'https:' || !['vlu.edu.vn', 'www.vlu.edu.vn'].includes(parsed.hostname) || parsed.username || parsed.password || parsed.port || parsed.hash) {
        setValidation('Dùng URL HTTPS thuộc vlu.edu.vn hoặc www.vlu.edu.vn, không có thông tin đăng nhập, cổng riêng hoặc phần #.'); return
      }
      void mutation.run(async () => { await importSourceURL(token, url.trim()); return 'Đã thêm tài liệu từ liên kết.' }, () => { onClose(); reload() })
      return
    }
    if (!items.length) { setValidation('Hãy chọn tài liệu trước khi tiếp tục.'); return }
    if (!pending.length) return
    stop.current = false
    setStopping(false)
    let added = 0
    function update(file: File, state: Item['state'], error?: string) {
      setItems(current => current.map(item => item.file === file ? { file, state, error } : item))
    }
    void mutation.run(async () => {
      // POST /documents finishes ingestion before returning. Keep exactly one request in flight.
      for (const { file } of pending) {
        if (stop.current) break
        update(file, 'sending')
        try {
          await uploadDocument(file, token)
          update(file, 'done')
          added++
        } catch (error) {
          update(file, 'failed', adminError(error))
          if (!fileSpecific(error)) {
            if (added && !stop.current) reload()
            throw error
          }
        }
      }
      if (done + added !== items.length) return ''
      return batch ? `Đã thêm ${items.length} tài liệu.` : `Đã thêm tài liệu “${items[0].file.name}”.`
    }, () => {
      if (done + added === items.length) onClose()
      if (added) reload()
    })
  }

  let submitText = 'Thêm tài liệu'
  if (batch && pending.length) {
    if (pending.every(item => item.state === 'failed')) submitText = 'Thử lại các tệp lỗi'
    else if (done || mutation.error) submitText = 'Tiếp tục'
  }

  function progressText() {
    if (sending) return `Giữ trang mở. Đang xử lý ${sending.file.name}`
    if (mutation.error) return 'Đã tạm dừng. Kiểm tra tệp báo lỗi trước khi tiếp tục.'
    if (stopping && pending.length) return 'Đã dừng. Bạn có thể tiếp tục hoặc đóng cửa sổ này.'
    if (items.some(item => item.state === 'invalid')) return 'Tệp không hợp lệ được bỏ qua. Hãy bỏ chọn hoặc chọn tệp khác.'
    if (pending.some(item => item.state === 'failed')) return 'Kiểm tra các tệp báo lỗi trước khi thử lại.'
    return 'Các tệp được xử lý lần lượt.'
  }

  return <form onSubmit={submit} aria-busy={busy}>
    <div className="admin-dialog-body"><fieldset disabled={busy}>
      <div className="admin-upload-tabs" role="tablist" aria-label="Cách thêm tài liệu">
        {[['file', 'Tải tệp lên'], ['url', 'Nhập URL']].map(([value, label]) =>
          <button type="button" role="tab" id={`source-tab-${value}`} key={value} aria-selected={mode === value}
            aria-controls="admin-upload-panel" onClick={() => { setMode(value); setValidation(''); mutation.clear() }}>{label}</button>)}
      </div>
      <div id="admin-upload-panel" role="tabpanel" aria-labelledby={`source-tab-${mode}`}>
        {mode === 'file' ? <>
          <label className="admin-file-input">Chọn tài liệu
            <span className="admin-file-picker">
              <input data-dialog-initial-focus type="file" multiple aria-label="Chọn tài liệu" accept=".pdf,.txt,application/pdf,text/plain"
                onChange={event => { select(event.target.files); event.target.value = '' }} aria-describedby="admin-file-help admin-file-naming-help" />
              <span className="admin-file-picker__button" aria-hidden="true">{items.length ? 'Chọn thêm tệp' : 'Chọn tệp'}</span>
              <span id="admin-file-help">PDF hoặc TXT (UTF-8), tối đa 10 MiB mỗi tệp. Mỗi lượt tối đa {maxFiles} tệp và tổng cộng {maxBatchMiB} MiB.</span>
            </span>
            <span>Tên và nội dung phải khác các tệp đã lưu, kể cả tệp tạm ngưng.</span>
            <span id="admin-file-naming-help">Gợi ý đặt tên: ky-thuat-phan-mem_k32_chuong-trinh-dao-tao.pdf (không bắt buộc).</span>
          </label>
          {validation && <p className="admin-field-error" role="alert">{validation}</p>}
          {items.length > 0 && <p aria-live="polite">Đã chọn {items.length}/{maxFiles} tệp · {(selectedBytes / bytesPerMiB).toLocaleString('vi-VN', { maximumFractionDigits: 2 })}/{maxBatchMiB} MiB</p>}
          {items.length > 0 && <ol className="admin-upload-list" aria-label="Tệp đã chọn">
            {items.map(({ file, state, error }) => <li key={fileKey(file)} data-state={state}>
              <div><strong>{file.name}</strong>
                {error ? <span role="alert">{error}</span> : <span>{state === 'done' ? 'Đã thêm' : state === 'sending' ? 'Đang xử lý' : 'Đang chờ'}</span>}
              </div>
              {state !== 'done' && !busy && <button type="button" className="admin-icon-button" aria-label={`Bỏ chọn ${file.name}`}
                onClick={() => { setItems(items.filter(item => item.file !== file)); setValidation(''); mutation.clear() }}>×</button>}
            </li>)}
          </ol>}
        </> : <label className="admin-field">Địa chỉ liên kết<input type="url" required placeholder="https://www.vlu.edu.vn/…" value={url} onChange={event => setURL(event.target.value)} /><span>Trang web, PDF hoặc TXT thuộc tên miền VLU.</span></label>}
      </div>
      {mode === 'url' && validation && <p className="admin-field-error" role="alert">{validation}</p>}
    </fieldset>
    {mutation.error && mode === 'url' && <p className="admin-field-error" role="alert">{mutation.error}</p>}
    </div>
    <footer className="admin-dialog__actions">
      {batch ? <div className="admin-upload-progress" role="status">
        <progress aria-label="Tệp đã thêm" value={done} max={items.length} />
        <strong>Đã thêm {done}/{items.length} tệp</strong>
        <span>{progressText()}</span>
      </div> : busy && <p role="status">Đang xử lý tài liệu. Vui lòng chờ kết quả trước khi gửi lại.</p>}
      {batch && busy ? <button type="button" className="admin-button" disabled={stopping || pending.length === 0}
        onClick={() => { stop.current = true; setStopping(true) }}>{stopping ? 'Đang dừng…' : 'Dừng sau tệp này'}</button>
        : <button type="button" className="admin-button" disabled={busy} onClick={() => { mutation.clear(); onClose() }}>{done ? 'Đóng' : 'Hủy'}</button>}
      <button type="submit" className="admin-button admin-button--primary" disabled={busy || (mode === 'file' && items.length > 0 && !pending.length)}>
        {busy ? 'Đang xử lý…' : submitText}
      </button>
    </footer>
  </form>
}
