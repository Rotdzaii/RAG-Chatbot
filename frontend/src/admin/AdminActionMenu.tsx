import { useEffect, useId, useRef, useState } from 'react'

export type AdminActionItem<Action extends string> = {
  action: Action
  label: string
  danger?: boolean
}

export function AdminActionMenu<Action extends string>({ label, items, disabled, onAction }: {
  label: string
  items: AdminActionItem<Action>[]
  disabled?: boolean
  onAction: (action: Action) => void
}) {
  const id = useId()
  const menu = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const [position, setPosition] = useState({ top: 0, left: 0 })
  const [expanded, setExpanded] = useState(false)

  useEffect(() => {
    if (!expanded) return
    const close = (event: Event) => {
      if (!(event.target instanceof Node) || !menu.current?.contains(event.target)) menu.current?.hidePopover()
    }
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    return () => {
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
    }
  }, [expanded])

  function focusItem(edge: 'first' | 'last') {
    const buttons = menu.current?.querySelectorAll<HTMLButtonElement>('[role=menuitem]')
    if (buttons?.length) buttons[edge === 'first' ? 0 : buttons.length - 1].focus()
  }

  function open(edge: 'first' | 'last') {
    const popup = menu.current
    const anchor = trigger.current
    if (!popup || !anchor) return
    if (!popup.matches(':popover-open')) popup.showPopover()
    const { top, bottom, right } = anchor.getBoundingClientRect()
    const { width, height } = popup.getBoundingClientRect()
    const fitsBelow = bottom + height + 16 <= window.innerHeight
    const fitsAbove = top - height >= 16
    const desiredTop = fitsBelow || !fitsAbove ? bottom + 4 : top - height - 4
    setPosition({
      top: Math.max(12, Math.min(desiredTop, window.innerHeight - height - 12)),
      left: Math.max(12, Math.min(right - width, window.innerWidth - width - 12)),
    })
    focusItem(edge)
  }

  function closeAndFocusTrigger() {
    menu.current?.hidePopover()
    trigger.current?.focus()
  }

  return <>
    <button ref={trigger} type="button" className="admin-more-button" title={label} aria-label={label}
      aria-haspopup="menu" aria-expanded={expanded} popoverTarget={id} disabled={disabled}
      onClick={event => {
        event.preventDefault()
        if (menu.current?.matches(':popover-open')) closeAndFocusTrigger()
        else open('first')
      }}
      onKeyDown={event => {
        if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
        event.preventDefault()
        open(event.key === 'ArrowDown' ? 'first' : 'last')
      }}>⋯</button>
    <div ref={menu} id={id} popover="auto" role="menu" aria-label={label} className="admin-source-menu" style={position}
      onToggle={event => setExpanded(event.newState === 'open')}
      onKeyDown={event => {
        if (event.key === 'Escape') {
          event.preventDefault()
          closeAndFocusTrigger()
        } else if (event.key === 'Tab') {
          closeAndFocusTrigger()
        } else if (event.key === 'Home' || event.key === 'End') {
          event.preventDefault()
          focusItem(event.key === 'Home' ? 'first' : 'last')
        } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault()
          const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role=menuitem]'))
          const index = buttons.indexOf(document.activeElement as HTMLButtonElement)
          const offset = event.key === 'ArrowDown' ? 1 : -1
          buttons[(index + offset + buttons.length) % buttons.length]?.focus()
        }
      }}>
      {items.map(({ action, label: itemLabel, danger }) => <button key={action} type="button" role="menuitem"
        tabIndex={-1} title={itemLabel} className={danger ? 'admin-menu-danger' : undefined}
        onClick={() => { closeAndFocusTrigger(); onAction(action) }}>{itemLabel}</button>)}
    </div>
  </>
}
