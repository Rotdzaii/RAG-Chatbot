import { expect, test } from '@playwright/test'
import type { Locator, Page } from '@playwright/test'
import { createServer } from 'node:http'
import type { ServerResponse } from 'node:http'
import { join } from 'node:path'
import { mkdir } from 'node:fs/promises'
import { fixture } from './fixtures'
import type { ConversationReadChange, ConversationReadState, PartialAnswer, QuestionResponse, QuestionStage } from '../src/api'

const conversationId = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'
const historyId = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee'
const stamp = '2026-11-05T09:00:00Z'
const reviewDir = process.env.CHAT_REVIEW_DIR ?? '../data/chat-progress-review'
const source = { citation: 1, chunk_id: 'chunk-1', document_id: 'document-1', filename: 'fixture.txt', chunk_index: 0, cosine_distance: .1 }
const answer = 'Câu trả lời đã được kiểm tra [1].'
const webAnswer = {
  text: 'Thông tin đã đối chiếu từ nguồn công khai.',
  sources: [{ title: 'Nguồn kiểm thử web', url: 'https://example.test/public' }],
}

async function streamingFixture(page: Page, history = false) {
  await fixture(page)
  await page.addInitScript(() => {
    document.addEventListener('animationstart', event => {
      if (event.animationName === 'answer-appear') document.documentElement.dataset.reveals = String(Number(document.documentElement.dataset.reveals ?? 0) + 1)
    })
  })
  const requests: {
    body: { request_id: string; question: string; conversation_id?: string; diverse_answers: boolean; web_search_enabled: boolean }
    response: ServerResponse
    closed: boolean
  }[] = []
  let saved = false
  let historyReads = 0
  const readStates = new Map<string, ConversationReadState>()
  const readChanges: ConversationReadChange[] = []
  let failHistoryLoad = false
  const independentlySaved = new Map<string, ReturnType<typeof conversation>>()
  let webSearchEnabled = false
  let savedWebAnswer: typeof webAnswer | undefined
  let stopped: QuestionResponse | undefined
  const server = createServer(async (request, response) => {
    response.setHeader('Access-Control-Allow-Origin', '*')
    response.setHeader('Access-Control-Allow-Headers', 'Authorization, Content-Type, Accept')
    response.setHeader('Access-Control-Allow-Methods', 'POST, OPTIONS')
    if (request.method === 'OPTIONS') { response.writeHead(204); response.end(); return }
    expect(request.headers.authorization).toMatch(/^Bearer /)
    const chunks: Buffer[] = []
    for await (const chunk of request) chunks.push(Buffer.from(chunk))
    const body = JSON.parse(Buffer.concat(chunks).toString())
    response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' })
    response.flushHeaders()
    const item = { body, response, closed: false }
    requests.push(item)
    response.on('close', () => { item.closed = true })
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const address = server.address() as { port: number }
  await page.route('**/questions/stream', route => route.continue({ url: `http://127.0.0.1:${address.port}/questions/stream` }))
  const conversation = (id: string, title: string) => ({ id, title, is_pinned: false, created_at: stamp, updated_at: stamp })
  await page.route('**/conversations', route => {
    historyReads += 1
    return route.fulfill({ json: [
      ...(saved ? [{ ...conversation(conversationId, 'Hội thoại tiến trình'), web_search_enabled: webSearchEnabled }] : []),
      ...(history ? [conversation(historyId, 'Lịch sử dài')] : []),
      ...Array.from(independentlySaved.values(), item => ({ ...item, ...readStates.get(item.id) })),
    ] })
  })
  await page.route(`**/conversations/${conversationId}`, route => {
    expect(route.request().method()).toBe('PATCH')
    webSearchEnabled = route.request().postDataJSON().web_search_enabled
    return route.fulfill({ json: {
      ...conversation(conversationId, 'Hội thoại tiến trình'), web_search_enabled: webSearchEnabled,
    } })
  })
  await page.route('**/conversations/*/messages', route => {
    const id = route.request().url().split('/').at(-2)!
    if (failHistoryLoad) return route.fulfill({ status: 503 })
    const count = id === historyId ? 35 : 1
    const readState = readStates.get(id)
    const headers = readState ? {
      'Access-Control-Expose-Headers': 'X-Conversation-Read-Version',
      'X-Conversation-Read-Version': String(readState.read_version),
    } : undefined
    return route.fulfill({ headers, json: Array.from({ length: count }, (_, index) => [
      { id: `user-${index}`, conversation_id: id, role: 'user', content: id === historyId ? `Câu hỏi cũ ${index}` : 'Câu hỏi kiểm thử', citations: null, created_at: stamp },
      { id: `assistant-${index}`, conversation_id: id, role: 'assistant', content: id === historyId ? `Nội dung lịch sử ${index}. `.repeat(12) : stopped?.answer ?? answer, citations: id === historyId || stopped ? [] : [source], created_at: stamp, web_answer: id === conversationId ? savedWebAnswer : undefined, ...(id === conversationId && stopped) },
    ]).flat() })
  })
  await page.route('**/conversations/*/read-state', route => {
    const id = route.request().url().split('/').at(-2)!
    const change = route.request().postDataJSON() as ConversationReadChange
    const state = readStates.get(id)!
    readChanges.push(change)
    if (change.action === 'read' || change.action === 'unread'
        || (change.version === state.read_version && state.read_status === 'reply')
        || (change.action === 'opened' && change.version === state.read_version && state.read_status === 'manual')) {
      readStates.set(id, {
        read_status: change.action === 'unread' ? 'manual' : 'read',
        read_version: state.read_version + 1,
      })
    }
    return route.fulfill({ json: readStates.get(id) })
  })
  return {
    requests,
    readChanges,
    get historyReads() { return historyReads },
    setHistoryLoadFailure(fail: boolean) { failHistoryLoad = fail },
    storeConversation(id: string, title: string, text: string, readState?: ConversationReadState) {
      independentlySaved.set(id, conversation(id, title))
      if (readState) readStates.set(id, readState)
      return { answer: text, sources: [], conversation_id: id, read_state: readState }
    },
    sendResult(index: number, response: QuestionResponse) {
      requests[index].response.end(`event: result\ndata: ${JSON.stringify({ request_id: requests[index].body.request_id, response })}\n\n`)
    },
    async received(index = 0) { await expect.poll(() => requests.length).toBeGreaterThan(index); return requests[index] },
    stage(index: number, stage: string) { requests[index].response.write(`event: progress\ndata: ${JSON.stringify({ request_id: requests[index].body.request_id, stage })}\n\n`) },
    partial(index: number, partial: PartialAnswer) {
      requests[index].response.write(`event: partial\ndata: ${JSON.stringify({ request_id: requests[index].body.request_id, ...partial })}\n\n`)
    },
    saveStopped(partial: PartialAnswer, stage: QuestionStage) {
      saved = true
      stopped = { ...partial, conversation_id: conversationId, sources: [], status: 'stopped', progress_stage: stage }
      return stopped
    },
    saveCompleted() {
      saved = true
      return { answer, sources: [source], conversation_id: conversationId }
    },
    success(index = 0, publicAnswer?: typeof webAnswer) {
      if (!requests[index].body.conversation_id) webSearchEnabled = requests[index].body.web_search_enabled
      if (publicAnswer) savedWebAnswer = publicAnswer
      saved = true
      const response = { answer, sources: [source], conversation_id: requests[index].body.conversation_id ?? conversationId, web_answer: publicAnswer }
      const frame = Buffer.from(`event: result\r\ndata: ${JSON.stringify({ request_id: requests[index].body.request_id, response })}\r\n\r\n`)
      // Deliberately split UTF-8 and SSE delimiters across network writes.
      const split = frame.indexOf(Buffer.from('được')) + 1
      requests[index].response.write(frame.subarray(0, split))
      requests[index].response.end(frame.subarray(split))
    },
    error(index = 0, detail = 'private provider detail') { requests[index].response.end(`event: error\ndata: ${JSON.stringify({ request_id: requests[index].body.request_id, status: 503, detail })}\n\n`) },
    async close() { for (const item of requests) item.response.destroy(); server.closeAllConnections(); await new Promise<void>(resolve => server.close(() => resolve())) },
  }
}

test('shows both new conversations in history while their answers are still streaming', async ({ page }) => {
  const mock = await streamingFixture(page)
  const firstQuestion = 'Câu hỏi của cuộc trò chuyện thứ nhất'
  const secondQuestion = 'Câu hỏi của cuộc trò chuyện thứ hai'
  const firstAnswer = 'Trả lời riêng cho cuộc trò chuyện thứ nhất.'
  const secondAnswer = 'Trả lời riêng cho cuộc trò chuyện thứ hai.'
  const history = page.getByRole('navigation', { name: 'Danh sách cuộc trò chuyện' })
  const composer = page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })

  try {
    await page.goto('/chat')
    await expect(history.getByText('Chưa có cuộc trò chuyện nào.')).toBeVisible()

    await composer.fill(firstQuestion)
    await composer.press('Enter')
    const first = await mock.received(0)
    mock.stage(0, 'generation')
    const firstRow = history.getByRole('button', { name: new RegExp(firstQuestion) })
    await expect(firstRow.getByRole('status', { name: 'Đang trả lời' })).toBeVisible()

    await page.getByRole('button', { name: 'Cuộc trò chuyện mới', exact: true }).click()
    await expect(history.getByRole('button')).toHaveCount(1)
    await composer.fill(secondQuestion)
    await composer.press('Enter')
    const second = await mock.received(1)
    mock.stage(1, 'generation')
    const secondRow = history.getByRole('button', { name: new RegExp(secondQuestion) })
    expect(first.body.conversation_id).toBeUndefined()
    expect(second.body.conversation_id).toBeUndefined()
    expect(first.body.request_id).not.toBe(second.body.request_id)
    await expect(firstRow.getByRole('status', { name: 'Đang trả lời' })).toBeVisible()
    await expect(secondRow.getByRole('status', { name: 'Đang trả lời' })).toBeVisible()

    await firstRow.click()
    await expect(page.getByText(firstQuestion, { exact: true }).last()).toBeVisible()
    await secondRow.click()

    // Both conversations are visible to the server before both clients receive their final events.
    const firstResult = mock.storeConversation(conversationId, 'Đã lưu cuộc trò chuyện thứ nhất', firstAnswer)
    const secondResult = mock.storeConversation(historyId, 'Đã lưu cuộc trò chuyện thứ hai', secondAnswer)
    mock.sendResult(1, secondResult)
    await expect(page.getByText(secondAnswer, { exact: true })).toBeVisible()
    await expect(firstRow.getByRole('status', { name: 'Đang trả lời' })).toBeVisible()
    await expect(history.locator('.conversation-select')).toHaveCount(2)
    expect(mock.historyReads).toBe(1)

    mock.sendResult(0, firstResult)
    await expect(history.getByRole('button', { name: 'Đã lưu cuộc trò chuyện thứ hai', exact: true })).toBeVisible()
    await expect(history.locator('.conversation-select')).toHaveCount(2)
    await expect(history.getByRole('status', { name: 'Đang trả lời' })).toHaveCount(0)
    await history.getByRole('button', { name: 'Đã lưu cuộc trò chuyện thứ nhất', exact: true }).click()
    await expect(page.getByText(firstAnswer, { exact: true })).toBeVisible()
    await expect(page.getByText(secondAnswer, { exact: true })).toHaveCount(0)
  } finally { await mock.close() }
})

