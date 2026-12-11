import { useLayoutEffect } from 'react'
import type { KeyboardEvent, RefObject } from 'react'
import { SpeechWaveform } from './SpeechWaveform'
import { useVietnameseSpeechRecognition } from './useVietnameseSpeechRecognition'

type ChatComposerProps = {
  draft: string
  conversationId: string
  isPending: boolean
  stopping?: boolean
  onStop?: () => void
  inputRef: RefObject<HTMLTextAreaElement | null>
  onDraftChange: (draft: string) => void
  onSubmit: () => void
  helperText?: string | null
  describedBy?: string
  submitLabel?: string
  onSpeechTranscript: (conversationId: string, transcript: string) => void
  submitDisabled?: boolean
}

export function ChatComposer({
  draft,
  conversationId,
  isPending,
  stopping,
  onStop,
  inputRef,
  onDraftChange,
  onSubmit,
  helperText,
  describedBy,
  submitLabel,
  onSpeechTranscript,
  submitDisabled,
}: ChatComposerProps) {
  const visibleHelperText = helperText === undefined
    ? (isPending ? 'Đang chờ câu trả lời…' : 'Enter để gửi · Shift + Enter để xuống dòng')
    : helperText
  const speech = useVietnameseSpeechRecognition({
    conversationId,
    disabled: isPending,
    onFinalTranscript: onSpeechTranscript,
  })
  const listening = speech.state === 'listening'
  const transcribing = speech.state === 'transcribing'
  const voiceActive = listening || transcribing
  const canSubmit = !isPending && !submitDisabled && Boolean(draft.trim())

  useLayoutEffect(() => {
    const textarea = inputRef.current
    if (!textarea) return

    textarea.style.height = 'auto'
    textarea.style.height = `${Math.min(textarea.scrollHeight, 152)}px`
  }, [draft, inputRef])

  function submitQuestion() {
    if (voiceActive || canSubmit) speech.cancelRecognition()
    if (canSubmit) onSubmit()
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
      event.preventDefault()
      submitQuestion()
    }
  }

  return (
    <div className="composer-dock">
      <form className={voiceActive ? 'composer composer--voice' : 'composer'} aria-label="Đặt câu hỏi" onSubmit={(event) => {
        event.preventDefault()
        submitQuestion()
      }}>
        <label className="visually-hidden" htmlFor="question">Câu hỏi của bạn</label>
        <textarea
          id="question"
          name="question"
          rows={1}
          ref={inputRef}
          value={draft}
          onChange={(event) => onDraftChange(event.target.value)}
          readOnly={isPending}
          onKeyDown={handleKeyDown}
          placeholder="Ví dụ: Điều kiện xét tốt nghiệp gồm những gì?"
          aria-describedby={describedBy ?? (visibleHelperText ? 'composer-help' : undefined)}
        />
        {voiceActive && (
          <>
            <button
              className="microphone-button microphone-button--cancel"
              type="button"
              aria-label="Hủy nhập bằng giọng nói"
              title="Hủy nhập bằng giọng nói"
              onClick={() => {
                speech.cancelRecognition()
                inputRef.current?.focus()
              }}
            >
              <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
                <path d="m5.5 5.5 9 9m0-9-9 9" strokeLinecap="round" />
              </svg>
            </button>
            <div className="composer-voice-status" id="speech-recognition-status" role="status">
              {listening ? (
                <>
                  <span className="visually-hidden">Đang nghe…</span>
                  <SpeechWaveform capturing={speech.isCapturingAudio} />
                </>
              ) : 'Đang chép lời…'}
            </div>
          </>
        )}
        <button
          className={`microphone-button${listening ? ' microphone-button--listening' : transcribing ? ' microphone-button--transcribing' : ''}`}
          type="button"
          aria-label={listening ? 'Dừng nhập bằng giọng nói' : transcribing ? 'Đang chép lời' : 'Bắt đầu nhập bằng giọng nói'}
          aria-pressed={voiceActive}
          aria-describedby={voiceActive || speech.error ? 'speech-recognition-status' : undefined}
          title={listening ? 'Dừng nghe' : transcribing ? 'Đang chép lời' : 'Nhập bằng giọng nói'}
          disabled={isPending || transcribing}
          onClick={speech.toggleRecognition}
        >
          {listening ? (
            <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
              <rect x="6" y="6" width="8" height="8" rx="1.5" />
            </svg>
          ) : transcribing ? <span className="microphone-spinner" aria-hidden="true" /> : (
            <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
              <rect x="7" y="2.8" width="6" height="10" rx="3" />
              <path d="M4.8 9.5a5.2 5.2 0 0 0 10.4 0M10 14.7v2.5M7.4 17.2h5.2" strokeLinecap="round" />
            </svg>
          )}
        </button>
        {isPending && onStop ? (
          <button type="button" className="send-button" aria-label="Ngưng trả lời" title="Ngưng trả lời" disabled={stopping} onClick={onStop}>
            <svg viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
              <rect x="5" y="5" width="10" height="10" rx="1.25" />
            </svg>
          </button>
        ) : <button type="submit" className={submitLabel ? 'send-button send-button--labeled' : 'send-button'} aria-label={submitLabel ?? 'Gửi câu hỏi'} disabled={!canSubmit}>
          {submitLabel && <span>{submitLabel}</span>}
          <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
            <path d="M10 15V5m-4 4 4-4 4 4" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>}
      </form>
      {speech.error && (
        <p className="speech-recognition-error" id="speech-recognition-status" role="alert">{speech.error}</p>
      )}
      {visibleHelperText && <p className="composer-help" id="composer-help">{visibleHelperText}</p>}
    </div>
  )
}
