import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { fixture } from './fixtures'

type SpeechResult = ArrayLike<{ transcript: string }> & { isFinal: boolean }
type SpeechFixture = {
  sessions: Array<{
    lang: string; continuous: boolean; interimResults: boolean; aborted: boolean; stopped: boolean
    result: (text: string, isFinal: boolean) => void
    error: (error: string) => void
    audioStart: () => void
    audioEnd: () => void
    end: () => void
  }>
}

declare global {
  interface Window {
    speechFixture: SpeechFixture
    meterFixture: { opened: number; stopped: number; closed: number }
  }
}

async function installSpeechFixture(page: Page, mode: 'standard' | 'webkit' | 'unavailable' = 'standard') {
  await page.addInitScript(mode => {
    class RecognitionStub {
      lang = ''
      continuous = false
      interimResults = false
      aborted = false
      stopped = false
      onresult?: (event: { resultIndex: number; results: SpeechResult[] }) => void
      onerror?: (event: { error: string }) => void
      onaudiostart?: () => void
      onaudioend?: () => void
      onend?: () => void

      start() { window.speechFixture.sessions.push(this) }
      stop() { this.stopped = true }
      abort() { this.aborted = true }
      result(transcript: string, isFinal: boolean) {
        this.onresult?.({ resultIndex: 0, results: [Object.assign([{ transcript }], { isFinal })] })
      }
      error(error: string) { this.onerror?.({ error }) }
      audioStart() { this.onaudiostart?.() }
      audioEnd() { this.onaudioend?.() }
      end() { this.onend?.() }
    }

    window.speechFixture = { sessions: [] }
    Object.defineProperty(window, 'SpeechRecognition', { value: mode === 'standard' ? RecognitionStub : undefined })
    Object.defineProperty(window, 'webkitSpeechRecognition', { value: mode === 'webkit' ? RecognitionStub : undefined })
  }, mode)
}

async function installMeterFixture(page: Page) {
  await page.addInitScript(() => {
    window.meterFixture = { opened: 0, stopped: 0, closed: 0 }
    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', { value: async () => {
      window.meterFixture.opened += 1
      return { getTracks: () => [{ stop: () => { window.meterFixture.stopped += 1 } }] }
    } })

    let frame = 0
    class AudioContextStub {
      createAnalyser() { return { getByteTimeDomainData: (data: Uint8Array) => data.fill(128 + (frame++ % 6) * 12) } }
      createMediaStreamSource() { return { connect() {} } }
      async resume() {}
      async close() { window.meterFixture.closed += 1 }
    }
    Object.defineProperty(window, 'AudioContext', { value: AudioContextStub })
  })
}

const savedConversationId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
const otherConversationId = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
const createdAt = '2026-12-09T01:00:00Z'
const voiceLabel = 'Bắt đầu nhập bằng giọng nói'
const stopLabel = 'Dừng nhập bằng giọng nói'

test('blank typing stays disabled and empty speech explains why nothing was sent', async ({ page }) => {
  await fixture(page)
  await installSpeechFixture(page)
  const questions: string[] = []
  await page.route('**/questions/stream', route => {
    questions.push(route.request().postDataJSON().question)
    return route.abort()
  })
  await page.goto('/chat')
  const question = page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })
  const send = page.getByRole('button', { name: 'Gửi câu hỏi', exact: true })
  const voice = page.getByRole('button', { name: voiceLabel, exact: true })
  await question.fill('   ')
  await expect(send).toBeDisabled()
  await question.press('Enter')
  await expect(page.locator('.speech-recognition-error')).toHaveCount(0)
  await expect(page.locator('.chat-turn')).toHaveCount(0)

  await question.fill('')
  for (const outcome of ['end', 'no-speech'] as const) {
    await voice.click()
    await page.evaluate(outcome => {
      const recognition = window.speechFixture.sessions.at(-1)!
      if (outcome === 'no-speech') recognition.error('no-speech')
      else {
        recognition.result('   ', true)
        recognition.end()
      }
    }, outcome)
    const error = page.getByRole('alert').filter({ hasText: 'Chưa nhận được âm thanh' })
    await expect(error).toBeVisible()
    await expect(send).toBeDisabled()
    await question.press('Enter')
    await expect(error).toBeVisible()
    await expect(page.locator('.chat-turn')).toHaveCount(0)
  }
  expect(questions).toEqual([])
  await question.fill('CTDT_K28 có bao nhiêu học kỳ?')
  await expect(send).toBeEnabled()
  await send.click()
  await expect.poll(() => questions).toEqual(['CTDT_K28 có bao nhiêu học kỳ?'])
})