for (const visibility of ['visible', 'hidden'] as const) {
  test('a completed reply in an open ' + visibility + ' tab uses the correct read state', async ({ page }) => {
    const mock = await streamingFixture(page)
    const history = page.getByRole('navigation', { name: 'Danh sách cuộc trò chuyện' })
    const dot = history.getByRole('img', { name: 'Chưa đọc' })
    try {
      await page.goto('/chat')
      await send(page)
      await mock.received()
      await page.evaluate(state => {
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
      }, visibility)
      mock.sendResult(0, mock.storeConversation(conversationId, 'Cuộc trò chuyện đang xem', answer, { read_status: 'reply', read_version: 1 }))
      await expect(page.getByText('Câu trả lời đã được kiểm tra', { exact: false })).toBeVisible()
      if (visibility === 'visible') {
        await expect.poll(() => mock.readChanges).toEqual([{ action: 'visible_reply', version: 1 }])
        await expect(dot).toHaveCount(0)
      } else {
        await expect(dot).toBeVisible()
        expect(mock.readChanges).toEqual([])
      }
    } finally { await mock.close() }
  })
}

test('a background reply remains unread after reload and failed open, then clears on retry', async ({ page }) => {
  const mock = await streamingFixture(page)
  const history = page.getByRole('navigation', { name: 'Danh sách cuộc trò chuyện' })
  const title = 'Cuộc trò chuyện có phản hồi mới'
  const dot = history.getByRole('img', { name: 'Chưa đọc' })
  try {
    await page.goto('/chat')
    await send(page)
    await mock.received()
    await page.getByRole('button', { name: 'Cuộc trò chuyện mới', exact: true }).click()
    mock.sendResult(0, mock.storeConversation(conversationId, title, answer, { read_status: 'reply', read_version: 1 }))
    await expect(dot).toBeVisible()
    expect(mock.readChanges).toEqual([])

    await page.reload()
    await expect(dot).toBeVisible()
    mock.setHistoryLoadFailure(true)
    await history.getByRole('button', { name: title, exact: true }).click()
    await expect(page.getByText('Không thể tải nội dung cuộc trò chuyện. Vui lòng thử lại.')).toBeVisible()
    await expect(dot).toBeVisible()
    expect(mock.readChanges).toEqual([])

    mock.setHistoryLoadFailure(false)
    await page.getByRole('button', { name: 'Thử lại', exact: true }).click()
    await expect(page.getByText('Câu trả lời đã được kiểm tra', { exact: false })).toBeVisible()
    await expect(dot).toHaveCount(0)
    expect(mock.readChanges).toEqual([{ action: 'opened', version: 1 }])
  } finally { await mock.close() }
})

