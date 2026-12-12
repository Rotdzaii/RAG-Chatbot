import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { createPortal } from 'react-dom'
import type { Conversation, ConversationHistoryAction } from './types'
import { sortConversations } from './conversationUtils'

export type ConversationListActions = {
  onAction: (action: ConversationHistoryAction, conversationId: string, trigger: HTMLElement) => void
  actionErrors: Record<string, string>
  isBusy: boolean
}

type ConversationListProps = {
  conversations: Conversation[]
  activeConversationId: string | null
  isLoading: boolean
  loadError?: string
  actions: ConversationListActions
  onRetryLoad: () => void
  onSelect: (conversationId: string) => void
}

type OpenMenu = {
  conversationId: string
  x: number
  y: number
  trigger: HTMLElement
}

export function ConversationList({
  conversations,
  activeConversationId,
  isLoading,
  loadError,
  actions,
  onRetryLoad,
  onSelect,
}: ConversationListProps) {
  const componentId = useId()
  const [menu, setMenu] = useState<OpenMenu | null>(null)
  const menuElement = useRef<HTMLDivElement>(null)
  const target = menu && conversations.find(conversation => conversation.id === menu.conversationId)
  const closeMenu = useCallback((restoreFocus = false) => {
    setMenu(null)
    if (restoreFocus) menu?.trigger.focus({ preventScroll: true })
  }, [menu])

  useLayoutEffect(() => {
    if (!menu || !menuElement.current) return
    const element = menuElement.current
    const width = element.offsetWidth
    const height = element.offsetHeight
    element.style.left = Math.max(8, Math.min(menu.x, window.innerWidth - width - 8)) + 'px'
    element.style.top = Math.max(8, Math.min(menu.y, window.innerHeight - height - 8)) + 'px'
    const firstItem = element.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled)')
    const focusTarget = firstItem ?? element
    focusTarget.focus({ preventScroll: true })
  }, [menu])

  useEffect(() => {
    if (!menu) return
    const handlePointerDown = (event: PointerEvent) => {
      if (event.target instanceof Node && !menuElement.current?.contains(event.target)
          && !menu.trigger.contains(event.target)) closeMenu()
    }
    const handleViewChange = (event: Event) => {
      if (event.target instanceof Node && menuElement.current?.contains(event.target)) return
      closeMenu()
    }
    document.addEventListener('pointerdown', handlePointerDown)
    window.addEventListener('resize', handleViewChange)
    window.addEventListener('scroll', handleViewChange, true)
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown)
      window.removeEventListener('resize', handleViewChange)
      window.removeEventListener('scroll', handleViewChange, true)
    }
  }, [closeMenu, menu])

  function openFromButton(conversationId: string, trigger: HTMLElement) {
    const bounds = trigger.getBoundingClientRect()
    setMenu({ conversationId, trigger, x: bounds.right - 212, y: bounds.bottom + 4 })
  }

  function handleMenuKey(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape' || event.key === 'Tab') {
      event.preventDefault()
      event.stopPropagation()
      closeMenu(true)
      return
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
    event.preventDefault()
    const items = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)'))
    if (!items.length) return
    const index = items.indexOf(document.activeElement as HTMLElement)
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1
      : event.key === 'ArrowDown' ? (index + 1) % items.length
        : (index < 0 ? items.length - 1 : (index + items.length - 1) % items.length)
    items[next].focus()
  }

  function choose(action: ConversationHistoryAction) {
    if (!menu) return
    closeMenu(action === 'pin' || action === 'read' || action === 'unread')
    actions.onAction(action, menu.conversationId, menu.trigger)
  }

  const orderedConversations = sortConversations(conversations)
  const pinnedConversations = orderedConversations.filter((conversation) => conversation.isPinned)
  const recentConversations = orderedConversations.filter((conversation) => !conversation.isPinned)

  function renderGroup(groupId: string, label: string, group: Conversation[]) {
    if (group.length === 0) return null
    const headingId = componentId + '-conversation-group-' + groupId

    return (
      <section className="conversation-list__group" aria-labelledby={headingId}>
        <h2 className="history-section-label" id={headingId}>{label}</h2>
        <ol className="conversation-list__items">
          {group.map((conversation) => {
            const isActive = conversation.id === activeConversationId
            const isPending = conversation.turns.some(turn => turn.status === 'pending')
            const isUnread = conversation.readState.read_status !== 'read'
            const unreadId = componentId + '-unread-' + conversation.id
            const menuOpen = target?.id === conversation.id
            const error = actions.actionErrors[conversation.id]
            return (
              <li className={isActive ? 'conversation-list__item conversation-list__item--active' : 'conversation-list__item'}
                key={conversation.id}>
                <div className="conversation-list__row" onContextMenu={event => {
                  if (!conversation.serverId) return
                  const trigger = event.currentTarget.querySelector<HTMLButtonElement>('.conversation-select')
                  if (!trigger) return
                  event.preventDefault()
                  if (event.clientX === 0 && event.clientY === 0) openFromButton(conversation.id, trigger)
                  else setMenu({ conversationId: conversation.id, trigger, x: event.clientX, y: event.clientY })
                }}>
                  <button
                    className="conversation-select"
                    type="button"
                    aria-current={isActive ? 'page' : undefined}
                    aria-label={conversation.title}
                    aria-describedby={isUnread ? unreadId : undefined}
                    title={conversation.title}
                    onClick={() => { closeMenu(); onSelect(conversation.id) }}
                    onKeyDown={event => {
                      if (!conversation.serverId || !(event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10'))) return
                      event.preventDefault()
                      openFromButton(conversation.id, event.currentTarget)
                    }}
                  >
                    {conversation.isPinned && (
                      <svg className="conversation-select__pin" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
                        <path d="m5.1 2.7 5.8 1.6-1.5 2.1.8 2.1-2.3.6L6 13.2 5.6 9 3.8 7.6l2.3-1.1-1-3.8Z" strokeLinejoin="round" />
                      </svg>
                    )}
                    <span className="conversation-select__title">{conversation.title}</span>
                    {isPending && <span className="conversation-select__pending" role="status" aria-label="Đang trả lời" title="Đang trả lời" />}
                    {isUnread && <span className="conversation-select__unread" id={unreadId} role="img" aria-label="Chưa đọc" title="Chưa đọc" />}
                  </button>
                  {conversation.serverId && (
                    <button
                      className="conversation-list__more"
                      type="button"
                      aria-label={'Thao tác: ' + conversation.title}
                      aria-haspopup="menu"
                      aria-expanded={menuOpen}
                      onClick={event => menuOpen ? closeMenu(true) : openFromButton(conversation.id, event.currentTarget)}
                    >⋯</button>
                  )}
                </div>
                {error && <p className="conversation-list__action-error" role="alert">{error}</p>}
              </li>
            )
          })}
        </ol>
      </section>
    )
  }

  const targetIsPending = target && target.turns.some(turn => turn.status === 'pending')
  const canMutate = Boolean(target?.serverId) && !targetIsPending && !actions.isBusy

  return (
    <nav className="conversation-list" aria-label="Danh sách cuộc trò chuyện">
      {isLoading && <p className="conversation-list__status" role="status">Đang tải lịch sử…</p>}
      {loadError && (
        <div className="conversation-list__error" role="alert">
          <p>{loadError}</p>
          <button type="button" onClick={onRetryLoad}>Thử lại</button>
        </div>
      )}
      {!isLoading && !loadError && conversations.length === 0 && (
        <p className="conversation-list__empty">Chưa có cuộc trò chuyện nào.</p>
      )}
      {renderGroup('pinned', 'Đã ghim', pinnedConversations)}
      {renderGroup('recent', 'Gần đây', recentConversations)}
      {menu && target && createPortal(
        <div ref={menuElement} className="conversation-action-menu conversation-history-menu"
          role="menu" tabIndex={-1} aria-label={'Thao tác: ' + target.title} lang="vi" onKeyDown={handleMenuKey}>
          <button type="button" role="menuitem" tabIndex={-1} disabled={!canMutate} onClick={() => choose('rename')}>Đổi tên</button>
          <button type="button" role="menuitem" tabIndex={-1} disabled={!canMutate} onClick={() => choose('pin')}>
            {target.isPinned ? 'Bỏ ghim' : 'Ghim đoạn chat'}
          </button>
          <button type="button" role="menuitem" tabIndex={-1} disabled={actions.isBusy}
            onClick={() => choose(target.readState.read_status === 'read' ? 'unread' : 'read')}>
            {target.readState.read_status === 'read' ? 'Đánh dấu là chưa đọc' : 'Đánh dấu là đã đọc'}
          </button>
          <button type="button" role="menuitem" tabIndex={-1} disabled={actions.isBusy} onClick={() => choose('share')}>Chia sẻ</button>
          <div role="separator" className="conversation-history-menu__separator" />
          <button className="conversation-action-menu__danger" type="button" role="menuitem" tabIndex={-1}
            disabled={!canMutate} onClick={() => choose('delete')}>Xóa đoạn chat</button>
        </div>,
        document.body,
      )}
    </nav>
  )
}
