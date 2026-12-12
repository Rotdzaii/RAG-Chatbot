const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000'

export type DocumentUploadResponse = {
  document_id: string
  filename: string
  chunk_count: number
}

export type QuestionSource = {
  citation: number
  chunk_id: string
  document_id: string
  filename: string
  title?: string | null
  source_url?: string | null
  source_file_version_id?: string | null
  mime_type?: string | null
  chunk_index: number
  page_start?: number | null
  page_end?: number | null
  cosine_distance: number | null
}

export type GroundedResult = {
  text: string
  sources: { title: string; url: string }[]
  search_suggestions_html: string
}

export type WebAnswer = {
  text: string
  sources: { title: string; url: string }[]
}

type RetrievedEvidence = {
  retrieved_sources?: QuestionSource[]
  retrieved_web_sources?: WebAnswer['sources']
}

export type PartialAnswer = RetrievedEvidence & { answer: string }

type TurnMetadata = RetrievedEvidence & {
  status?: 'completed' | 'stopped'
  progress_stage?: QuestionStage
}

export type ConversationReadState = {
  read_status: 'read' | 'reply' | 'manual'
  read_version: number
}

export type ConversationReadChange =
  | { action: 'read' | 'unread' }
  | { action: 'opened' | 'visible_reply'; version: number }

export type QuestionResponse = TurnMetadata & {
  answer: string
  sources: QuestionSource[]
  conversation_id: string
  grounding?: GroundedResult
  web_answer?: WebAnswer
  read_state?: ConversationReadState
}

export type ConversationApiItem = {
  id: string
  title: string
  is_pinned: boolean
  diverse_answers?: boolean
  web_search_enabled?: boolean
  created_at: string
  updated_at: string
} & Partial<ConversationReadState>

export type ConversationMessageApiItem = TurnMetadata & {
  id: string
  conversation_id: string
  role: 'user' | 'assistant'
  content: string
  citations: unknown[] | null
  web_answer?: WebAnswer
  created_at: string
}

export type ConversationPatch = {
  title?: string
  is_pinned?: boolean
  diverse_answers?: boolean
  web_search_enabled?: boolean
}

export type ApiErrorKind = 'validation' | 'not-found' | 'server' | 'request'

export class QuestionAuthenticationError extends Error {
  constructor() {
    super('Authentication required')
    this.name = 'QuestionAuthenticationError'
  }
}

export class ApiRequestError extends Error {
  readonly status: number
  readonly kind: ApiErrorKind

  constructor(message: string, status: number, kind: ApiErrorKind) {
    super(message)
    this.name = 'ApiRequestError'
    this.status = status
    this.kind = kind
  }
}

export class ApiNetworkError extends Error {
  constructor() {
    super('Network request failed')
    this.name = 'ApiNetworkError'
  }
}

async function readErrorMessage(response: Response) {
  try {
    const body: unknown = await response.json()
    if (
      typeof body === 'object' &&
      body !== null &&
      'detail' in body &&
      typeof body.detail === 'string'
    ) {
      return body.detail
    }
  } catch {
    // Fall through to the status-based message.
  }
  return 'Request failed'
}

function requireAccessToken(accessToken: string | undefined) {
  const token = accessToken?.trim()
  if (!token) throw new QuestionAuthenticationError()
  return token
}

export async function authorizedRequest(
  path: string,
  accessToken: string | undefined,
  init: RequestInit = {},
) {
  const token = requireAccessToken(accessToken)
  let response: Response

  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      headers: {
        ...(init.body === undefined || init.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
        ...init.headers,
        Authorization: `Bearer ${token}`,
      },
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiNetworkError()
  }

  if (response.status === 401) throw new QuestionAuthenticationError()
  if (!response.ok) {
    const kind: ApiErrorKind = response.status === 400 || response.status === 422
      ? 'validation'
      : response.status === 404
        ? 'not-found'
        : response.status >= 500
          ? 'server'
          : 'request'
    throw new ApiRequestError(await readErrorMessage(response), response.status, kind)
  }

  return response
}

export async function uploadDocument(file: File, accessToken?: string): Promise<DocumentUploadResponse> {
  const formData = new FormData()
  formData.append('file', file)

  const response = await authorizedRequest('/documents', accessToken, {
    method: 'POST',
    body: formData,
  })
  return response.json() as Promise<DocumentUploadResponse>
}

export async function listConversations(
  accessToken: string | undefined,
  signal?: AbortSignal,
): Promise<ConversationApiItem[]> {
  const response = await authorizedRequest('/conversations', accessToken, { signal })
  return response.json() as Promise<ConversationApiItem[]>
}

export async function getConversationMessages(
  accessToken: string | undefined,
  conversationId: string,
  signal?: AbortSignal,
): Promise<{ messages: ConversationMessageApiItem[]; readVersion?: number }> {
  const response = await authorizedRequest(
    `/conversations/${encodeURIComponent(conversationId)}/messages`,
    accessToken,
    { signal },
  )
  const header = response.headers.get('X-Conversation-Read-Version')
  const version = header === null ? undefined : Number(header)
  return {
    messages: await response.json() as ConversationMessageApiItem[],
    readVersion: version !== undefined && Number.isSafeInteger(version) && version >= 0 ? version : undefined,
  }
}