test('history menu and explicit unread preserve the open conversation until the user reopens it', async ({ page }) => {
  const mock = await streamingFixture(page)
  const title = 'Cuộc trò chuyện đang mở'
  const history = page.getByRole('navigation', { name: 'Danh sách cuộc trò chuyện' })
  const row = history.getByRole('button', { name: title, exact: true })
  const menu = page.getByRole('menu', { name: 'Thao tác: ' + title })
  const dot = row.getByRole('img', { name: 'Chưa đọc' })
  mock.storeConversation(conversationId, title, answer, { read_status: 'read', read_version: 0 })
  try {
    await page.goto('/chat')
    await row.click()
    await expect(page.getByText('Câu trả lời đã được kiểm tra', { exact: false })).toBeVisible()
    await row.click({ button: 'right' })
    await expect(menu.getByRole('menuitem')).toHaveText([
      'Đổi tên', 'Ghim đoạn chat', 'Đánh dấu là chưa đọc', 'Chia sẻ', 'Xóa đoạn chat',
    ])
    await expect(menu.getByRole('menuitem', { name: 'Đổi tên' })).toBeFocused()
    await menu.getByRole('menuitem', { name: 'Đánh dấu là chưa đọc' }).click()
    await expect(dot).toBeVisible()
    await expect(row).toHaveAttribute('aria-current', 'page')
    expect(mock.readChanges).toEqual([{ action: 'unread' }])

    await history.getByRole('button', { name: 'Thao tác: ' + title }).click()
    await expect(menu.getByRole('menuitem', { name: 'Đánh dấu là đã đọc' })).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(menu).toHaveCount(0)
    await expect(dot).toBeVisible()

    await row.click()
    await expect(dot).toHaveCount(0)
    expect(mock.readChanges).toEqual([{ action: 'unread' }, { action: 'opened', version: 1 }])
  } finally { await mock.close() }
})

