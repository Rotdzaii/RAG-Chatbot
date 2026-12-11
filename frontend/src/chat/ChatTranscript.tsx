import { lazy, Suspense, type RefObject } from 'react'
import type { ChatTurn } from './types'
import { GoogleGrounding } from './GoogleGrounding'
import type { QuestionStage } from '../api'
import { AnswerSources } from './AnswerSources'
import { RetrievedSources } from './RetrievedSources'
import { citationFileError, useCitationFile } from './useCitationFile'
import { SourceFilePreview } from '../SourceFilePreview'

const progressLabels: Record<QuestionStage | 'sending', string> = {
  sending: 'Đang gửi câu hỏi…', query: 'Đang xử lý câu hỏi…', retrieval: 'Đang tìm tài liệu…',
  generation: 'Đang soạn câu trả lời…', validation: 'Đang hoàn tất câu trả lời…',
  web_search: 'Đang xác minh thông tin trên web…',
}

const AnswerMarkdown = lazy(() => import('./AnswerMarkdown'))

const stageNames: Record<QuestionStage, string> = {
  query: 'Xử lý câu hỏi', retrieval: 'Tìm tài liệu', generation: 'Soạn câu trả lời',
  web_search: 'Tra cứu web', validation: 'Kiểm tra câu trả lời',
}

type ChatTranscriptProps = {
  turns: ChatTurn[]
  isRequestPending: boolean
  accessToken: string | undefined
  containerRef: RefObject<HTMLDivElement | null>
  onRetry: (question: string, turnId: string) => void
  onScroll: () => void
  revealTurnId?: string
  onRevealEnd: () => void
}

export function ChatTranscript({ turns, isRequestPending, accessToken, containerRef, onRetry, onScroll, revealTurnId, onRevealEnd }: ChatTranscriptProps) {
  const { preview, openFile, closePreview } = useCitationFile(accessToken)

  return (
    <>
      <h1 id="conversation-heading" className="visually-hidden">Cuộc trò chuyện</h1>
      <div className="transcript" ref={containerRef} onScroll={onScroll} role="region" aria-label="Lịch sử hỏi đáp" tabIndex={0}>
        {turns.map((turn) => (
          <section className="chat-turn" key={turn.id} aria-label="Lượt hỏi đáp">
            <div className="user-message">
              <span className="message-label">Bạn</span>
              <p className="message-text">{turn.question}</p>
            </div>
            <div className="assistant-message">
              <span className="message-label assistant-identity"><span className="account-avatar assistant-avatar" aria-hidden="true">V</span>Trợ lý</span>
              {turn.status === 'pending' && (
                <>
                  {turn.partial?.answer && <p className="message-text answer-content partial-answer">{turn.partial.answer}</p>}
                  <RetrievedSources documents={turn.partial?.retrieved_sources} websites={turn.partial?.retrieved_web_sources} />
                  {turn.stopError && <p role="alert" className="message-error">{turn.stopError}</p>}
                  <p className="message-text waiting-message" role="status" aria-atomic="true">
                    <span className="waiting-dot" aria-hidden="true" />
                    <span className="waiting-label">
                      {turn.stopping ? 'Đang ngưng trả lời…' : progressLabels[turn.stage]}
                      <span className="waiting-shine" data-text={turn.stopping ? 'Đang ngưng trả lời…' : progressLabels[turn.stage]} aria-hidden="true" />
                    </span>
                  </p>
                </>
              )}
              {turn.status === 'complete' && (
                <div className={revealTurnId === turn.id ? 'answer-reveal' : undefined} onAnimationEnd={onRevealEnd}>
                  {turn.response.answer && (turn.response.status === 'stopped'
                    ? <p className="message-text answer-content partial-answer">{turn.response.answer}</p>
                    : <div className="message-text answer-content">
                    <Suspense fallback={<p>{turn.response.answer}</p>}>
                      <AnswerMarkdown answer={turn.response.answer} sources={turn.response.sources} onOpenFile={openFile} />
                    </Suspense>
                  </div>)}
                  <AnswerSources answer={turn.response.answer} sources={turn.response.sources} onOpenFile={openFile} />
                  {turn.response.status === 'stopped' && <>
                    <RetrievedSources documents={turn.response.retrieved_sources} websites={turn.response.retrieved_web_sources} />
                    <p className="turn-stop-status" role="status">Đã ngưng{turn.response.progress_stage && ` · ${stageNames[turn.response.progress_stage]}`}</p>
                  </>}
                  {turn.response.grounding && <GoogleGrounding result={turn.response.grounding} />}
                  {turn.response.web_answer && (
                    <section className="web-answer" aria-label="Thông tin cập nhật từ web">
                      <strong>{turn.response.web_answer.text ? 'Thông tin cập nhật từ web' : 'Nguồn web đã lưu'}</strong>
                      {turn.response.web_answer.text && <p>{turn.response.web_answer.text}</p>}
                      <ul aria-label="Nguồn web">
                        {turn.response.web_answer.sources.map(source => (
                          <li key={source.url}>
                            <a href={source.url} target="_blank" rel="noopener noreferrer">{source.title}</a>
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}
                </div>
              )}
              {turn.status === 'error' && (
                <div className="message-error" role="alert">
                  <p>{turn.message ?? 'Chưa thể lấy câu trả lời. Câu hỏi của bạn vẫn được giữ lại; hãy thử lại.'}</p>
                  <button type="button" className="retry-button" disabled={isRequestPending} onClick={() => onRetry(turn.question, turn.id)}>
                    Thử lại
                  </button>
                </div>
              )}
            </div>
          </section>
        ))}
      </div>
      {preview && <SourceFilePreview file={preview} describeError={citationFileError} onClose={closePreview} />}
    </>
  )
}
