import { AdminActionMenu } from './AdminActionMenu'
import type { AdminActionItem } from './AdminActionMenu'
import type { KnowledgeSource } from './adminApi'

export type SourceAction = 'details' | 'original' | 'download' | 'metadata' | 'replace' | 'refresh' | 'status' | 'delete'

export function SourceActions({ source, busy, onAction }: {
  source: KnowledgeSource; busy: boolean; onAction: (action: SourceAction, source: KnowledgeSource) => void
}) {
  const items: AdminActionItem<SourceAction>[] = [{ action: 'details', label: 'Xem chi tiết' }]
  if (source.source_type === 'url') items.push({ action: 'original', label: 'Mở trang gốc' })
  else items.push({ action: 'download', label: 'Tải tệp gốc' })
  items.push(
    { action: 'metadata', label: 'Sửa thông tin' },
    source.source_type === 'file'
      ? { action: 'replace', label: 'Thay file' }
      : { action: 'refresh', label: 'Cập nhật từ liên kết' },
  )
  if (source.is_active) items.push({ action: 'status', label: 'Tạm ngưng' })
  items.push({ action: 'delete', label: 'Xóa vĩnh viễn', danger: true })
  return <AdminActionMenu label={`Thao tác với ${source.filename}`} items={items} disabled={busy}
    onAction={action => onAction(action, source)} />
}