test('mobile history menu renames and pins a conversation without opening it', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const mock = await streamingFixture(page)
  const title = 'Cuộc trò chuyện trên điện thoại'
  const newTitle = 'Đổi tên từ lịch sử'
  const history = page.getByRole('navigation', { name: 'Danh sách cuộc trò chuyện' })
  let savedTitle = title
  mock.storeConversation(conversationId, title, answer, { read_status: 'reply', read_version: 1 })
  await page.route('**/conversations/' + conversationId, route => {
    const change = route.request().postDataJSON()
    savedTitle = change.title ?? savedTitle
    return route.fulfill({ json: {
      id: conversationId, title: savedTitle, is_pinned: Boolean(change.is_pinned),
      created_at: stamp, updated_at: stamp, read_status: 'reply', read_version: 1,
    } })
  })
  try {
    await page.goto('/chat')
    await page.getByRole('button', { name: 'Mở lịch sử trò chuyện' }).click()
    await history.getByRole('button', { name: 'Thao tác: ' + title }).click()
    await page.getByRole('menuitem', { name: 'Đổi tên' }).click()
    const dialog = page.getByRole('dialog', { name: 'Đổi tên đoạn chat' })
    await dialog.getByRole('textbox', { name: 'Tên cuộc trò chuyện' }).fill(newTitle)
    await dialog.getByRole('button', { name: 'Lưu tên' }).click()
    await expect(dialog).toHaveCount(0)
    await history.getByRole('button', { name: 'Thao tác: ' + newTitle }).click()
    await page.getByRole('menuitem', { name: 'Ghim đoạn chat' }).click()
    const pinned = history.getByRole('region', { name: 'Đã ghim' })
    await expect(pinned.getByRole('button', { name: newTitle, exact: true }).getByRole('img', { name: 'Chưa đọc' })).toBeVisible()
    await expect(pinned.getByRole('button', { name: newTitle, exact: true })).not.toHaveAttribute('aria-current', 'page')
    expect(mock.readChanges).toEqual([])
  } finally { await mock.close() }
})

async function send(page: Page) {
  const input = page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })
  await input.fill('Câu hỏi kiểm thử')
  await input.press('Enter')
}

test('renders the previous user message verbatim in the recall answer', async ({ page }) => {
  const mock = await streamingFixture(page)
  const answer = 'Cậu vừa gửi “Xin  chào?\n**chữ gốc** <br>”.'
  try {
    await page.goto('/chat')
    await send(page)
    const request = await mock.received()
    const saved = mock.saveCompleted()
    request.response.end(`event: result\ndata: ${JSON.stringify({
      request_id: request.body.request_id,
      response: { ...saved, answer, sources: [] },
    })}\n\n`)
    const quote = page.locator('.answer-content .verbatim-answer')
    await expect(quote).toBeVisible()
    expect(await quote.textContent()).toBe(answer)
    await expect(quote).toHaveCSS('white-space', 'pre-wrap')
  } finally {
    await mock.close()
  }
})

for (const stage of ['retrieval', 'generation', 'web_search'] as const) {
  test(`stop during ${stage} preserves the partial turn and its sources after reload`, async ({ page }) => {
    const mock = await streamingFixture(page)
    const partial = {
      answer: stage === 'generation' ? 'Đã nhận một phần [1]' : '',
      retrieved_sources: stage === 'web_search' ? [] : [source],
      retrieved_web_sources: stage === 'web_search' ? webAnswer.sources : [],
    }
    const stop = page.getByRole('button', { name: 'Ngưng trả lời' })
    let stopCount = 0
    try {
      await page.goto('/chat')
      await send(page)
      const { body } = await mock.received()
      await page.route(`**/questions/${body.request_id}/stop`, async route => {
        expect(route.request().method()).toBe('POST')
        expect(route.request().headers().authorization).toMatch(/^Bearer /)
        stopCount++
        await route.fulfill({ json: mock.saveStopped(partial, stage) })
      })
      if (stage === 'retrieval') {
        // A stop clicked before registration must be delivered when the worker is ready.
        await stop.click()
        await expect(stop).toBeDisabled()
      }
      mock.stage(0, stage)
      if (stage !== 'retrieval') {
        mock.partial(0, partial)
        if (partial.answer) await expect(page.locator('.answer-content')).toHaveText(partial.answer)
        await stop.evaluate(button => { button.click(); button.click() })
      }
      await expect(page.locator('.turn-stop-status')).toContainText('Đã ngưng')
      await expect.poll(() => mock.requests[0].closed).toBe(true)
      expect(stopCount).toBe(1)
      await page.reload()
      await page.getByRole('button', { name: 'Hội thoại tiến trình', exact: true }).click()
      await expect(page.locator('.chat-turn')).toHaveCount(1)
      await expect(page.locator('.turn-stop-status')).toContainText('Đã ngưng')
      if (partial.answer) await expect(page.locator('.answer-content')).toHaveText(partial.answer)
      await page.getByText('Nguồn đã tìm thấy · chưa xác minh trích dẫn').click()
      await expect(page.locator('.retrieved-sources')).toContainText(stage === 'web_search' ? 'Nguồn kiểm thử web' : 'fixture.txt')
      await expect(page.locator('.answer-sources-toggle')).toHaveCount(0)
      await send(page)
      expect((await mock.received(1)).body.request_id).not.toBe(body.request_id)
      mock.success(1)
      await expect(page.locator('.answer-content').last()).toContainText(answer)
    } finally { await mock.close() }
  })
}