test('adds only final Vietnamese speech to the draft and submits it as ordinary chat text', async ({ page }) => {
  await fixture(page)
  await installSpeechFixture(page, 'webkit')
  const questions: string[] = []
  await page.route('**/questions/stream', async route => {
    const { question, request_id } = route.request().postDataJSON()
    questions.push(question)
    await route.fulfill({ contentType: 'text/event-stream', body: `event: result\ndata: ${JSON.stringify({
      request_id, response: { answer: 'Câu trả lời kiểm thử.', sources: [], conversation_id: savedConversationId },
    })}\n\n` })
  })
  await page.route('**/conversations/*/messages', route => route.fulfill({ json: [] }))
  await page.goto('/chat')

  const question = page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })
  const voice = page.getByRole('button', { name: voiceLabel, exact: true })
  await question.fill('Tôi muốn hỏi:')
  await voice.click()
  await expect(page.getByRole('status').filter({ hasText: 'Đang nghe…' })).toBeVisible()
  await expect(page.locator('.speech-waveform')).toBeVisible()
  const settings = await page.evaluate(() => {
    const recognition = window.speechFixture.sessions[0]
    return [recognition.lang, recognition.continuous, recognition.interimResults]
  })
  expect(settings).toEqual(['vi-VN', true, true])

  await page.evaluate(() => window.speechFixture.sessions[0].result('văn bản tạm', false))
  await expect(question).toHaveValue('Tôi muốn hỏi:')
  await page.getByRole('button', { name: stopLabel, exact: true }).click()
  expect(await page.evaluate(() => window.speechFixture.sessions[0].stopped)).toBe(true)
  await expect(page.getByRole('status').filter({ hasText: 'Đang chép lời…' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Đang chép lời', exact: true })).toBeDisabled()
  await expect(page.locator('.microphone-spinner')).toBeVisible()
  await expect(page.locator('.speech-waveform')).toHaveCount(0)
  await page.evaluate(() => {
    window.speechFixture.sessions[0].result('  điều kiện xét tốt nghiệp là gì?  ', true)
    window.speechFixture.sessions[0].end()
  })
  const draft = 'Tôi muốn hỏi: điều kiện xét tốt nghiệp là gì?'
  await expect(question).toHaveValue(draft)
  await expect(voice).toBeEnabled()
  await expect(page.locator('#speech-recognition-status')).toHaveCount(0)
  expect(questions).toEqual([])
  await question.press('Enter')
  await expect(page.getByText('Câu trả lời kiểm thử.', { exact: true })).toBeVisible()
  expect(questions).toEqual([draft])
})

test('moves the waveform while capturing audio and releases the meter when listening ends', async ({ page }) => {
  await fixture(page)
  await installSpeechFixture(page)
  await installMeterFixture(page)
  await page.goto('/chat')

  const question = page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })
  await question.fill('Bản nháp đang nhập')
  await page.getByRole('button', { name: voiceLabel, exact: true }).click()
  await page.evaluate(() => window.speechFixture.sessions[0].audioStart())

  const waveform = page.locator('.speech-waveform')
  await expect.poll(() => waveform.locator('span').evaluateAll(bars => bars.some(bar =>
    new DOMMatrixReadOnly(getComputedStyle(bar).transform).m22 > 0.3))).toBe(true)
  expect(await page.evaluate(() => window.meterFixture.opened)).toBe(1)

  await page.evaluate(() => window.speechFixture.sessions[0].audioEnd())
  await expect(page.getByRole('status').filter({ hasText: 'Đang chép lời…' })).toBeVisible()
  await expect(waveform).toHaveCount(0)
  await expect.poll(() => page.evaluate(() => window.meterFixture)).toEqual({ opened: 1, stopped: 1, closed: 1 })

  await page.getByRole('button', { name: 'Hủy nhập bằng giọng nói', exact: true }).click()
  await page.evaluate(() => {
    const cancelled = window.speechFixture.sessions[0]
    cancelled.result('Bản chép đến muộn.', true)
    cancelled.end()
  })
  await expect(question).toHaveValue('Bản nháp đang nhập')
  await expect(question).toBeFocused()
  await expect(page.getByRole('button', { name: voiceLabel, exact: true })).toBeEnabled()
})

