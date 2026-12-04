import type { ConversationMessageApiItem, QuestionSource } from '../api'
import type { ChatTurn } from './types'

function isQuestionSource(value: unknown): value is QuestionSource {
  if (typeof value !== 'object' || value === null) return false
  const source = value as Record<string, unknown>
  return typeof source.citation === 'number'
    && typeof source.chunk_id === 'string'
    && typeof source.document_id === 'string'
    && typeof source.filename === 'string'
    && (source.source_url === undefined || source.source_url === null || typeof source.source_url === 'string')
    && (source.source_file_version_id === undefined || source.source_file_version_id === null || typeof source.source_file_version_id === 'string')
    && (source.mime_type === undefined || source.mime_type === null || typeof source.mime_type === 'string')
    && typeof source.chunk_index === 'number'
    && (source.page_start === undefined || source.page_start === null || typeof source.page_start === 'number')
    && (source.page_end === undefined || source.page_end === null || typeof source.page_end === 'number')
    && (source.cosine_distance === null || typeof source.cosine_distance === 'number')
}

export function mapMessagesToTurns(messages: ConversationMessageApiItem[]): ChatTurn[] {
  const turns: ChatTurn[] = []

  for (let index = 0; index < messages.length; index += 1) {
    const userMessage = messages[index]
    const assistantMessage = messages[index + 1]
    if (userMessage.role !== 'user' || assistantMessage?.role !== 'assistant') continue

    turns.push({
      id: userMessage.id,
      question: userMessage.content,
      status: 'complete',
      response: {
        answer: assistantMessage.content,
        sources: (assistantMessage.citations ?? []).filter(isQuestionSource),
        conversation_id: userMessage.conversation_id,
        web_answer: assistantMessage.web_answer,
        status: assistantMessage.status,
        progress_stage: assistantMessage.progress_stage,
        retrieved_sources: assistantMessage.retrieved_sources,
        retrieved_web_sources: assistantMessage.retrieved_web_sources,
      },
    })
    index += 1
  }

  return turns
}