test('completed stop response wins a race while another conversation continues streaming', async ({ page }) => {
  const mock = await streamingFixture(page, true)
  try {
    await page.goto('/chat')
    await send(page)
    const { body } = await mock.received()
    mock.stage(0, 'generation')
    await page.getByRole('button', { name: 'Lịch sử dài', exact: true }).click()
    await expect(page.locator('.chat-turn')).toHaveCount(35)
    await send(page)
    await mock.received(1)
    mock.stage(1, 'query')
    await page.getByRole('button', { name: /Câu hỏi kiểm thử/ }).click()
    await page.route(`**/questions/${body.request_id}/stop`, route => route.fulfill({
      json: mock.saveCompleted(),
    }))
    await page.getByRole('button', { name: 'Ngưng trả lời' }).click()
    await expect(page.locator('.answer-content')).toContainText(answer)
    await expect(page.locator('.turn-stop-status')).toHaveCount(0)
    await page.getByRole('button', { name: 'Lịch sử dài', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Ngưng trả lời' })).toBeVisible()
    mock.success(1)
    await expect(page.locator('.answer-content').last()).toContainText(answer)
  } finally { await mock.close() }
})

test('both newly sent conversations appear before either reply and survive out-of-order completion', async ({ page }) => {
  await fixture(page)
  const searches = [
    { id: conversationId, title: 'CTDT_K28 có bao nhiêu học kỳ?', answer: 'Trả lời về học kỳ.' },
    { id: historyId, title: 'CTDT_K28 quy định học phần tiên quyết nào?', answer: 'Trả lời về môn tiên quyết.' },
  ]
  const saved = new Set<string>()
  const pending = new Map<string, { requestId: string; finish: () => void }>()
  await page.route('**/conversations', route => route.fulfill({ json: searches
    .filter(item => saved.has(item.id))
    .map(({ id, title }) => ({ id, title, is_pinned: false, created_at: stamp, updated_at: stamp })),
  }))
  await page.route('**/conversations/*/messages', route => {
    const id = route.request().url().split('/').at(-2)!
    const item = searches.find(entry => entry.id === id)!
    return route.fulfill({ json: [
      { id: `user-${id}`, conversation_id: id, role: 'user', content: item.title, citations: null, created_at: stamp },
      { id: `assistant-${id}`, conversation_id: id, role: 'assistant', content: item.answer, citations: [], created_at: stamp },
    ] })
  })
  await page.route('**/questions/stream', async route => {
    const request = route.request().postDataJSON()
    expect(request.conversation_id).toBeUndefined()
    const item = searches.find(entry => entry.title === request.question)!
    await new Promise<void>(finish => pending.set(item.id, { requestId: request.request_id, finish }))
    saved.add(item.id)
    await route.fulfill({ contentType: 'text/event-stream', body: `event: result\ndata: ${JSON.stringify({
      request_id: request.request_id, response: { conversation_id: item.id, answer: item.answer, sources: [] },
    })}\n\n` })
  })
  const [first, second] = searches
  await page.goto('/chat')
  const input = page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })
  const firstEntry = page.getByRole('button', { name: first.title })
  const secondEntry = page.getByRole('button', { name: second.title })
  try {
    await input.fill(first.title)
    await input.press('Enter')
    await expect.poll(() => pending.size).toBe(1)
    await expect(firstEntry).toBeVisible()
    await page.getByRole('button', { name: 'Cuộc trò chuyện mới', exact: true }).click()
    await input.fill(second.title)
    await input.press('Enter')
    await expect.poll(() => pending.size).toBe(2)
    expect(pending.get(first.id)?.requestId).not.toBe(pending.get(second.id)?.requestId)
    expect(saved.size).toBe(0)
    await expect(firstEntry).toBeVisible()
    await expect(secondEntry).toHaveAttribute('aria-current', 'page')
    await firstEntry.click()
    await expect(page.locator('.user-message')).toContainText(first.title)
    await secondEntry.click()
    await expect(page.locator('.user-message')).toContainText(second.title)
    pending.get(second.id)!.finish()
    await expect(page.locator('.answer-content')).toHaveText(second.answer)
    await firstEntry.click()
    await expect(page.locator('.waiting-message')).toBeVisible()
    pending.get(first.id)!.finish()
    await expect(page.locator('.answer-content')).toHaveText(first.answer)
    await page.reload()
    for (const item of searches) {
      await page.getByRole('button', { name: item.title, exact: true }).click()
      await expect(page.locator('.chat-turn')).toHaveCount(1)
      await expect(page.locator('.user-message')).toContainText(item.title)
      await expect(page.locator('.answer-content')).toHaveText(item.answer)
    }
  } finally {
    for (const request of pending.values()) request.finish()
  }
})

