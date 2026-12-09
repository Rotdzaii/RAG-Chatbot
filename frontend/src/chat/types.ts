import type { PartialAnswer, QuestionResponse, QuestionStage } from '../api'

export type PendingTurn = {
  status: 'pending'
  stage: QuestionStage | 'sending'
  partial?: PartialAnswer
  stopping?: boolean
  stopError?: string
}

export type ChatTurn = {
  id: string
  question: string
  requestId?: string
  requestConversationId?: string
  diverseAnswers?: boolean
  webSearchEnabled?: boolean
} & (
  | PendingTurn
  | { status: 'complete'; response: QuestionResponse }
  | { status: 'error'; message?: string }
)

export type ConversationMessagesStatus = 'new' | 'unloaded' | 'loading' | 'loaded' | 'error'

export type Conversation = {
  id: string
  serverId: string | null
  title: string
  titleKind: 'default' | 'generated' | 'custom'
  draft: string
  turns: ChatTurn[]
  isPinned: boolean
  diverseAnswers: boolean
  webSearchEnabled: boolean
  createdAt: number
  updatedAt: number
  messagesStatus: ConversationMessagesStatus
  messagesError?: string
}

export type PendingRequest = {
  controller: AbortController
  stop: () => void
  createsConversation: boolean
}

export type ConversationActionKind = 'rename' | 'pin' | 'delete'

export type ConversationActionState = {
  conversationId: string
  kind: ConversationActionKind
} | null
