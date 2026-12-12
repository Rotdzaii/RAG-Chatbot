import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  ApiNetworkError,
  ApiRequestError,
  QuestionAuthenticationError,
  askQuestionWithProgress,
  stopQuestion,
  type ConversationReadChange,
  type QuestionResponse,
  deleteConversation as deleteConversationRequest,
  getConversationMessages,
  listConversations,
  updateConversation,
  updateConversationReadState,
} from './api'
import './App.css'
import vluLogo from './assets/vlu-logo.svg'
import { useAuth } from './auth/useAuth'
import { ChatComposer } from './chat/ChatComposer'
import { ChatHistorySidebar } from './chat/ChatHistorySidebar'
import { ChatTranscript } from './chat/ChatTranscript'
import { ConversationDialog, CurrentConversationToolbar } from './chat/CurrentConversationToolbar'
import { MobileHistoryDrawer } from './chat/MobileHistoryDrawer'
import { ReferenceSourcesPanel } from './chat/ReferenceSourcesPanel'
import { ShareConversationModal } from './chat/ShareConversationModal'
import { SuggestedQuestions } from './chat/SuggestedQuestions'
import { ConversationSearchDialog } from './chat/ConversationSearchDialog'
import { SidebarIcon } from './chat/SidebarIcon'
import {
  applyConversationMetadata,
  createConversation,
  mergeConversationList,
  createConversationTitle,
  latestReadState,
} from './chat/conversationUtils'
import { mapMessagesToTurns } from './chat/messageMapping'
import {
  consumePendingQuestion,
  finishPendingQuestionConsumption,
} from './chat/pendingQuestion'
import type {
  ChatTurn,
  Conversation,
  ConversationActionState,
  ConversationHistoryAction,
  PendingRequest,
  PendingTurn,
} from './chat/types'

const SESSION_EXPIRED_MESSAGE =
  'Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại để tiếp tục.'
const DEFAULT_REQUEST_ERROR = 'Không thể gửi câu hỏi lúc này. Vui lòng thử lại sau.'
const HISTORY_LOAD_ERROR = 'Không thể tải lịch sử trò chuyện. Vui lòng thử lại.'

type ReadReceipt = {
  conversationId: string
  serverId: string
  action: 'opened' | 'visible_reply'
  version: number
}

type HistoryDialog = {
  kind: 'rename' | 'delete' | 'share'
  conversationId: string
}

function hasValidAccessToken(session: ReturnType<typeof useAuth>['session']) {
  return Boolean(
    session?.access_token &&
      (!session.expires_at || session.expires_at * 1000 > Date.now()),
  )
}

function isAbortError(error: unknown) {
  return error instanceof DOMException && error.name === 'AbortError'
}

function friendlyError(error: unknown, fallback: string) {
  if (error instanceof QuestionAuthenticationError) return SESSION_EXPIRED_MESSAGE
  if (error instanceof ApiNetworkError) {
    return 'Không thể kết nối đến máy chủ. Vui lòng kiểm tra kết nối và thử lại.'
  }
  if (error instanceof ApiRequestError) {
    if (error.kind === 'not-found') {
      return 'Cuộc trò chuyện không còn tồn tại hoặc bạn không có quyền truy cập.'
    }
    if (error.kind === 'validation') return error.message
    if (error.kind === 'server') {
      switch (error.message) {
        case 'AI service rate_limit': return 'Dịch vụ AI đang giới hạn tần suất. Vui lòng chờ rồi thử lại.'
        case 'AI service budget': return 'Dịch vụ AI tạm thời vượt hạn mức. Vui lòng báo quản trị viên nếu lỗi tiếp diễn.'
        case 'AI service credentials':
        case 'AI service forbidden': return 'Dịch vụ AI từ chối truy cập. Vui lòng báo quản trị viên.'
        case 'AI service timeout': return 'Dịch vụ AI phản hồi quá chậm. Vui lòng thử lại sau.'
      }
    }
  }
  return fallback
}