for (const device of ['desktop', 'mobile'] as const) {
  test.describe(`account settings on ${device}`, () => {
    const mobile = device === 'mobile'
    test.use({ viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 1000 }, hasTouch: mobile })

    test('explains web search and preserves the switch per conversation', async ({ page }) => {
      const mock = await streamingFixture(page, true)
      const drawer = page.getByRole('dialog', { name: 'Lịch sử trò chuyện', exact: true })
      const account = page.getByRole('button', { name: 'Tài khoản', exact: true })
      const settings = page.getByRole('region', { name: 'Cài đặt', exact: true })
      const diversity = settings.getByRole('switch', { name: 'Mở rộng tìm kiếm' })
      const help = settings.getByRole('button', { name: 'Chú thích Mở rộng tìm kiếm' })
      const helpText = settings.getByText('Cho phép chatbot tra nguồn web công khai khi câu hỏi cần thông tin bên ngoài tài liệu. Áp dụng cho cuộc trò chuyện này.', { exact: true })
      const webLink = page.getByRole('link', { name: 'Nguồn kiểm thử web' })

      async function activate(control: Locator) {
        if (mobile) await control.tap()
        else await control.click()
      }

      async function openHistory() {
        if (mobile && !(await drawer.isVisible())) {
          await activate(page.getByRole('button', { name: 'Mở lịch sử trò chuyện', exact: true }))
          await expect(drawer).toBeVisible()
        }
      }

      async function openSettings() {
        await openHistory()
        await activate(account)
        await activate(page.getByRole('button', { name: 'Cài đặt', exact: true }))
        await expect(settings).toBeVisible()
      }

      async function closeSettings() {
        if (mobile) await activate(drawer.getByRole('button', { name: 'Đóng lịch sử trò chuyện', exact: true }))
        else await activate(account)
      }

      async function selectChat(title: string) {
        await openHistory()
        await activate(page.getByRole('button', { name: title, exact: true }))
        await expect(settings).toHaveCount(0)
      }

      try {
        await page.goto('/chat')
        await expect(page.getByRole('switch')).toHaveCount(0)
        await openSettings()
        const track = diversity.locator('.chat-settings__track')
        const thumb = diversity.locator('.chat-settings__thumb')
        await expect(diversity).not.toBeChecked()
        await expect(track).toHaveCSS('background-color', 'rgb(116, 121, 136)')
        await expect(thumb).toHaveCSS('left', '3px')
        await expect(settings.getByText('Mở rộng tìm kiếm', { exact: true })).toHaveCSS('font-weight', '500')
        await expect(helpText).toBeHidden()
        await activate(help)
        await expect(helpText).toBeVisible()
        await expect(diversity).not.toBeChecked()
        if (!mobile) {
          await help.press('Escape')
          await expect(helpText).toBeHidden()
          await expect(help).toBeFocused()
          await help.press('Enter')
          await expect(helpText).toBeVisible()
          await expect(diversity).not.toBeChecked()
        }

        await mkdir(reviewDir, { recursive: true })
        if (!mobile) await page.screenshot({ path: join(reviewDir, 'chat-settings-desktop.png') })
        await activate(diversity)
        await expect(diversity).toBeChecked()
        await expect(track).toHaveCSS('background-color', 'rgb(215, 33, 52)')
        await expect(thumb).toHaveCSS('left', '19px')
        await expect(thumb).toHaveCSS('transform', 'none')
        if (mobile) await page.screenshot({ path: join(reviewDir, 'chat-settings-mobile.png') })
        await closeSettings()
        if (!mobile) {
          await page.getByRole('button', { name: 'Thu gọn sidebar', exact: true }).click()
          await openSettings()
          await expect(diversity).toBeChecked()
          await closeSettings()
          await page.getByRole('button', { name: 'Mở sidebar', exact: true }).click()
        }
        await send(page)
        expect((await mock.received()).body).toMatchObject({ web_search_enabled: true, diverse_answers: false })
        mock.success(0, webAnswer)
        await expect(page.locator('.answer-content')).toContainText(answer)
        await expect(webLink).toHaveAttribute('href', webAnswer.sources[0].url)

        await page.reload()
        await selectChat('Lịch sử dài')
        await openSettings()
        await expect(diversity).not.toBeChecked()
        await selectChat('Hội thoại tiến trình')
        await expect(webLink).toBeVisible()
        await openSettings()
        await expect(diversity).toBeChecked()
        await activate(diversity)
        await expect(diversity).not.toBeChecked()
        await expect(diversity).toBeEnabled()
        await closeSettings()
        await send(page)
        expect((await mock.received(1)).body).toMatchObject({
          conversation_id: conversationId, web_search_enabled: false, diverse_answers: false,
        })
        mock.success(1)
        await expect(page.locator('.answer-content')).toHaveCount(2)
      } finally {
        await mock.close()
      }
    })
  })
}

for (const width of [1440, 390]) {
  test(`SSE HTTP mock: actual event labels, stable pulse, validated answer and one reveal at ${width}px`, async ({ page }) => {
    const mock = await streamingFixture(page)
    try {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 1000 })
      await page.goto('/chat'); await send(page)
      const waiting = page.locator('.waiting-message')
      await expect(waiting).toHaveAttribute('role', 'status')
      await expect(waiting).toHaveText('Đang gửi câu hỏi…')
      const label = page.locator('.waiting-label')
      const shine = page.locator('.waiting-shine')
      await expect(shine).toHaveAttribute('aria-hidden', 'true')
      const foreground = await label.evaluate(element => getComputedStyle(element).color)
      expect(foreground).not.toBe('rgba(0, 0, 0, 0)')
      await expect.poll(() => shine.evaluate(element => getComputedStyle(element, '::after').animationName)).toBe('waiting-shimmer')
      const shineHandle = await shine.elementHandle()
      const input = page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })
      await expect(input).toBeFocused()
      await mock.received()
      const dot = await page.locator('.waiting-dot').elementHandle()
      await expect.poll(() => dot!.evaluate(element => element.getAnimations()[0]?.startTime)).not.toBeNull()
      const animationStart = await dot!.evaluate(element => element.getAnimations()[0].startTime)
      const transcript = page.getByRole('region', { name: 'Lịch sử hỏi đáp' })
      await transcript.focus()
      let height = 0
      for (const [stage, label] of [['query', 'Đang xử lý câu hỏi…'], ['retrieval', 'Đang tìm tài liệu…'], ['generation', 'Đang soạn câu trả lời…'], ['validation', 'Đang hoàn tất câu trả lời…']]) {
        mock.stage(0, stage)
        await expect(waiting).toHaveText(label)
        expect(await page.locator('.waiting-label').evaluate(element => getComputedStyle(element).color)).toBe(foreground)
        await expect(transcript).toBeFocused()
        expect(await dot!.evaluate(element => element === document.querySelector('.waiting-dot'))).toBe(true)
        expect(await dot!.evaluate(element => element.getAnimations()[0].startTime)).toBe(animationStart)
        const currentHeight = (await waiting.boundingBox())!.height
        if (height) expect(currentHeight).toBe(height)
        height = currentHeight
      }
      await mkdir(reviewDir, { recursive: true })
      await page.screenshot({ path: join(reviewDir, `chat-waiting-${width}.png`) })
      mock.success()
      await expect(page.locator('.answer-content')).toContainText(answer)
      await expect(page.getByRole('button', { name: 'Mở trích dẫn 1 · fixture.txt', exact: true })).toBeVisible()
      await expect(page.locator('.waiting-dot')).toHaveCount(0)
      await expect(page.locator('.waiting-shine')).toHaveCount(0)
      expect(await shineHandle!.evaluate(element => element.getAnimations({ subtree: true }).length)).toBe(0)
      await expect.poll(() => page.evaluate(() => document.documentElement.dataset.reveals)).toBe('1')
      await expect(page.locator('.answer-reveal')).toHaveCount(0)
      await expect(transcript).toBeFocused()
      expect(await dot!.evaluate(element => element.getAnimations().length)).toBe(0)
      await page.screenshot({ path: join(reviewDir, `chat-complete-${width}.png`) })
      if (width === 1440) {
        await expect(page.getByRole('button', { name: 'Hội thoại tiến trình', exact: true })).toBeVisible()
        await page.getByRole('button', { name: 'Cuộc trò chuyện mới', exact: true }).click()
        await page.getByRole('button', { name: 'Hội thoại tiến trình', exact: true }).click()
        await expect(page.locator('.answer-content')).toContainText(answer)
        expect(await page.evaluate(() => document.documentElement.dataset.reveals)).toBe('1')
        await page.reload()
        await page.getByRole('button', { name: 'Hội thoại tiến trình', exact: true }).click()
        await expect(page.locator('.answer-content')).toContainText(answer)
        expect(await page.evaluate(() => document.documentElement.dataset.reveals)).toBeUndefined()
        await expect(page.locator('.answer-reveal')).toHaveCount(0)
      }
    } finally { await mock.close() }
  })
}

