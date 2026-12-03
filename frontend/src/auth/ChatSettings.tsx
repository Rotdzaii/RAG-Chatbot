import { useId, useLayoutEffect, useRef, useState } from 'react'
import { gsap } from 'gsap'

export type ChatSettingsProps = {
  diverseAnswers: boolean
  disabled: boolean
  onDiverseAnswersChange: (enabled: boolean) => void
}

export function ChatSettings({ diverseAnswers, disabled, onDiverseAnswersChange }: ChatSettingsProps) {
  const labelId = useId()
  const helpId = useId()
  const [helpOpen, setHelpOpen] = useState(false)
  const row = useRef<HTMLDivElement>(null)
  const helpButton = useRef<HTMLButtonElement>(null)
  const thumb = useRef<HTMLSpanElement>(null)
  const previous = useRef(diverseAnswers)

  useLayoutEffect(() => {
    helpButton.current?.focus({ preventScroll: true })
  }, [])

  useLayoutEffect(() => {
    const changed = previous.current !== diverseAnswers
    previous.current = diverseAnswers
    const knob = thumb.current
    if (!changed || !knob || !row.current) return

    const motion = gsap.matchMedia(row.current)
    motion.add('(prefers-reduced-motion: no-preference)', () => {
      gsap.fromTo(knob, { x: diverseAnswers ? -16 : 16 }, {
        x: 0, duration: 0.18, ease: 'power2.out', clearProps: 'transform',
      })
    })
    return () => motion.revert()
  }, [diverseAnswers])

  return (
    <div onKeyDown={event => {
      if (event.key !== 'Escape' || !helpOpen) return
      event.stopPropagation()
      setHelpOpen(false)
      helpButton.current?.focus({ preventScroll: true })
    }}>
      <div className="chat-settings__row" ref={row}>
        <span id={labelId} className="chat-settings__label">Mở rộng tìm kiếm</span>
        <button
          ref={helpButton}
          type="button"
          className="chat-settings__info"
          aria-label="Chú thích Mở rộng tìm kiếm"
          aria-expanded={helpOpen}
          aria-controls={helpId}
          aria-describedby={helpOpen ? helpId : undefined}
          onClick={() => setHelpOpen(current => !current)}
        >
          <span aria-hidden="true">?</span>
        </button>
        <button
          type="button"
          className="chat-settings__switch"
          role="switch"
          aria-labelledby={labelId}
          aria-checked={diverseAnswers}
          disabled={disabled}
          onClick={() => onDiverseAnswersChange(!diverseAnswers)}
        >
          <span className="chat-settings__track" aria-hidden="true">
            <span className="chat-settings__thumb" ref={thumb} />
          </span>
        </button>
      </div>
      <p id={helpId} className="chat-settings__help" hidden={!helpOpen}>
        Khi bật, chatbot có thể thay đổi cách diễn đạt trong các câu trả lời tiếp theo của cuộc trò chuyện này.
      </p>
    </div>
  )
}