function App() {
  const { session } = useAuth()
  const [conversations, setConversations] = useState<Conversation[]>(() => [
    createConversation('workspace-0', consumePendingQuestion()),
  ])
  const [activeId, setActiveId] = useState('workspace-0')
  const [revealingTurn, setRevealingTurn] = useState<{ conversationId: string; turnId: string } | null>(null)
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [searchOpen, setSearchOpen] = useState(false)
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false)
  const [referencePanelOpen, setReferencePanelOpen] = useState(false)
  const [historyLoading, setHistoryLoading] = useState(true)
  const [historyError, setHistoryError] = useState<string>()
  const [actionState, setActionState] = useState<ConversationActionState | null>(null)
  const [actionErrors, setActionErrors] = useState<Record<string, string>>({})
  const [savingWebSearch, setSavingWebSearch] = useState<string | null>(null)
  const [readReceipt, setReadReceipt] = useState<ReadReceipt | null>(null)
  const [historyDialog, setHistoryDialog] = useState<HistoryDialog | null>(null)
  const processedReceipt = useRef<ReadReceipt | null>(null)
  const historyDialogTrigger = useRef<HTMLElement | null>(null)

  const mountedRef = useRef(false)
  const conversationsRef = useRef(conversations)
  const activeIdRef = useRef(activeId)
  const requestsRef = useRef(new Map<string, PendingRequest>())
  const savingWebSearchRef = useRef<string | null>(null)
  const historyVersionRef = useRef(0)
  const historyRefreshPending = useRef(false)
  const messageVersionsRef = useRef(new Map<string, number>())
  const nextWorkspaceId = useRef(1)
  const nextTurnId = useRef(1)
  const transcriptRef = useRef<HTMLDivElement>(null)
  const followTranscript = useRef(true)
  const preserveComposerFocus = useRef(false)
  const composerInputRef = useRef<HTMLTextAreaElement>(null)
  const mobileHistoryTriggerRef = useRef<HTMLButtonElement>(null)
  const referencePanelTriggerRef = useRef<HTMLButtonElement>(null)
  conversationsRef.current = conversations
  activeIdRef.current = activeId

  const accessToken = hasValidAccessToken(session) ? session?.access_token : undefined
  const activeConversation = useMemo(
    () => conversations.find((item) => item.id === activeId) ?? conversations[0],
    [activeId, conversations],
  )
  const listedConversations = useMemo(
    () => conversations
      .filter(item => item.serverId || item.turns.some(turn => turn.status === 'pending'))
      .map(item => (
        readReceipt?.action === 'visible_reply' && item.id === activeId && item.id === readReceipt.conversationId
        && item.readState.read_status === 'reply' && item.readState.read_version === readReceipt.version
          ? { ...item, readState: { ...item.readState, read_status: 'read' as const } }
          : item
      )),
    [activeId, conversations, readReceipt],
  )

  const fetchHistory = useCallback(
    async (signal?: AbortSignal, showLoading = true) => {
      const version = ++historyVersionRef.current
      if (!accessToken) {
        if (mountedRef.current) {
          setHistoryLoading(false)
          setHistoryError(SESSION_EXPIRED_MESSAGE)
        }
        return
      }
      if (showLoading) setHistoryLoading(true)
      setHistoryError(undefined)
      try {
        const items = await listConversations(accessToken, signal)
        if (!mountedRef.current || historyVersionRef.current !== version) return
        setConversations((current) => mergeConversationList(current, items))
      } catch (error) {
        if (
          isAbortError(error) ||
          !mountedRef.current ||
          historyVersionRef.current !== version
        ) return
        setHistoryError(friendlyError(error, HISTORY_LOAD_ERROR))
      } finally {
        if (mountedRef.current && historyVersionRef.current === version) {
          setHistoryLoading(false)
        }
      }
    },
    [accessToken],
  )

  useEffect(() => {
    const requests = requestsRef.current
    mountedRef.current = true
    finishPendingQuestionConsumption()
    return () => {
      mountedRef.current = false
      for (const request of requests.values()) request.controller.abort()
    }
  }, [])

  useLayoutEffect(() => {
    if (preserveComposerFocus.current) {
      preserveComposerFocus.current = false
      if (document.activeElement === document.body) composerInputRef.current?.focus({ preventScroll: true })
    }
  }, [activeConversation?.turns.length])

  useEffect(() => {
    if (transcriptRef.current && followTranscript.current) {
      transcriptRef.current.scrollTop = transcriptRef.current.scrollHeight
    }
  }, [activeId, activeConversation?.turns])

  useEffect(() => {
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
    const clear = () => { if (motion.matches) setRevealingTurn(null) }
    motion.addEventListener('change', clear)
    return () => motion.removeEventListener('change', clear)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    // Avoid the duplicate development request caused by StrictMode's first probe.
    const timer = window.setTimeout(() => void fetchHistory(controller.signal), 0)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [fetchHistory])

  const changeReadState = useCallback(async (
    conversationId: string,
    serverId: string,
    change: ConversationReadChange,
  ) => {
    const updated = await updateConversationReadState(accessToken, serverId, change)
    if (!mountedRef.current) return
    setConversations((current) => current.map((item) => {
      if (item.id !== conversationId || item.serverId !== serverId) return item
      const readState = latestReadState(item.readState, updated)
      const sameVisibleReply = item.visibleReadVersion === item.readState.read_version
        && updated.read_version === item.readState.read_version + 1
        && (change.action === 'read' || change.action === 'unread' || updated.read_status === 'read')
      return {
        ...item,
        readState,
        visibleReadVersion: sameVisibleReply ? updated.read_version : item.visibleReadVersion,
      }
    }))
  }, [accessToken])

  useEffect(() => {
    if (!readReceipt || processedReceipt.current === readReceipt) return
    processedReceipt.current = readReceipt
    const canAcknowledge = readReceipt.conversationId === activeId
      && activeConversation?.messagesStatus === 'loaded' && activeConversation.turns.length > 0
      && document.visibilityState === 'visible'
      && (readReceipt.action === 'opened' || followTranscript.current)
    const acknowledgement = canAcknowledge
      ? changeReadState(readReceipt.conversationId, readReceipt.serverId, {
        action: readReceipt.action,
        version: readReceipt.version,
      })
      : Promise.resolve()
    void acknowledgement.catch(() => {
      // The server still holds the unread marker. Opening history again can retry safely.
    }).finally(() => {
      setReadReceipt(current => current === readReceipt ? null : current)
    })
  }, [activeConversation, activeId, changeReadState, readReceipt])

  const loadMessages = useCallback(
    async (conversationId: string, opened = false) => {
      const conversation = conversationsRef.current.find((item) => item.id === conversationId)
      if (!conversation?.serverId) return false
      if (!accessToken) {
        setConversations((current) => current.map((item) =>
          item.id === conversationId
            ? { ...item, messagesStatus: 'error', messagesError: SESSION_EXPIRED_MESSAGE }
            : item,
        ))
        return false
      }

      const version = (messageVersionsRef.current.get(conversationId) ?? 0) + 1
      messageVersionsRef.current.set(conversationId, version)
      const serverId = conversation.serverId
      setConversations((current) => current.map((item) =>
        item.id === conversationId
          ? { ...item, messagesStatus: 'loading', messagesError: undefined }
          : item,
      ))

      try {
        const { messages, readVersion } = await getConversationMessages(accessToken, serverId)
        if (!mountedRef.current || messageVersionsRef.current.get(conversationId) !== version) return false
        const turns = mapMessagesToTurns(messages)
        setConversations((current) => current.map((item) =>
          item.id === conversationId && item.serverId === serverId
            ? { ...item, turns, visibleReadVersion: readVersion, messagesStatus: 'loaded', messagesError: undefined }
            : item,
        ))
        if (opened && activeIdRef.current === conversationId && readVersion !== undefined && turns.length) {
          setReadReceipt({ conversationId, serverId, action: 'opened', version: readVersion })
        }
        return true
      } catch (error) {
        if (!mountedRef.current || messageVersionsRef.current.get(conversationId) !== version) return false
        setConversations((current) => current.map((item) =>
          item.id === conversationId && item.serverId === serverId
            ? {
                ...item,
                messagesStatus: 'error',
                messagesError: friendlyError(
                  error,
                  'Không thể tải nội dung cuộc trò chuyện. Vui lòng thử lại.',
                ),
              }
            : item,
        ))
        return false
      }
    },
    [accessToken],
  )

  const createNew = useCallback(() => {
    setRevealingTurn(null)
    followTranscript.current = true
    const id = `workspace-${nextWorkspaceId.current++}`
    setConversations((current) => [
      createConversation(id),
      ...current.filter((item) =>
        item.serverId !== null || requestsRef.current.has(item.id),
      ),
    ])
    setActiveId(id)
    setMobileDrawerOpen(false)
    setReferencePanelOpen(false)
  }, [])

  const closeMobileDrawer = useCallback(() => {
    setMobileDrawerOpen(false)
    window.requestAnimationFrame(() => mobileHistoryTriggerRef.current?.focus())
  }, [])

  const closeReferencePanel = useCallback(() => {
    setReferencePanelOpen(false)
    window.requestAnimationFrame(() => referencePanelTriggerRef.current?.focus())
  }, [])

  const selectConversation = useCallback((conversationId: string) => {
    const conversation = conversationsRef.current.find((item) => item.id === conversationId)
    if (!conversation) return
    setRevealingTurn(null)
    followTranscript.current = true
    setActiveId(conversationId)
    setMobileDrawerOpen(false)
    setReferencePanelOpen(false)
    const serverId = conversation.serverId
    if (!serverId) return
    const isUnread = conversation.readState.read_status !== 'read'
    if (conversation.messagesStatus !== 'loaded'
        || (isUnread && !requestsRef.current.has(conversationId))) {
      void loadMessages(conversationId, isUnread)
    } else if (isUnread && conversation.visibleReadVersion === conversation.readState.read_version) {
      setReadReceipt({ conversationId, serverId, action: 'opened', version: conversation.visibleReadVersion })
    }
  }, [loadMessages])

  const updateDraft = useCallback((conversationId: string, draft: string) => {
    setConversations((current) => current.map((item) =>
      item.id === conversationId ? { ...item, draft } : item,
    ))
  }, [])

  const appendTranscript = useCallback((conversationId: string, transcript: string) => {
    if (activeIdRef.current !== conversationId) return
    setConversations((current) => current.map((item) => {
      if (item.id !== conversationId) return item
      return {
        ...item,
        draft: `${item.draft}${item.draft.trim() ? ' ' : ''}${transcript.trim()}`,
      }
    }))
  }, [])

  const sendQuestion = useCallback(async (
    conversationId: string,
    text: string,
    retryTurnId?: string,
  ) => {
    const question = text.trim()
    if (!question || requestsRef.current.has(conversationId) || savingWebSearchRef.current === conversationId) return
    const origin = conversationsRef.current.find((item) => item.id === conversationId)
    if (!origin || origin.messagesStatus === 'loading') return
    preserveComposerFocus.current = !origin.turns.length && document.activeElement === composerInputRef.current

    const turnId = retryTurnId ?? `turn-${nextTurnId.current++}`
    const previous = retryTurnId ? origin.turns.find(turn => turn.id === retryTurnId) : undefined
    const requestId = previous?.requestId ?? crypto.randomUUID()
    const requestConversationId = previous?.requestId ? previous.requestConversationId : origin.serverId ?? undefined
    const diverseAnswers = previous?.diverseAnswers ?? origin.diverseAnswers
    const webSearchEnabled = previous?.webSearchEnabled ?? origin.webSearchEnabled
    const request: PendingRequest = {
      controller: new AbortController(),
      stop: requestStop,
      createsConversation: !requestConversationId,
    }
    requestsRef.current.set(conversationId, request)
    let registered = false
    let stopRequested = false
    let stopInFlight: Promise<void> | undefined
    const pendingTurn: ChatTurn = {
      id: turnId, question, status: 'pending', stage: 'sending', requestId, requestConversationId,
      diverseAnswers, webSearchEnabled,
    }
    setConversations(current => current.map(item => {
      if (item.id !== conversationId) return item
      return {
        ...item,
        draft: '',
        title: item.titleKind === 'default' ? createConversationTitle(question) : item.title,
        titleKind: item.titleKind === 'default' ? 'generated' : item.titleKind,
        turns: retryTurnId
          ? item.turns.map(turn => turn.id === retryTurnId ? pendingTurn : turn)
          : [...item.turns, pendingTurn],
      }
    }))

    function isCurrent() {
      return mountedRef.current && requestsRef.current.get(conversationId) === request
    }

    function updatePending(change: Partial<PendingTurn>) {
      if (!isCurrent()) return
      setConversations(current => current.map(item => item.id !== conversationId ? item : {
        ...item, turns: item.turns.map(turn => turn.id === turnId && turn.status === 'pending' ? { ...turn, ...change } : turn),
      }))
    }

    function refreshNewConversationHistory() {
      if (!historyRefreshPending.current ||
        [...requestsRef.current.values()].some(pending => pending.createsConversation)) return

      historyRefreshPending.current = false
      void fetchHistory(undefined, false)
    }

    function finish(response: QuestionResponse) {
      if (!isCurrent()) return
      requestsRef.current.delete(conversationId)
      if (response.status !== 'stopped' && activeIdRef.current === conversationId && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        setRevealingTurn({ conversationId, turnId })
      }
      const completedAt = Date.now()
      if (response.read_state?.read_status === 'reply'
          && activeIdRef.current === conversationId && document.visibilityState === 'visible'
          && followTranscript.current) {
        setReadReceipt({
          conversationId, serverId: response.conversation_id, action: 'visible_reply',
          version: response.read_state.read_version,
        })
      }
      setConversations(current => current.map(item => item.id !== conversationId ? item : {
        ...item,
        serverId: response.conversation_id,
        readState: latestReadState(item.readState, response.read_state),
        visibleReadVersion: response.read_state?.read_version ?? item.visibleReadVersion,
        messagesStatus: 'loaded',
        updatedAt: completedAt,
        turns: item.turns.map(turn => turn.id === turnId ? { ...turn, status: 'complete', response } : turn),
      }))
      // A new conversation may already be listed by the server before its SSE result arrives.
      // Reconcile after all new conversations have had a chance to learn their server IDs.
      if (request.createsConversation) historyRefreshPending.current = true
      refreshNewConversationHistory()
    }

    async function postStop() {
      try {
        const response = await stopQuestion(accessToken, requestId, request.controller.signal)
        finish(response)
        request.controller.abort()
      } catch (error) {
        if (isCurrent()) {
          stopRequested = false
          updatePending({ stopping: false, stopError: friendlyError(error, 'Không thể ngưng lượt trả lời. Vui lòng thử lại.') })
        }
      } finally {
        stopInFlight = undefined
      }
    }

    function requestStop() {
      if (stopRequested || !isCurrent()) return
      stopRequested = true
      updatePending({ stopping: true, stopError: undefined })
      if (registered) stopInFlight = postStop()
    }

    function onRegistered() {
      registered = true
      if (stopRequested && !stopInFlight && isCurrent()) stopInFlight = postStop()
    }

    try {
      const response = await askQuestionWithProgress(
        question, accessToken, requestId, requestConversationId, request.controller.signal,
        stage => {
          onRegistered()
          updatePending({ stage })
        },
        diverseAnswers, webSearchEnabled,
        partial => {
          onRegistered()
          updatePending({ partial })
        },
      )
      finish(response)
    } catch (error) {
      // A successful stop may close the stream before its HTTP response reaches this tab.
      if (stopInFlight) await stopInFlight
      if (!isCurrent()) return
      requestsRef.current.delete(conversationId)
      const message = friendlyError(error, DEFAULT_REQUEST_ERROR)
      setConversations(current => current.map(item => item.id !== conversationId ? item : {
        ...item,
        turns: item.turns.map(turn => turn.id === turnId ? { ...turn, status: 'error', message } : turn),
      }))
      refreshNewConversationHistory()
    }
  }, [accessToken, fetchHistory])

  const clearActionError = useCallback((conversationId: string) => {
    setActionErrors((current) => {
      const next = { ...current }
      delete next[conversationId]
      return next
    })
  }, [])

  const changeWebSearch = useCallback(async (conversationId: string, enabled: boolean) => {
    const conversation = conversationsRef.current.find(item => item.id === conversationId)
    if (!conversation || savingWebSearchRef.current || requestsRef.current.has(conversationId)) return
    clearActionError(conversationId)
    if (!conversation.serverId) {
      setConversations(current => current.map(item =>
        item.id === conversationId ? { ...item, webSearchEnabled: enabled } : item,
      ))
      return
    }
    savingWebSearchRef.current = conversationId
    setSavingWebSearch(conversationId)
    try {
      const updated = await updateConversation(accessToken, conversation.serverId, { web_search_enabled: enabled })
      if (!mountedRef.current) return
      setConversations(current => current.map(item =>
        item.id === conversationId ? applyConversationMetadata(item, updated) : item,
      ))
      void fetchHistory(undefined, false)
    } catch (error) {
      if (mountedRef.current) setActionErrors(current => ({
        ...current,
        [conversationId]: friendlyError(error, 'Không thể lưu tùy chọn Mở rộng tìm kiếm. Vui lòng thử lại.'),
      }))
    } finally {
      savingWebSearchRef.current = null
      if (mountedRef.current) setSavingWebSearch(null)
    }
  }, [accessToken, clearActionError, fetchHistory])

  const renameConversation = useCallback(async (conversationId: string, title: string) => {
    const conversation = conversationsRef.current.find((item) => item.id === conversationId)
    const trimmed = title.trim()
    if (!conversation?.serverId || !trimmed || trimmed.length > 200) return false
    if (!accessToken) {
      setActionErrors((current) => ({ ...current, [conversationId]: SESSION_EXPIRED_MESSAGE }))
      return false
    }
    setActionState({ conversationId, kind: 'rename' })
    clearActionError(conversationId)
    try {
      const updated = await updateConversation(accessToken, conversation.serverId, { title: trimmed })
      if (!mountedRef.current) return false
      setConversations((current) => current.map((item) =>
        item.id === conversationId ? applyConversationMetadata(item, updated) : item,
      ))
      return true
    } catch (error) {
      if (mountedRef.current) setActionErrors((current) => ({
        ...current,
        [conversationId]: friendlyError(error, 'Không thể đổi tên cuộc trò chuyện. Vui lòng thử lại.'),
      }))
      return false
    } finally {
      if (mountedRef.current) setActionState(null)
    }
  }, [accessToken, clearActionError])

  const togglePin = useCallback(async (conversationId: string) => {
    const conversation = conversationsRef.current.find((item) => item.id === conversationId)
    if (!conversation?.serverId || !accessToken) {
      if (!accessToken) setActionErrors((current) => ({
        ...current,
        [conversationId]: SESSION_EXPIRED_MESSAGE,
      }))
      return false
    }
    setActionState({ conversationId, kind: 'pin' })
    clearActionError(conversationId)
    try {
      const updated = await updateConversation(accessToken, conversation.serverId, {
        is_pinned: !conversation.isPinned,
      })
      if (!mountedRef.current) return false
      setConversations((current) => current.map((item) =>
        item.id === conversationId ? applyConversationMetadata(item, updated) : item,
      ))
      return true
    } catch (error) {
      if (mountedRef.current) setActionErrors((current) => ({
        ...current,
        [conversationId]: friendlyError(error, 'Không thể cập nhật trạng thái ghim. Vui lòng thử lại.'),
      }))
      return false
    } finally {
      if (mountedRef.current) setActionState(null)
    }
  }, [accessToken, clearActionError])

  const deleteConversation = useCallback(async (conversationId: string) => {
    const conversation = conversationsRef.current.find((item) => item.id === conversationId)
    if (!conversation?.serverId || requestsRef.current.has(conversationId)) return false
    if (!accessToken) {
      setActionErrors((current) => ({ ...current, [conversationId]: SESSION_EXPIRED_MESSAGE }))
      return false
    }
    setActionState({ conversationId, kind: 'delete' })
    clearActionError(conversationId)
    try {
      await deleteConversationRequest(accessToken, conversation.serverId)
      if (!mountedRef.current) return false
      if (activeIdRef.current === conversationId) {
        const workspaceId = `workspace-${nextWorkspaceId.current++}`
        setConversations((current) => [
          createConversation(workspaceId),
          ...current.filter((item) => item.id !== conversationId),
        ])
        setActiveId(workspaceId)
        setReferencePanelOpen(false)
      } else {
        setConversations((current) => current.filter((item) => item.id !== conversationId))
      }
      return true
    } catch (error) {
      if (mountedRef.current) setActionErrors((current) => ({
        ...current,
        [conversationId]: friendlyError(error, 'Không thể xóa cuộc trò chuyện. Vui lòng thử lại.'),
      }))
      return false
    } finally {
      if (mountedRef.current) setActionState(null)
    }
  }, [accessToken, clearActionError])

  const closeHistoryDialog = useCallback(() => {
    setHistoryDialog(null)
    window.requestAnimationFrame(() => {
      const trigger = historyDialogTrigger.current
      if (trigger?.isConnected) trigger.focus({ preventScroll: true })
      else composerInputRef.current?.focus({ preventScroll: true })
    })
  }, [])

  const onHistoryAction = async (action: ConversationHistoryAction, conversationId: string, trigger: HTMLElement) => {
    const conversation = conversationsRef.current.find(item => item.id === conversationId)
    if (!conversation?.serverId || actionState) return
    clearActionError(conversationId)
    if (action === 'pin') {
      await togglePin(conversationId)
      return
    }
    if (action === 'read' || action === 'unread') {
      setActionState({ conversationId, kind: 'read' })
      try {
        await changeReadState(conversationId, conversation.serverId, { action })
      } catch (error) {
        if (mountedRef.current) setActionErrors(current => ({
          ...current,
          [conversationId]: friendlyError(error, 'Không thể lưu trạng thái đọc. Vui lòng thử lại.'),
        }))
      } finally {
        if (mountedRef.current) setActionState(null)
      }
      return
    }

    historyDialogTrigger.current = trigger
    if (action === 'share' && conversation.messagesStatus !== 'loaded') {
      setActionState({ conversationId, kind: 'share' })
      const loaded = await loadMessages(conversationId)
      if (!mountedRef.current) return
      setActionState(null)
      if (!loaded) {
        setActionErrors(current => ({ ...current, [conversationId]: 'Không tải được nội dung để chia sẻ. Vui lòng thử lại.' }))
        return
      }
    }
    setHistoryDialog({ kind: action, conversationId })
  }
  const historyActions = { onAction: onHistoryAction, actionErrors, isBusy: Boolean(actionState || savingWebSearch) }
  const historyDialogConversation = historyDialog
    ? conversations.find(item => item.id === historyDialog.conversationId)
    : undefined

  const retryTurn = useCallback((conversationId: string, turnId: string) => {
    const turn = conversationsRef.current
      .find((item) => item.id === conversationId)
      ?.turns.find((item) => item.id === turnId)
    if (turn) void sendQuestion(conversationId, turn.question, turnId)
  }, [sendQuestion])

  const submitActive = useCallback((question: string) => {
    if (activeConversation) void sendQuestion(activeConversation.id, question)
  }, [activeConversation, sendQuestion])

  const pendingTurn = activeConversation?.turns.find(turn => turn.status === 'pending')
  const requestPending = Boolean(pendingTurn)
  const hasMessages = Boolean(activeConversation?.turns.length)
  const chatSettings = {
    webSearchEnabled: activeConversation?.webSearchEnabled ?? false,
    disabled: !activeConversation || requestPending || Boolean(savingWebSearch || actionState),
    onWebSearchChange: (enabled: boolean) => {
      if (activeConversation) void changeWebSearch(activeConversation.id, enabled)
    },
  }

  function renderComposer(helperText?: string | null, describedBy?: string) {
    if (!activeConversation) return null
    return (
      <ChatComposer
        draft={activeConversation.draft}
        conversationId={activeConversation.id}
        isPending={requestPending}
        stopping={pendingTurn?.stopping}
        onStop={() => requestsRef.current.get(activeConversation.id)?.stop()}
        inputRef={composerInputRef}
        onDraftChange={(draft) => updateDraft(activeConversation.id, draft)}
        onSubmit={() => submitActive(activeConversation.draft)}
        onSpeechTranscript={appendTranscript}
        submitDisabled={savingWebSearch === activeConversation.id}
        helperText={helperText}
        describedBy={describedBy}
      />
    )
  }

  return (
    <div className={hasMessages ? 'app-shell app-shell--history app-shell--chat' : 'app-shell app-shell--history'} lang="vi">
      <ChatHistorySidebar
        conversations={listedConversations}
        activeConversationId={activeConversation?.id ?? null}
        isHistoryLoading={historyLoading}
        historyError={historyError}
        isCollapsed={sidebarCollapsed}
        chatSettings={chatSettings}
        onToggleCollapsed={() => setSidebarCollapsed((current) => !current)}
        onSearch={() => setSearchOpen(true)}
        onCreate={createNew}
        onRetryHistory={() => void fetchHistory()}
        onSelect={selectConversation}
        actions={historyActions}
      />

      <div className="chat-main">
        <header className="mobile-chat-header">
          <div className="mobile-chat-header__leading">
            <button
              ref={mobileHistoryTriggerRef}
              className="mobile-history-trigger"
              type="button"
              aria-label="Mở lịch sử trò chuyện"
              aria-expanded={mobileDrawerOpen}
              aria-controls="mobile-history-drawer"
              onClick={() => setMobileDrawerOpen(true)}
            >
              <SidebarIcon />
            </button>
            <a className="mobile-chat-header__brand" href="#conversation" aria-label="Đại học Văn Lang, về cuộc trò chuyện">
              <img src={vluLogo} alt="Đại học Văn Lang" width={116} height={36} />
            </a>
          </div>

          {activeConversation && (
            <CurrentConversationToolbar
              conversation={activeConversation}
              isRequestPending={requestPending}
              isActionPending={Boolean(actionState || savingWebSearch)}
              actionError={actionErrors[activeConversation.id]}
              isReferencePanelOpen={referencePanelOpen}
              referencePanelTriggerRef={referencePanelTriggerRef}
              onToggleReferencePanel={() => setReferencePanelOpen((current) => !current)}
              onRename={renameConversation}
              onTogglePin={togglePin}
              onDelete={deleteConversation}
            />
          )}
        </header>

        <div className="chat-content-layout">
          <div className="conversation-stage">
            <main
              className={activeConversation ? (hasMessages ? 'conversation conversation--active' : 'conversation conversation--empty') : 'conversation conversation--none'}
              id="conversation"
              aria-labelledby={activeConversation ? (hasMessages ? 'conversation-heading' : 'welcome-heading') : 'no-conversation-heading'}
            >
              {!activeConversation ? (
                <section className="no-conversation">
                  <h1 id="no-conversation-heading">Chưa có cuộc trò chuyện</h1>
                  <button className="new-conversation-button" type="button" onClick={createNew}>Cuộc trò chuyện mới</button>
                </section>
              ) : activeConversation.messagesStatus === 'loading' ? (
                <section className="conversation-load-state" aria-live="polite">
                  <span className="conversation-load-spinner" aria-hidden="true" />
                  <p>Đang tải nội dung cuộc trò chuyện…</p>
                </section>
              ) : activeConversation.messagesStatus === 'error' ? (
                <section className="conversation-load-state conversation-load-state--error" role="alert">
                  <p>{activeConversation.messagesError}</p>
                  <button type="button" onClick={() => void loadMessages(
                    activeConversation.id, activeConversation.readState.read_status !== 'read',
                  )}>Thử lại</button>
                </section>
              ) : !hasMessages ? (
                <div className="empty-chat">
                  <section className="welcome">
                    <h1 id="welcome-heading">Bạn cần tìm thông tin gì tại Văn Lang?</h1>
                    <p>Đặt câu hỏi về chương trình đào tạo và thông tin học vụ.</p>
                  </section>
                  {renderComposer(null, 'empty-chat-helper')}
                  <SuggestedQuestions
                    onSelect={(question) => {
                      updateDraft(activeConversation.id, question)
                      window.requestAnimationFrame(() => composerInputRef.current?.focus())
                    }}
                  />
                  <p className="empty-chat__helper" id="empty-chat-helper">
                    Enter để gửi · Shift + Enter để xuống dòng. Nguồn tham chiếu sẽ hiển thị dưới câu trả lời.
                  </p>
                </div>
              ) : (
                <>
                  <ChatTranscript
                    key={activeConversation.id}
                    turns={activeConversation.turns}
                    isRequestPending={requestPending}
                    accessToken={accessToken}
                    containerRef={transcriptRef}
                    onScroll={() => {
                      const element = transcriptRef.current
                      if (element) followTranscript.current = element.scrollHeight - element.clientHeight - element.scrollTop < 64
                    }}
                    revealTurnId={revealingTurn?.conversationId === activeConversation.id ? revealingTurn.turnId : undefined}
                    onRevealEnd={() => setRevealingTurn(null)}
                    onRetry={(_question, turnId) => retryTurn(activeConversation.id, turnId)}
                  />
                  {renderComposer()}
                </>
              )}
            </main>
          </div>

          {activeConversation && (
            <ReferenceSourcesPanel
              key={activeConversation.id}
              conversation={activeConversation}
              isOpen={referencePanelOpen}
              onClose={closeReferencePanel}
              accessToken={accessToken}
            />
          )}
        </div>
      </div>

      <MobileHistoryDrawer
        isOpen={mobileDrawerOpen}
        chatSettings={chatSettings}
        conversations={listedConversations}
        activeConversationId={activeConversation?.id ?? null}
        isHistoryLoading={historyLoading}
        historyError={historyError}
        onClose={closeMobileDrawer}
        onSearch={() => setSearchOpen(true)}
        onCreate={createNew}
        onRetryHistory={() => void fetchHistory()}
        onSelect={selectConversation}
        actions={historyActions}
      />
      {historyDialog && historyDialogConversation && (historyDialog.kind === 'share' ? (
        <ShareConversationModal isOpen conversation={historyDialogConversation} onClose={closeHistoryDialog} />
      ) : (
        <ConversationDialog
          mode={historyDialog.kind}
          conversationTitle={historyDialogConversation.title}
          isPending={actionState?.conversationId === historyDialogConversation.id}
          errorMessage={actionErrors[historyDialogConversation.id]}
          onClose={closeHistoryDialog}
          onRename={title => renameConversation(historyDialogConversation.id, title)}
          onDelete={() => deleteConversation(historyDialogConversation.id)}
        />
      ))}
      {searchOpen && <ConversationSearchDialog
        conversations={listedConversations}
        isLoading={historyLoading}
        loadError={historyError}
        onRetry={() => void fetchHistory()}
        onClose={() => setSearchOpen(false)}
        onSelect={id => {
          selectConversation(id)
          setSearchOpen(false)
          if (mobileDrawerOpen) window.requestAnimationFrame(() => mobileHistoryTriggerRef.current?.focus())
        }}
      />}
    </div>
  )
}

export default App