test('SSE budget failure explains the limit without signing the user out', async ({ page }) => {
  const mock = await streamingFixture(page)
  try {
    await page.goto('/chat')
    await send(page)
    await mock.received()
    mock.error(0, 'AI service budget')
    await expect(page.locator('.message-error')).toContainText('Dịch vụ AI tạm thời vượt hạn mức')
    await expect(page.getByRole('button', { name: 'Thử lại', exact: true })).toBeVisible()
  } finally {
    await mock.close()
  }
})

for (const failure of ['error-event', 'disconnect']) {
  test(`SSE HTTP mock: ${failure} stops waiting, safe retry reuses request ID and turn`, async ({ page }) => {
    const mock = await streamingFixture(page)
    try {
      await page.goto('/chat'); await send(page); const first = await mock.received()
      mock.stage(0, 'query')
      await expect(page.locator('.waiting-message')).toHaveText('Đang xử lý câu hỏi…')
      if (failure === 'disconnect') first.response.destroy()
      else mock.error()
      await expect(page.locator('.message-error')).toBeVisible()
      await expect(page.locator('.message-error')).not.toContainText('private provider detail')
      await expect(page.locator('.waiting-dot')).toHaveCount(0)
      await expect(page.locator('.waiting-shine')).toHaveCount(0)
      await page.getByRole('button', { name: 'Thử lại', exact: true }).click()
      const retry = await mock.received(1)
      expect(retry.body).toEqual(first.body)
      await expect(page.locator('.user-message')).toHaveCount(1)
      mock.success(1)
      await expect(page.locator('.answer-content')).toContainText(answer)
      await expect(page.locator('.message-error')).toHaveCount(0)
    } finally { await mock.close() }
  })
}

test('SSE HTTP mock: reading history and switching conversations preserve scroll focus and isolate progress', async ({ page }) => {
  const mock = await streamingFixture(page, true)
  try {
    await page.goto('/chat')
    await page.getByRole('button', { name: 'Lịch sử dài', exact: true }).click()
    await expect(page.locator('.chat-turn')).toHaveCount(35)
    const transcript = page.getByRole('region', { name: 'Lịch sử hỏi đáp' })
    await transcript.evaluate(element => { element.scrollTop = element.scrollHeight })
    await send(page); await mock.received()
    await transcript.focus()
    await transcript.evaluate(element => { element.scrollTop = 120 })
    const before = await transcript.evaluate(element => element.scrollTop)
    for (const stage of ['query', 'retrieval', 'generation', 'validation']) {
      mock.stage(0, stage)
      await expect(page.locator('.waiting-message')).not.toHaveText('Đang gửi câu hỏi…')
      expect(await transcript.evaluate(element => element.scrollTop)).toBe(before)
    }
    mock.success()
    await expect(page.locator('.answer-content').last()).toContainText(answer)
    expect(await transcript.evaluate(element => element.scrollTop)).toBe(before)
    await expect(transcript).toBeFocused()
    await page.getByRole('button', { name: 'Cuộc trò chuyện mới', exact: true }).click()
    await send(page); await mock.received(1)
    mock.stage(1, 'query')
    await expect(page.locator('.waiting-message')).toHaveText('Đang xử lý câu hỏi…')
    await page.getByRole('button', { name: 'Lịch sử dài', exact: true }).click()
    await transcript.focus()
    await transcript.evaluate(element => { element.scrollTop = 200 })
    const scroll = await transcript.evaluate(element => element.scrollTop)
    const reveals = await page.evaluate(() => document.documentElement.dataset.reveals)
    mock.stage(1, 'generation'); mock.stage(1, 'validation'); mock.success(1)
    await expect(page.getByRole('button', { name: 'Hội thoại tiến trình', exact: true })).toBeVisible()
    expect(await transcript.evaluate(element => element.scrollTop)).toBe(scroll)
    await expect(page.locator('.waiting-message')).toHaveCount(0)
    await page.getByRole('button', { name: 'Hội thoại tiến trình', exact: true }).click()
    await expect(page.locator('.answer-content')).toContainText(answer)
    expect(await page.evaluate(() => document.documentElement.dataset.reveals)).toBe(reveals)
    await expect(page.locator('.answer-reveal')).toHaveCount(0)
  } finally { await mock.close() }
})