test('cancels recognition when switching conversations and keeps the result with its latest session', async ({ page }) => {
  await fixture(page)
  await installSpeechFixture(page)
  await page.route('**/conversations', route => route.fulfill({ json: [
    { id: savedConversationId, title: 'Hội thoại A', is_pinned: false, created_at: createdAt, updated_at: createdAt },
    { id: otherConversationId, title: 'Hội thoại B', is_pinned: false, created_at: createdAt, updated_at: createdAt },
  ] }))
  await page.route('**/conversations/*/messages', route => route.fulfill({ json: [] }))
  await page.goto('/chat')

  await page.getByRole('button', { name: 'Hội thoại A', exact: true }).click()
  const voice = page.getByRole('button', { name: voiceLabel, exact: true })
  await voice.click()
  await page.getByRole('button', { name: 'Hội thoại B', exact: true }).click()
  await expect.poll(() => page.evaluate(() => window.speechFixture.sessions[0].aborted)).toBe(true)
  await page.getByRole('button', { name: 'Hội thoại A', exact: true }).click()
  await voice.click()

  await page.evaluate(() => {
    const previous = window.speechFixture.sessions[0]
    previous.result('Bản ghi đã hủy.', true)
    previous.error('network')
    previous.end()
    window.speechFixture.sessions[1].result('Câu hỏi hiện tại.', true)
  })

  await expect(page.getByRole('button', { name: stopLabel, exact: true })).toBeVisible()
  await expect(page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })).toHaveValue('Câu hỏi hiện tại.')
  await expect(page.locator('#speech-recognition-status')).toHaveText('Đang nghe…')
})

test('ignores callbacks from a cancelled session while listening again in the same composer', async ({ page }) => {
  await fixture(page)
  await installSpeechFixture(page)
  await page.goto('/chat')
  const question = page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })
  const voice = page.getByRole('button', { name: voiceLabel, exact: true })
  await voice.click()
  await question.press('Enter')
  await expect.poll(() => page.evaluate(() => window.speechFixture.sessions[0].aborted)).toBe(true)
  await voice.click()

  await page.evaluate(() => {
    const previous = window.speechFixture.sessions[0]
    previous.result('Bản ghi đã hủy.', true)
    previous.error('network')
    previous.end()
    window.speechFixture.sessions[1].result('Câu hỏi hiện tại.', true)
  })

  await expect(question).toHaveValue('Câu hỏi hiện tại.')
  await expect(page.getByRole('button', { name: stopLabel, exact: true })).toBeVisible()
})

test('keeps typed input available when microphone permission is denied', async ({ page }) => {
  await fixture(page)
  await installSpeechFixture(page)
  await page.goto('/chat')
  const question = page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })
  await question.fill('Câu hỏi nhập tay')
  await page.getByRole('button', { name: voiceLabel, exact: true }).click()
  await page.evaluate(() => {
    window.speechFixture.sessions[0].error('not-allowed')
    window.speechFixture.sessions[0].end()
  })
  await expect(page.getByRole('alert')).toContainText('kiểm tra quyền micrô')
  await expect(question).toHaveValue('Câu hỏi nhập tay')
  await expect(question).toBeEditable()
})

test('shows a fallback when speech recognition is unavailable in the browser', async ({ page }) => {
  await fixture(page)
  await installSpeechFixture(page, 'unavailable')
  await page.goto('/chat')
  await page.getByRole('button', { name: voiceLabel, exact: true }).click()
  await expect(page.getByRole('alert')).toHaveText('Trình duyệt này chưa hỗ trợ nhập bằng giọng nói.')
  await expect(page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })).toBeEditable()
})
