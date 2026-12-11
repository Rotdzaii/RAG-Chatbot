import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'

type RecognitionAlternative = {
  transcript: string
}

type RecognitionResult = {
  isFinal: boolean
  [index: number]: RecognitionAlternative
}

type RecognitionEvent = Event & {
  resultIndex: number
  results: {
    length: number
    [index: number]: RecognitionResult
  }
}

type RecognitionErrorEvent = Event & {
  error: string
}

type BrowserSpeechRecognition = {
  lang: string
  continuous: boolean
  interimResults: boolean
  onresult: ((event: RecognitionEvent) => void) | null
  onerror: ((event: RecognitionErrorEvent) => void) | null
  onaudiostart: (() => void) | null
  onaudioend: (() => void) | null
  onend: (() => void) | null
  start: () => void
  stop: () => void
  abort: () => void
}

type BrowserSpeechRecognitionConstructor = new () => BrowserSpeechRecognition

type SpeechRecognitionWindow = Window & {
  SpeechRecognition?: BrowserSpeechRecognitionConstructor
  webkitSpeechRecognition?: BrowserSpeechRecognitionConstructor
}

type SpeechState = 'idle' | 'listening' | 'transcribing'

type UseVietnameseSpeechRecognitionOptions = {
  conversationId: string
  disabled: boolean
  onFinalTranscript: (conversationId: string, transcript: string) => void
}

const UNSUPPORTED_MESSAGE = 'Trình duyệt này chưa hỗ trợ nhập bằng giọng nói.'
const PERMISSION_MESSAGE = 'Không thể truy cập micrô. Vui lòng kiểm tra quyền micrô.'
const NO_AUDIO_MESSAGE = 'Chưa nhận được âm thanh. Vui lòng thử lại.'
const RECOGNITION_ERROR_MESSAGE = 'Không thể nhận dạng giọng nói. Vui lòng thử lại.'
const TRANSCRIPTION_TIMEOUT_MS = 10_000

export function useVietnameseSpeechRecognition({
  conversationId,
  disabled,
  onFinalTranscript,
}: UseVietnameseSpeechRecognitionOptions) {
  const [state, setState] = useState<SpeechState>('idle')
  const [error, setError] = useState('')
  const [isCapturingAudio, setIsCapturingAudio] = useState(false)
  const recognition = useRef<BrowserSpeechRecognition | null>(null)
  const recognitionOrigin = useRef<string | null>(null)
  const transcriptionTimeout = useRef<number | undefined>(undefined)
  const currentConversationId = useRef(conversationId)
  const finalTranscriptHandler = useRef(onFinalTranscript)
  const isMounted = useRef(true)

  const releaseRecognition = useCallback(() => {
    const activeRecognition = recognition.current
    recognition.current = null
    recognitionOrigin.current = null
    window.clearTimeout(transcriptionTimeout.current)
    transcriptionTimeout.current = undefined
    if (isMounted.current) {
      setState('idle')
      setIsCapturingAudio(false)
    }
    return activeRecognition
  }, [])

  const cancelRecognition = useCallback(() => {
    releaseRecognition()?.abort()
    if (isMounted.current) setError('')
  }, [releaseRecognition])

  useLayoutEffect(() => {
    finalTranscriptHandler.current = onFinalTranscript
  }, [onFinalTranscript])

  useLayoutEffect(() => {
    currentConversationId.current = conversationId
    if (recognition.current && recognitionOrigin.current !== conversationId) {
      cancelRecognition()
    }
  }, [cancelRecognition, conversationId])

  useEffect(() => {
    if (disabled && recognition.current) cancelRecognition()
  }, [cancelRecognition, disabled])

  useEffect(() => {
    isMounted.current = true
    return () => {
      isMounted.current = false
      cancelRecognition()
    }
  }, [cancelRecognition])

  function beginTranscription(activeRecognition: BrowserSpeechRecognition) {
    if (recognition.current !== activeRecognition || transcriptionTimeout.current !== undefined) return

    setIsCapturingAudio(false)
    setState('transcribing')
    transcriptionTimeout.current = window.setTimeout(() => {
      releaseRecognition()?.abort()
      setError(RECOGNITION_ERROR_MESSAGE)
    }, TRANSCRIPTION_TIMEOUT_MS)
  }

  function startRecognition() {
    if (disabled || recognition.current) return

    const speechWindow = window as SpeechRecognitionWindow
    const RecognitionConstructor = speechWindow.SpeechRecognition ?? speechWindow.webkitSpeechRecognition
    if (!RecognitionConstructor) {
      setError(UNSUPPORTED_MESSAGE)
      return
    }

    const nextRecognition = new RecognitionConstructor()
    const originId = conversationId
    let hasTranscript = false
    nextRecognition.lang = 'vi-VN'
    nextRecognition.continuous = true
    nextRecognition.interimResults = true

    nextRecognition.onaudiostart = () => {
      if (recognition.current === nextRecognition && transcriptionTimeout.current === undefined) {
        setIsCapturingAudio(true)
      }
    }
    nextRecognition.onaudioend = () => beginTranscription(nextRecognition)

    nextRecognition.onresult = (event) => {
      if (
        recognition.current !== nextRecognition ||
        currentConversationId.current !== originId
      ) return

      let finalTranscript = ''
      for (let index = event.resultIndex; index < event.results.length; index += 1) {
        const result = event.results[index]
        if (result.isFinal) finalTranscript += result[0]?.transcript ?? ''
      }

      const normalizedTranscript = finalTranscript.trim()
      if (normalizedTranscript) {
        hasTranscript = true
        finalTranscriptHandler.current(originId, normalizedTranscript)
      }
    }

    nextRecognition.onerror = (event) => {
      if (recognition.current !== nextRecognition) return
      releaseRecognition()
      if (event.error === 'aborted') return
      if (event.error === 'no-speech') {
        if (!hasTranscript) setError(NO_AUDIO_MESSAGE)
        return
      }

      const permissionDenied = event.error === 'not-allowed' || event.error === 'service-not-allowed'
      setError(permissionDenied ? PERMISSION_MESSAGE : RECOGNITION_ERROR_MESSAGE)
    }

    nextRecognition.onend = () => {
      if (recognition.current !== nextRecognition) return
      releaseRecognition()
      if (!hasTranscript) setError(NO_AUDIO_MESSAGE)
    }

    recognition.current = nextRecognition
    recognitionOrigin.current = originId
    setError('')
    setState('listening')

    try {
      nextRecognition.start()
    } catch {
      releaseRecognition()
      setError(RECOGNITION_ERROR_MESSAGE)
    }
  }

  function stopRecognition() {
    const activeRecognition = recognition.current
    if (!activeRecognition || state !== 'listening') return

    beginTranscription(activeRecognition)
    try {
      activeRecognition.stop()
    } catch {
      releaseRecognition()?.abort()
      setError(RECOGNITION_ERROR_MESSAGE)
    }
  }

  function toggleRecognition() {
    if (state === 'listening') {
      stopRecognition()
    } else if (state === 'idle') {
      startRecognition()
    }
  }

  return {
    state,
    error,
    isCapturingAudio,
    toggleRecognition,
    cancelRecognition,
  }
}