test('SSE HTTP mock: reduced motion is static and never replays completion after preference changes', async ({ page }) => {
  const mock = await streamingFixture(page)
  try {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.goto('/chat'); await send(page); await mock.received()
    await expect(page.locator('.waiting-dot')).toHaveCSS('animation-name', 'none')
    expect(await page.locator('.waiting-shine').evaluate(element => getComputedStyle(element, '::after').animationName)).toBe('none')
    expect(await page.locator('.waiting-label').evaluate(element => getComputedStyle(element).color)).not.toBe('rgba(0, 0, 0, 0)')
    mock.stage(0, 'generation')
    await expect(page.locator('.waiting-message')).toHaveText('Đang soạn câu trả lời…')
    mock.success()
    await expect(page.locator('.answer-content')).toContainText(answer)
    await expect(page.locator('.answer-reveal')).toHaveCount(0)
    await page.emulateMedia({ reducedMotion: 'no-preference' })
    expect(await page.evaluate(() => document.documentElement.dataset.reveals)).toBeUndefined()
    await expect(page.locator('.waiting-dot')).toHaveCount(0)
  } finally { await mock.close() }
})

test('SSE HTTP mock: leaving chat aborts the active connection and removes waiting animation', async ({ page }) => {
  const mock = await streamingFixture(page)
  try {
    await page.goto('/chat'); await send(page); await mock.received()
    await page.getByRole('button', { name: 'Đăng xuất', exact: true }).click()
    await expect.poll(() => mock.requests[0].closed).toBe(true)
    await expect(page.locator('.waiting-dot')).toHaveCount(0)
    await expect(page.locator('.waiting-shine')).toHaveCount(0)
  } finally { await mock.close() }
})

test('SSE HTTP mock: shimmer travels left to right, keeps text readable and stops for reduced motion', async ({ page }) => {
  const mock = await streamingFixture(page)
  try {
    await page.goto('/chat'); await send(page); await mock.received()
    const label = page.locator('.waiting-label')
    const shine = page.locator('.waiting-shine')
    await expect(label).toHaveCSS('opacity', '1')
    await expect.poll(() => shine.evaluate(element => element.getAnimations({ subtree: true }).length)).toBeGreaterThan(0)
    const keyframes = await shine.evaluate(element => {
      const animation = element.getAnimations({ subtree: true }).find(item => item instanceof CSSAnimation && item.animationName === 'waiting-shimmer')
      return animation?.effect?.getKeyframes().map(frame => frame.backgroundPositionX ?? frame.backgroundPosition)
    })
    expect(keyframes?.[0]).toContain('100%')
    expect(keyframes?.at(-1)).toMatch(/^0%/)
    // A 300%-wide gradient starts its bright center off the left edge at
    // position 100%, then moves beyond the right edge at position 0%.
    const contrast = await label.evaluate(element => {
      const channels = getComputedStyle(element).color.match(/\d+/g)!.slice(0, 3).map(Number)
      const gradient = getComputedStyle(element.querySelector('.waiting-shine')!, '::after').backgroundImage
      const alpha = Number(gradient.match(/rgba\(255,\s*255,\s*255,\s*([\d.]+)\)/)![1])
      const highlighted = channels.map(value => (value * (1 - alpha) + 255 * alpha) / 255)
      let background = [1, 1, 1]
      for (let ancestor: Element | null = element; ancestor; ancestor = ancestor.parentElement) {
        const color = getComputedStyle(ancestor).backgroundColor
        if (color !== 'rgba(0, 0, 0, 0)' && color !== 'transparent') {
          background = color.match(/\d+/g)!.slice(0, 3).map(value => Number(value) / 255)
          break
        }
      }
      const luminance = (rgb: number[]) => rgb.map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4)
        .reduce((sum, value, index) => sum + value * [.2126, .7152, .0722][index], 0)
      return (luminance(background) + .05) / (luminance(highlighted) + .05)
    })
    expect(contrast).toBeGreaterThanOrEqual(4.5)
    mock.stage(0, 'retrieval')
    await expect(page.getByRole('region', { name: 'Lượt hỏi đáp' }).getByRole('status')).toHaveText('Đang tìm tài liệu…')
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await expect(page.locator('.waiting-dot')).toHaveCSS('animation-name', 'none')
    await expect.poll(() => shine.evaluate(element => element.getAnimations({ subtree: true }).length)).toBe(0)
    await expect(label).toHaveText('Đang tìm tài liệu…')
    mock.success()
    await expect(page.locator('.waiting-message')).toHaveCount(0)
  } finally { await mock.close() }
})

test('SSE HTTP mock: an event for another request fails safely and stops both waiting effects', async ({ page }) => {
  const mock = await streamingFixture(page)
  try {
    await page.goto('/chat'); await send(page); await mock.received()
    mock.requests[0].response.end(`event: result\ndata: ${JSON.stringify({ request_id: 'another-request', response: { answer: 'Foreign answer', sources: [], conversation_id: conversationId } })}\n\n`)
    await expect(page.locator('.message-error')).toBeVisible()
    await expect(page.locator('.waiting-dot')).toHaveCount(0)
    await expect(page.locator('.waiting-shine')).toHaveCount(0)
    await expect(page.locator('.answer-content')).toHaveCount(0)
    await expect(page.locator('.transcript')).not.toContainText('Foreign answer')
  } finally { await mock.close() }
})