export async function updateConversationReadState(
  accessToken: string | undefined,
  conversationId: string,
  change: ConversationReadChange,
): Promise<ConversationReadState> {
  const response = await authorizedRequest(
    `/conversations/${encodeURIComponent(conversationId)}/read-state`,
    accessToken,
    { method: 'PATCH', body: JSON.stringify(change) },
  )
  return response.json() as Promise<ConversationReadState>
}

export async function updateConversation(
  accessToken: string | undefined,
  conversationId: string,
  patch: ConversationPatch,
): Promise<ConversationApiItem> {
  const response = await authorizedRequest(
    `/conversations/${encodeURIComponent(conversationId)}`,
    accessToken,
    { method: 'PATCH', body: JSON.stringify(patch) },
  )
  return response.json() as Promise<ConversationApiItem>
}

export async function deleteConversation(
  accessToken: string | undefined,
  conversationId: string,
): Promise<void> {
  await authorizedRequest(
    `/conversations/${encodeURIComponent(conversationId)}`,
    accessToken,
    { method: 'DELETE' },
  )
}

export async function askQuestion(
  question: string,
  accessToken: string | undefined,
  topK = 5,
  conversationId?: string,
): Promise<QuestionResponse> {
  const body: { question: string; top_k: number; conversation_id?: string } = {
    question,
    top_k: topK,
  }
  if (conversationId) body.conversation_id = conversationId

  const response = await authorizedRequest('/questions', accessToken, {
    method: 'POST',
    body: JSON.stringify(body),
  })
  return response.json() as Promise<QuestionResponse>
}

export type QuestionStage = 'query' | 'retrieval' | 'generation' | 'web_search' | 'validation'

function readQuestionResult(value: unknown): QuestionResponse {
  const result = value as QuestionResponse | null
  if (!result || typeof result.answer !== 'string' || typeof result.conversation_id !== 'string' || !Array.isArray(result.sources)) {
    throw new ApiNetworkError()
  }
  return result
}

export async function stopQuestion(accessToken: string | undefined, requestId: string, signal: AbortSignal) {
  const response = await authorizedRequest(`/questions/${encodeURIComponent(requestId)}/stop`, accessToken, { method: 'POST', signal })
  return readQuestionResult(await response.json())
}

export async function getOriginalSourceFile(
  accessToken: string | undefined,
  versionId: string,
  signal?: AbortSignal,
): Promise<Blob> {
  const response = await authorizedRequest(`/source-files/${encodeURIComponent(versionId)}`, accessToken, { signal })
  return response.blob()
}

export async function askQuestionWithProgress(
  question: string, accessToken: string | undefined, requestId: string,
  conversationId: string | undefined, signal: AbortSignal,
  onProgress: (stage: QuestionStage) => void,
  diverseAnswers: boolean,
  webSearchEnabled: boolean,
  onPartial: (partial: PartialAnswer) => void,
): Promise<QuestionResponse> {
  const response = await authorizedRequest('/questions/stream', accessToken, {
    method: 'POST', signal, headers: { Accept: 'text/event-stream' },
    body: JSON.stringify({
      question, top_k: 5, request_id: requestId, diverse_answers: diverseAnswers,
      web_search_enabled: webSearchEnabled,
      ...(conversationId ? { conversation_id: conversationId } : {}),
    }),
  })
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream')) throw new ApiNetworkError()
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let pending = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) throw new ApiNetworkError()
      pending += decoder.decode(value, { stream: true })
      let boundary: RegExpExecArray | null
      while ((boundary = /\r?\n\r?\n/.exec(pending))) {
        const frame = pending.slice(0, boundary.index)
        pending = pending.slice(boundary.index + boundary[0].length)
        const lines = frame.split(/\r?\n/)
        const event = lines.find(line => line.startsWith('event:'))?.slice(6).trim()
        const payload = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n')
        if (!payload) continue
        const data = JSON.parse(payload) as Record<string, unknown>
        if (data.request_id !== requestId) throw new ApiNetworkError()
        if (event === 'partial') {
          if (typeof data.answer !== 'string') throw new ApiNetworkError()
          onPartial({
            answer: data.answer,
            retrieved_sources: Array.isArray(data.retrieved_sources) ? data.retrieved_sources : [],
            retrieved_web_sources: Array.isArray(data.retrieved_web_sources) ? data.retrieved_web_sources : [],
          })
        }
        if (event === 'progress' && ['query', 'retrieval', 'generation', 'web_search', 'validation'].includes(String(data.stage))) onProgress(data.stage as QuestionStage)
        if (event === 'error') {
          const status = Number(data.status)
          if (status === 401) throw new QuestionAuthenticationError()
          throw new ApiRequestError(typeof data.detail === 'string' ? data.detail : 'Request failed', status, status === 404 ? 'not-found' : status >= 500 ? 'server' : 'request')
        }
        if (event === 'result') return readQuestionResult(data.response)
      }
    }
  } finally { await reader.cancel().catch(() => {}); reader.releaseLock() }
}
