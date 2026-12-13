import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { join } from 'node:path'
import { mkdir, readFile } from 'node:fs/promises'

import { fixture, file, urlSource, longFilename } from './admin-fixtures'
const reviewDir = process.env.ADMIN_REVIEW_DIR ?? '../data/admin-review'

function accountActionMenu(page: Page, email: string) {
  const name = `Thao tác với ${email}`
  return { trigger: page.getByRole('button', { name, exact: true }), menu: page.getByRole('menu', { name, exact: true }) }
}

test('account directory searches by email and resets pagination', async ({ page }) => {
  await fixture(page)
  const requests: URL[] = []
  await page.route('**/admin/accounts?*', async route => {
    const url = new URL(route.request().url())
    requests.push(url)
    expect(route.request().headers().authorization).toMatch(/^Bearer /)
    const filtered = url.searchParams.has('email')
    const second = url.searchParams.get('page') === '2'
    await route.fulfill({ json: {
      items: [{ id: 'fixture', email: filtered ? 'find@example.test' : `page${second ? '2' : '1'}@example.test`,
        role: 'user', email_verified: !filtered, status: filtered ? 'banned' : 'active' }],
      has_next: !filtered && !second,
      viewer_role: 'admin',
    } })
  })
  await page.goto('/admin')
  await page.getByRole('link', { name: 'Tài khoản', exact: true }).click()
  await expect(page.getByText('page1@example.test')).toBeVisible()
  await expect(page.getByRole('img', { name: 'Email chưa xác thực' })).toHaveCount(0)
  await expect(page.getByRole('columnheader', { name: 'Xác thực email' })).toHaveCount(0)
  await expect(page.getByLabel('Xác thực email', { exact: true })).toHaveCount(0)
  await expect(page.getByLabel('Trạng thái truy cập', { exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'Trang sau' }).click()
  await expect(page.getByText('page2@example.test')).toBeVisible()
  await page.getByRole('searchbox', { name: 'Tìm theo email' }).fill('find@')
  await page.getByLabel('Vai trò', { exact: true }).selectOption('user')
  const search = page.getByRole('button', { name: 'Tìm kiếm', exact: true })
  await expect(search.locator('svg')).toBeVisible()
  await expect(search).toHaveText('')
  await search.click()
  const account = page.getByRole('rowheader', { name: 'find@example.test', exact: true })
  await expect(account.getByText('Đã khóa', { exact: true })).toBeVisible()
  await expect(account.getByRole('img', { name: 'Email chưa xác thực' })).toHaveText('!')
  expect(requests.at(-1)?.searchParams.get('email')).toBe('find@')
  expect(requests.at(-1)?.searchParams.get('page')).toBe('1')
  expect(requests.at(-1)?.searchParams.get('role')).toBe('user')
  expect(requests.at(-1)?.searchParams.has('email_verified')).toBe(false)
  expect(requests.at(-1)?.searchParams.has('access')).toBe(false)
  await expect(page.getByRole('button', { name: 'Trang sau' })).toBeDisabled()
  const { trigger, menu } = accountActionMenu(page, 'find@example.test')
  await trigger.press('ArrowDown')
  await expect(menu.getByRole('menuitem', { name: 'Mở khóa tài khoản' })).toBeFocused()
  await expect(menu.getByRole('menuitem')).toHaveCount(1)
  await page.keyboard.press('Escape')
  await expect(menu).toBeHidden()
  await expect(trigger).toBeFocused()
  await page.getByRole('button', { name: 'Bỏ lọc' }).click()
  await expect(page.getByText('page1@example.test')).toBeVisible()
  await expect(page.getByRole('searchbox', { name: 'Tìm theo email' })).toHaveValue('')
  expect(requests.at(-1)?.searchParams.has('role')).toBe(false)
})

test('system admin confirms account changes', async ({ page }) => {
  await fixture(page)
  const member = { id: 'member', email: 'member@example.test', role: 'user', email_verified: true, status: 'active' }
  let removed = false
  await page.route('**/admin/accounts?*', route => route.fulfill({ json: {
    items: removed ? [] : [member], has_next: false, viewer_role: 'system_admin',
  } }))
  await page.route('**/admin/accounts/member/access', async route => {
    expect(route.request().method()).toBe('PATCH')
    member.status = route.request().postDataJSON().banned ? 'banned' : 'active'
    await route.fulfill({ status: 204 })
  })
  await page.route('**/admin/accounts/member/role', async route => {
    member.role = route.request().postDataJSON().role
    await route.fulfill({ status: 204 })
  })
  await page.route('**/admin/accounts/member', async route => {
    expect(route.request().method()).toBe('DELETE')
    expect(route.request().postDataJSON().email).toBe(member.email)
    removed = true
    await route.fulfill({ status: 204 })
  })
  await page.goto('/admin/accounts')
  await expect(page.getByRole('button', { name: 'Mời người dùng', exact: true })).toHaveCount(0)
  const dialog = page.getByRole('dialog')
  const { trigger, menu } = accountActionMenu(page, member.email)
  for (const action of ['Khóa tài khoản', 'Mở khóa tài khoản', 'Cấp quyền admin', 'Thu hồi quyền admin']) {
    await trigger.click()
    await menu.getByRole('menuitem', { name: action, exact: true }).click()
    await expect(dialog).toContainText(member.email)
    await dialog.getByRole('button', { name: action, exact: true }).click()
    await expect(dialog).toBeHidden()
  }
  await trigger.click()
  await menu.getByRole('menuitem', { name: 'Xóa tài khoản' }).click()
  await expect(dialog).toContainText(member.email)
  await expect(dialog).toContainText('Lịch sử chat và tệp đã lưu được giữ lại')
  await expect(dialog.getByRole('button', { name: 'Hủy' })).toBeFocused()
  await dialog.getByRole('button', { name: 'Hủy' }).click()
  await expect(trigger).toBeFocused()
  expect(removed).toBe(false)
  await trigger.click()
  await menu.getByRole('menuitem', { name: 'Xóa tài khoản' }).click()
  await dialog.getByRole('button', { name: 'Xóa tài khoản' }).click()
  await expect(page.getByRole('rowheader', { name: member.email, exact: true })).toHaveCount(0)
})

test('account directory wraps long emails and keeps row actions reachable on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await fixture(page)
  const longEmail = 'account'.repeat(18) + '@example.test'
  await page.route('**/admin/accounts?*', route => route.fulfill({ json: {
    items: [
      { id: 'owner', email: 'owner@example.test', role: 'system_admin', email_verified: true, status: 'active' },
      { id: 'long', email: longEmail, role: 'user', email_verified: false, status: 'active' },
    ],
    has_next: false,
    viewer_role: 'system_admin',
  } }))
  await page.goto('/admin/accounts')
  const directory = page.getByRole('table', { name: 'Danh sách tài khoản' })
  await expect(page.getByRole('button', { name: 'Tìm kiếm', exact: true })).toBeVisible()
  await expect(directory.getByRole('rowheader', { name: longEmail, exact: true })).toBeVisible()
  expect(await directory.evaluate(table => table.scrollWidth <= table.clientWidth)).toBe(true)
  await expect(accountActionMenu(page, 'owner@example.test').trigger).toHaveCount(0)
  const { trigger, menu } = accountActionMenu(page, longEmail)
  await trigger.press('ArrowUp')
  await expect(menu.getByRole('menuitem', { name: 'Xóa tài khoản' })).toBeFocused()
  await page.keyboard.press('Home')
  await expect(menu.getByRole('menuitem', { name: 'Khóa tài khoản' })).toBeFocused()
  const bounds = await menu.boundingBox()
  expect(bounds).not.toBeNull()
  expect(bounds!.x).toBeGreaterThanOrEqual(0)
  expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(390)
  await page.keyboard.press('Escape')
  await expect(trigger).toBeFocused()
})

test('invite callback sets a password for its session and opens chat', async ({ page }) => {
  const mock = await fixture(page, { auth: false, denied: 403 })
  let updated = false
  await page.route('**/auth/v1/user', async route => {
    if (route.request().method() !== 'PUT') return route.fallback()
    expect(route.request().postDataJSON()).toMatchObject({ password: 'temporary-test-password' })
    updated = true
    await route.fallback()
  })
  await page.goto(mock.inviteUrl)
  await page.getByLabel('Mật khẩu mới', { exact: true }).fill('temporary-test-password')
  await page.getByLabel('Xác nhận mật khẩu', { exact: true }).fill('temporary-test-password')
  await page.getByRole('button', { name: 'Lưu mật khẩu' }).click()
  await expect(page).toHaveURL(/\/chat$/)
  expect(updated).toBe(true)
  await page.goto('/accept-invite')
  await expect(page.getByRole('alert')).toContainText('Liên kết mời không hợp lệ')
})

async function signIn(page: Page) {
  await page.getByLabel('Email', { exact: true }).fill('admin@gmail.com')
  await page.getByLabel('Mật khẩu', { exact: true }).fill('fixture-password')
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click()
}

async function sourceAction(page: Page, filename: string, label: string) {
  await page.getByRole('button', { name: `Thao tác với ${filename}`, exact: true }).click()
  const action = page.getByRole('menu', { name: `Thao tác với ${filename}`, exact: true }).getByRole('menuitem', { name: label, exact: true })
  await expect(action).toHaveAttribute('title', label)
  await action.click()
}

async function openAdd(page: Page, kind = 'file') {
  await page.getByRole('button', { name: '+ Thêm tài liệu', exact: true }).click()
  await page.getByRole('tab', { name: kind === 'url' ? 'Nhập URL' : 'Tải tệp lên', exact: true }).click()
  return page.getByRole('dialog')
}

async function filterByType(page: Page, type: 'file' | 'url') {
  await page.getByRole('button', { name: /^Bộ lọc/ }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Loại tài liệu', { exact: true }).selectOption(type)
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click()
}

test('retired notification bookmark opens sources without notification links or API requests on desktop and mobile', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/admin/notifications')
  await expect(page).toHaveURL(/\/admin\/sources$/)
  await expect(page.getByRole('heading', { name: 'Quản lý tài liệu', exact: true })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Thông báo', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '+ Thêm tài liệu', exact: true })).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: 'Mở điều hướng', exact: true }).click()
  const navigation = page.getByRole('dialog', { name: 'Điều hướng quản trị' })
  await expect(navigation.getByRole('link', { name: 'Thông báo', exact: true })).toHaveCount(0)
  await navigation.getByRole('link', { name: 'Quản lý tài liệu', exact: true }).click()
  await expect(navigation).toHaveCount(0)
  expect(mock.requests.some(request => new URL(request.url()).pathname.startsWith('/admin/source-change-notifications'))).toBe(false)
})

test('API mock: reference catalog, real detail request, filters and keyboard menu', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/admin/sources')
  await expect(page.getByRole('heading', { name: file.filename })).toBeVisible()
  await page.getByRole('button', { name: file.filename, exact: true }).click()
  const details = page.getByRole('dialog')
  await expect(details.getByText(file.id, { exact: true })).toBeVisible()
  await expect(details.getByText(/Phân loại|Đối tượng|Hướng dẫn học vụ|Sinh viên/)).toHaveCount(0)
  expect(mock.requests.some(request => new URL(request.url()).pathname.endsWith(file.id))).toBe(true)
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: file.filename, exact: true })).toBeFocused()
  await filterByType(page, 'file')
  await expect(page.getByRole('heading', { name: urlSource.filename })).toHaveCount(0)
  await expect(page.getByLabel('Điều kiện đang áp dụng')).toContainText('PDF / TXT')
  await page.getByRole('button', { name: 'Bỏ lọc Loại tài liệu' }).click()
  await expect(page.getByRole('heading', { name: urlSource.filename })).toBeVisible()
  await filterByType(page, 'url')
  await expect(page.getByRole('heading', { name: file.filename })).toHaveCount(0)
  await expect(page.getByRole('heading', { name: urlSource.filename })).toBeVisible()
  await page.getByRole('button', { name: /^Bộ lọc/ }).click()
  await expect(page.getByRole('dialog').getByText(/thông tin bổ sung|Phân loại|Đối tượng/i)).toHaveCount(0)
  await page.getByRole('button', { name: 'Xóa bộ lọc', exact: true }).click()
  await expect(page.getByRole('heading', { name: file.filename })).toBeVisible()
  const more = page.getByRole('button', { name: `Thao tác với ${file.filename}` })
  await more.focus(); await page.keyboard.press('ArrowDown')
  const items = page.getByRole('menu').getByRole('menuitem')
  await expect(items.first()).toBeFocused()
  await page.keyboard.press('End'); await expect(items.last()).toBeFocused()
  await expect(items.last()).toHaveText('Xóa vĩnh viễn')
  await page.keyboard.press('Escape'); await expect(more).toBeFocused()
})

test('downloads the stored PDF with its current filename and reports missing originals', async ({ page }) => {
  await fixture(page)
  const filename = 'Chương trình Marketing mới.pdf'
  const bytes = Buffer.from('%PDF-original fixture bytes')
  let available = true
  await page.route(`**/admin/knowledge-sources/${file.id}/file`, route => {
    expect(route.request().method()).toBe('GET')
    expect(route.request().headers().authorization).toMatch(/^Bearer /)
    return available ? route.fulfill({
      contentType: 'application/pdf',
      headers: {
        'Content-Disposition': `attachment; filename="source.pdf"; filename*=UTF-8''${encodeURIComponent(filename)}`,
        'Access-Control-Expose-Headers': 'Content-Disposition',
      },
      body: bytes,
    }) : route.fulfill({ status: 404, json: { detail: 'Source file not found' } })
  })
  await page.goto('/admin/sources')

  const button = page.getByRole('button', { name: `Tải tệp gốc · ${file.filename}`, exact: true })
  await expect(button).toBeVisible()
  await expect(page.getByRole('button', { name: `Tải tệp gốc · ${urlSource.filename}`, exact: true })).toHaveCount(0)
  const ready = page.waitForEvent('download')
  await button.click()
  const download = await ready
  expect(download.suggestedFilename()).toBe(filename)
  expect(await readFile((await download.path())!)).toEqual(bytes)

  available = false
  await sourceAction(page, file.filename, 'Tải tệp gốc')
  await expect(page.getByRole('alert')).toContainText('Không tìm thấy tệp gốc cho tài liệu này.')
})

for (const width of [1440, 390]) {
  test(`filename search reaches later pages, resets pagination and combines filters at ${width}px`, async ({ page }) => {
    const mock = await fixture(page, { many: true })
    await page.setViewportSize({ width, height: 844 })
    await page.emulateMedia({ reducedMotion: width === 390 ? 'reduce' : 'no-preference' })
    await page.goto('/admin/sources')
    const target = 'Tài liệu kiểm thử 47.pdf'
    await expect(page.getByRole('heading', { name: target, exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: 'Trang sau', exact: true }).click()
    await expect(page.getByText('Trang 2', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Trang sau', exact: true }).click()
    await expect(page.getByRole('heading', { name: target, exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Trang trước', exact: true }).click()
    await expect(page.getByText('Trang 2', { exact: true })).toBeVisible()
    await expect(page.getByRole('heading', { name: target, exact: true })).toHaveCount(0)
    const search = page.getByRole('searchbox', { name: 'Tìm theo tên file', exact: true })
    const clear = page.getByRole('button', { name: 'Xóa từ khóa tìm kiếm', exact: true })
    await search.fill('  KIỂM THỬ 47  ')
    await expect(page.getByText('Trang 1', { exact: true })).toBeVisible()
    await expect(page.getByRole('heading', { name: target, exact: true })).toBeVisible()
    await expect(page.getByText('Hiển thị 1 / 1 tài liệu', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Trang sau', exact: true })).toBeDisabled()
    const request = mock.requests.filter(request => new URL(request.url()).searchParams.has('filename')).at(-1)!
    expect(new URL(request.url()).searchParams.get('filename')).toBe('KIỂM THỬ 47')
    expect(new URL(request.url()).searchParams.get('offset')).toBe('0')
    await search.fill('KIỂM THỬ')
    await expect(page.getByText('Hiển thị 20 / 48 tài liệu', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Trang sau', exact: true }).click()
    await expect(page.getByText('Trang 2', { exact: true })).toBeVisible()
    await clear.click()
    await expect(page.getByText('Trang 1', { exact: true })).toBeVisible()
    await expect(page.getByText('Hiển thị 20 / 50 tài liệu', { exact: true })).toBeVisible()
    await expect(search).toBeFocused()
    await search.fill('  KIỂM THỬ 47  ')
    await expect(page.getByRole('heading', { name: target, exact: true })).toBeVisible()
    const typeRequest = page.waitForRequest(request => new URL(request.url()).searchParams.get('source_type') === 'file')
    await filterByType(page, 'file')
    await expect(page.getByRole('heading', { name: target, exact: true })).toBeVisible()
    const combined = new URL((await typeRequest).url())
    expect(Object.fromEntries(combined.searchParams)).toEqual({ filename: 'KIỂM THỬ 47', source_type: 'file', is_active: 'true', offset: '0', limit: '20' })
    const selectTarget = page.getByRole('checkbox', { name: `Chọn ${target}`, exact: true })
    await selectTarget.check()
    await page.getByRole('tab', { name: 'Tạm ngưng', exact: true }).click()
    await expect(page.getByText('Hiển thị 0 / 0 tài liệu', { exact: true })).toBeVisible()
    const pausedQuery = new URL(mock.requests.filter(request => new URL(request.url()).searchParams.get('is_active') === 'false').at(-1)!.url())
    expect(Object.fromEntries(pausedQuery.searchParams)).toEqual({ filename: 'KIỂM THỬ 47', source_type: 'file', is_active: 'false', offset: '0', limit: '20' })
    await expect(search).toHaveValue('  KIỂM THỬ 47  ')
    await page.getByRole('tab', { name: 'Đang sử dụng', exact: true }).click()
    await expect(selectTarget).toBeVisible()
    await expect(selectTarget).not.toBeChecked()
    await search.fill('không tìm thấy tên file')
    await expect(page.getByRole('heading', { name: 'Chưa có tài liệu trong danh sách này', exact: true })).toBeVisible()
    await expect(page.getByText('Hiển thị 0 / 0 tài liệu', { exact: true })).toBeVisible()
    await clear.click()
    await expect(search).toHaveValue('')
    await expect(search).toBeFocused()
    await expect(page.getByText('Hiển thị 20 / 49 tài liệu', { exact: true })).toBeVisible()
    await expect(page.getByRole('heading', { name: urlSource.filename, exact: true })).toHaveCount(0)
    await expect(page.getByLabel('Điều kiện đang áp dụng')).toContainText('PDF / TXT')
    await expect(clear).toBeDisabled()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await mkdir(reviewDir, { recursive: true })
    await page.screenshot({ path: join(reviewDir, `source-search-${width}.png`) })
    const add = await openAdd(page)
    await expect(add.getByText('Gợi ý đặt tên: ky-thuat-phan-mem_k32_chuong-trinh-dao-tao.pdf (không bắt buộc).', { exact: true })).toBeVisible()
    await page.screenshot({ path: join(reviewDir, `source-upload-naming-${width}.png`) })
    await add.getByLabel('Chọn tài liệu', { exact: true }).setInputFiles({ name: 'ten-khac.txt', mimeType: 'text/plain', buffer: Buffer.from('mock upload') })
    await add.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
    await expect(add).toHaveCount(0)
    expect(mock.requests.filter(request => new URL(request.url()).pathname === '/documents').at(-1)!.postDataBuffer()?.toString()).toContain('filename="ten-khac.txt"')
  })
}

test('API mock: file conflicts show the source, state and next action without closing the form', async ({ page }) => {
  await fixture(page)
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  await dialog.getByLabel('Chọn tài liệu', { exact: true }).setInputFiles({
    name: 'K26.pdf', mimeType: 'application/pdf', buffer: Buffer.from('same bytes'),
  })
  let detail = 'Duplicate file content (paused): old.pdf'
  await page.route('**/documents', route => route.fulfill({ status: 409, json: { detail } }))
  const submit = dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true })
  await submit.click()
  await expect(dialog.getByRole('alert')).toContainText('Trùng nội dung với “old.pdf” trong mục Tạm ngưng. Chọn “Mở lại”')
  detail = 'Duplicate file name (active): k26.pdf'
  await submit.click()
  await expect(dialog.getByRole('alert')).toContainText('Trùng tên với “k26.pdf” trong mục Đang sử dụng')
  await expect(dialog.getByRole('alert')).toContainText('“Thay file”')
  await expect(submit).toBeEnabled()
})

function uploadFile(name: string, content = name) {
  return { name, mimeType: name.endsWith('.pdf') ? 'application/pdf' : 'text/plain', buffer: Buffer.from(content) }
}

test('multi-upload sends one file per request, skips conflicts and retries only failures', async ({ page }) => {
  await fixture(page, { empty: true })
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  const picker = dialog.getByLabel('Chọn tài liệu', { exact: true })
  const files = ['a.pdf', 'b.txt', 'c.pdf']
  await picker.setInputFiles(files.map(name => uploadFile(name)))
  const received: string[] = []
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/documents', async route => {
    const body = route.request().postDataBuffer()!.toString()
    const names = Array.from(body.matchAll(/filename="([^"]+)"/g), match => match[1])
    expect(names).toHaveLength(1)
    received.push(names[0])
    if (names[0] === 'a.pdf') await gate
    if (names[0] === 'b.txt' && received.length === 2) {
      return route.fulfill({ status: 409, json: { detail: 'Duplicate file content (paused): old.txt' } })
    }
    await route.fallback()
  })
  await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
  await expect.poll(() => received.length).toBe(1)
  await expect(dialog.getByRole('status')).toContainText('Đang xử lý a.pdf')
  await expect(picker).toBeDisabled()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeVisible()
  expect(received).toEqual(['a.pdf'])
  release()
  await expect(dialog.getByRole('status')).toContainText('Đã thêm 2/3')
  await expect(dialog.getByRole('alert')).toContainText('Trùng nội dung với “old.txt”')
  expect(received).toEqual(files)
  await dialog.getByRole('button', { name: 'Thử lại các tệp lỗi' }).click()
  await expect(dialog).toHaveCount(0)
  expect(received).toEqual([...files, 'b.txt'])
  await expect(page.getByText('Đã thêm 3 tài liệu.')).toBeVisible()
  for (const name of files) await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
})

test('multi-upload mobile selection lets admins add, remove and skip invalid files', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 680 })
  const mock = await fixture(page, { empty: true })
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  const picker = dialog.getByLabel('Chọn tài liệu', { exact: true })
  await picker.setInputFiles([uploadFile('a.pdf'), uploadFile('b.txt'), uploadFile('b.TXT'), uploadFile('no.txt', ''), uploadFile('bad.doc')])
  await expect(dialog.getByText(/Đã bỏ qua tệp trùng tên/)).toBeVisible()
  await expect(dialog.getByRole('listitem')).toHaveCount(4)
  await dialog.getByRole('button', { name: 'Bỏ chọn b.txt', exact: true }).click()
  await picker.setInputFiles([uploadFile('c.txt'), uploadFile('x'.repeat(120) + '.pdf')])
  await expect(dialog.getByRole('listitem')).toHaveCount(5)
  await expect(dialog.getByText(/Tài liệu đang trống/)).toBeVisible()
  await expect(dialog.getByText('Chọn tài liệu PDF hoặc TXT.')).toBeVisible()
  const submit = dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true })
  await expect(submit).toBeInViewport()
  expect(await dialog.locator('.admin-dialog-body').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await mkdir(reviewDir, { recursive: true })
  await page.screenshot({ path: join(reviewDir, 'multi-upload-mobile.png') })
  await submit.click()
  await expect(dialog.getByRole('status')).toContainText('Đã thêm 3/5')
  await expect(submit).toBeDisabled()
  expect(mock.requests.filter(request => new URL(request.url()).pathname === '/documents')).toHaveLength(3)
  await dialog.getByRole('button', { name: 'Đóng', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'c.txt', exact: true })).toBeVisible()
})

test('multi-upload stops after current file and resumes without repeating it', async ({ page }) => {
  const mock = await fixture(page, { empty: true })
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  await dialog.getByLabel('Chọn tài liệu', { exact: true }).setInputFiles([uploadFile('first.txt'), uploadFile('last.txt')])
  let release!: () => void
  mock.hold(new Promise<void>(resolve => { release = resolve }))
  const posts = () => mock.requests.filter(request => new URL(request.url()).pathname === '/documents')
  await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
  await expect.poll(() => posts().length).toBe(1)
  await dialog.getByRole('button', { name: 'Dừng sau tệp này' }).click()
  release()
  const resume = dialog.getByRole('button', { name: 'Tiếp tục' })
  await expect(resume).toBeEnabled()
  expect(posts()).toHaveLength(1)
  await resume.click()
  await expect(dialog).toHaveCount(0)
  expect(posts()).toHaveLength(2)
  expect(posts()[1].postDataBuffer()?.toString()).toContain('filename="last.txt"')
})

test('multi-upload pauses on embedding limits and does not resend successful files', async ({ page }) => {
  await fixture(page, { empty: true })
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  const received: string[] = []
  await page.route('**/documents', async route => {
    received.push(route.request().postDataBuffer()!.toString().match(/filename="([^"]+)"/)![1])
    if (received.length === 2) return route.fulfill({ status: 503, json: { detail: 'Embedding rate limited' } })
    await route.fallback()
  })
  await dialog.getByLabel('Chọn tài liệu', { exact: true }).setInputFiles([uploadFile('1.pdf'), uploadFile('2.txt'), uploadFile('3.pdf')])
  await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
  await expect(dialog.getByRole('alert')).toContainText('giới hạn tần suất')
  expect(received).toEqual(['1.pdf', '2.txt'])
  await dialog.getByRole('button', { name: 'Tiếp tục' }).click()
  await expect(dialog).toHaveCount(0)
  expect(received).toEqual(['1.pdf', '2.txt', '2.txt', '3.pdf'])
})

test('multi-upload checks the limit per file and never queues an oversized PDF', async ({ page }) => {
  const mock = await fixture(page, { empty: true })
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  const picker = dialog.getByLabel('Chọn tài liệu', { exact: true })
  await picker.setInputFiles([
    { ...uploadFile('oversize.pdf'), buffer: Buffer.alloc(10 * 1024 * 1024 + 1) },
    uploadFile('good.txt'),
  ])
  await expect(dialog.getByRole('alert')).toContainText('vượt quá 10 MiB')
  await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
  await expect(dialog.getByRole('status')).toContainText('Đã thêm 1/2')
  const requests = mock.requests.filter(request => new URL(request.url()).pathname === '/documents')
  expect(requests).toHaveLength(1)
  expect(requests[0].postDataBuffer()?.toString()).toContain('filename="good.txt"')
})

test('multi-upload pauses after a network failure and discards unsent files on close', async ({ page }) => {
  await fixture(page)
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  let attempts = 0
  await page.route('**/documents', route => { attempts++; return route.abort() })
  await dialog.getByLabel('Chọn tài liệu', { exact: true }).setInputFiles([uploadFile('a.pdf'), uploadFile('b.txt')])
  await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
  await expect(dialog.getByRole('alert')).toContainText('Không kết nối')
  await expect(dialog.getByRole('status')).toContainText('tạm dừng')
  await dialog.getByRole('button', { name: 'Hủy', exact: true }).click()
  await expect(page.getByText(/Không kết nối được máy chủ/)).toHaveCount(0)
  await openAdd(page)
  await expect(dialog.getByRole('listitem')).toHaveCount(0)
  expect(attempts).toBe(1)
})

test('multi-upload caps the whole queue at ten unique files across selections', async ({ page }) => {
  const mock = await fixture(page, { empty: true })
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  const picker = dialog.getByLabel('Chọn tài liệu', { exact: true })
  const files = Array.from({ length: 11 }, (_, i) => uploadFile(`doc-${i}.txt`))
  await picker.setInputFiles(files)
  await expect(dialog.getByRole('alert')).toContainText('tối đa 10 tệp')
  const rows = dialog.getByRole('listitem')
  await expect(rows).toHaveCount(0)
  await picker.setInputFiles(files.slice(0, 9))
  await picker.setInputFiles(files.slice(9))
  await expect(rows).toHaveCount(9)
  await expect(dialog.getByRole('alert')).toContainText('tối đa 10 tệp')
  await picker.setInputFiles([uploadFile('DOC-0.TXT'), files[9]])
  await expect(rows).toHaveCount(10)
  await expect(dialog.getByRole('alert')).toContainText('trùng tên')
  await picker.setInputFiles(files[10])
  await expect(dialog.getByRole('alert')).toContainText('tối đa 10 tệp')
  await expect(rows.last()).toContainText('doc-9.txt')
  await dialog.getByRole('button', { name: 'Bỏ chọn doc-9.txt' }).click()
  await picker.setInputFiles(files[10])
  await expect(rows.last()).toContainText('doc-10.txt')
  await expect(dialog.getByRole('alert')).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  const posts = mock.requests.filter(request => new URL(request.url()).pathname === '/documents')
  expect(posts).toHaveLength(10)
  expect(posts.at(-1)!.postDataBuffer()?.toString()).toContain('filename="doc-10.txt"')
})

test('multi-upload accepts exactly 50 MiB, rejects another byte and frees space on removal', async ({ page }) => {
  const mock = await fixture(page, { empty: true })
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  const picker = dialog.getByLabel('Chọn tài liệu', { exact: true })
  // Build files in the browser to avoid transferring 50 MiB over the test protocol.
  await picker.evaluate((input: HTMLInputElement) => {
    const data = new DataTransfer()
    const blob = new Blob([new Uint8Array(10 * 1024 * 1024)])
    for (let i = 0; i < 5; i++) data.items.add(new File([blob], `file-${i}.pdf`, { type: 'application/pdf' }))
    input.files = data.files
    input.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await expect(dialog.getByText('Đã chọn 5/10 tệp · 50/50 MiB')).toBeVisible()
  await expect(dialog.getByRole('alert')).toHaveCount(0)
  const oneByte = uploadFile('extra.txt', 'a')
  await picker.setInputFiles(oneByte)
  await expect(dialog.getByRole('alert')).toContainText('vượt 50 MiB')
  await expect(dialog.getByRole('listitem')).toHaveCount(5)
  await expect(dialog.getByText('extra.txt')).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Bỏ chọn file-4.pdf' }).click()
  await picker.setInputFiles(oneByte)
  await expect(dialog.getByText('extra.txt')).toBeVisible()
  await expect(dialog.getByRole('alert')).toHaveCount(0)
  expect(mock.requests.filter(request => new URL(request.url()).pathname === '/documents')).toHaveLength(0)
})

test('OCR timeout isolates the slow file while other uploads finish', async ({ page }) => {
  await fixture(page, { empty: true })
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  await page.route('**/documents', async route => {
    if (route.request().postDataBuffer()?.toString().includes('slow.pdf')) {
      return route.fulfill({ status: 503, json: { detail: 'PDF OCR timed out' } })
    }
    await route.fallback()
  })
  await dialog.getByLabel('Chọn tài liệu', { exact: true }).setInputFiles([uploadFile('slow.pdf'), uploadFile('ok.pdf')])
  await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
  await expect(dialog.getByRole('status')).toContainText('Đã thêm 1/2')
  await expect(dialog.getByRole('alert')).toContainText('hết thời gian nhận dạng chữ')
  await expect(dialog.getByRole('button', { name: 'Thử lại các tệp lỗi' })).toBeEnabled()
})

test('missing OCR tools pause the queue and unreadable scans identify the page', async ({ page }) => {
  await fixture(page, { empty: true })
  await page.goto('/admin/sources')
  const dialog = await openAdd(page)
  let attempts = 0
  await page.route('**/documents', async route => {
    attempts++
    if (attempts === 1) return route.fulfill({ status: 503, json: { detail: 'PDF OCR requires both vie and eng Tesseract language data' } })
    if (attempts === 2) return route.fulfill({ status: 400, json: { detail: 'No text recognized by OCR on PDF page 17' } })
    await route.fallback()
  })
  await dialog.getByLabel('Chọn tài liệu', { exact: true }).setInputFiles([uploadFile('scan.pdf'), uploadFile('ok.pdf')])
  await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
  await expect(dialog.getByRole('alert')).toContainText('Tesseract')
  await expect(dialog.getByRole('status')).toContainText('tạm dừng')
  expect(attempts).toBe(1)
  await dialog.getByRole('button', { name: 'Tiếp tục' }).click()
  await expect(dialog.getByRole('alert')).toContainText('trang 17')
  await expect(dialog.getByRole('status')).toContainText('Đã thêm 1/2')
})

function captureDiagnostics(page: Page) {
  const messages: string[] = []
  page.on('console', message => {
    if (message.text().startsWith('[RAG]')) messages.push(message.type() + ' ' + message.text())
  })
  return messages
}

test('empty source guidance is specific to the active, paused and filtered lists', async ({ page }) => {
  await fixture(page, { empty: true })
  await page.goto('/admin/sources')
  const panel = page.getByRole('tabpanel')
  const hint = panel.getByText('Bạn có thể thêm tài liệu mới hoặc mở lại tài liệu trong mục “Tạm ngưng”.', { exact: true })
  await expect(hint).toBeVisible()
  await expect(panel).not.toContainText('URL VLU')
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(hint).toBeVisible()
  await page.getByRole('tab', { name: 'Tạm ngưng', exact: true }).click()
  await expect(panel.getByRole('heading', { name: 'Chưa có tài liệu trong danh sách này' })).toBeVisible()
  await expect(hint).toHaveCount(0)
  await page.getByRole('tab', { name: 'Đang sử dụng', exact: true }).click()
  await filterByType(page, 'file')
  await expect(panel.getByText('Thử thay đổi hoặc xóa bộ lọc.')).toBeVisible()
  await panel.getByRole('searchbox').fill('học phí')
  await expect(panel.getByText('Thử từ khóa khác, xóa từ khóa hoặc thay đổi bộ lọc.')).toBeVisible()
  await expect(hint).toHaveCount(0)
})

test('index and budget diagnostics use only DevTools and omit raw data', async ({ page }) => {
  await fixture(page)
  const messages = captureDiagnostics(page)
  let failure = false
  await page.route('**/admin/rag-health', route => route.fulfill(failure
    ? { status: 503, json: { detail: 'private provider details' } }
    : { json: { active: 3, chunks: 113, compatible_vectors: 113, warnings: [
        { filename: 'private-name.pdf', issues: ['major', 'code', 'cohort'] },
        { filename: 'private-file.pdf', issues: ['private-unknown-code'] },
      ] } }))
  await page.route('**/admin/openrouter-budget', route => route.fulfill({ json: {
    status: failure ? 'exhausted' : 'available', remaining_usd: 0.44,
  } }))
  await page.goto('/admin/sources')
  await expect.poll(() => messages.join(' ')).toContain('warning [RAG] rag-health · warnings[0] · major — chưa xác định được ngành')
  await expect.poll(() => messages.join(' ')).toContain('warnings[1] · Cảnh báo chưa xác định')
  expect(messages.join(' ')).not.toMatch(/OpenRouter|error |private|0[.,]44/)
  await expect(page.getByRole('button', { name: 'Kiểm tra kho' })).toHaveCount(0)
  await expect(page.locator('body')).not.toContainText(/Chỉ mục ·|Hạn mức còn lại|chưa xác định được ngành|Cảnh báo chưa xác định/)
  failure = true
  await page.getByRole('button', { name: 'Tải lại danh sách' }).click()
  await expect.poll(() => messages).toContain('error [RAG] rag-health · HTTP 503')
  await expect.poll(() => messages.join(' ')).toContain('error [RAG] OpenRouter · exhausted')
  expect(messages.join(' ')).not.toMatch(/private|0[.,]44/)
  await expect(page.getByRole('heading', { name: file.filename })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(page.locator('body')).not.toContainText(/Đã hết hạn mức|HTTP 503|private provider details/)
})

for (const kind of ['pdf', 'txt', 'url']) {
  test(`API mock: ${kind} upload validation, pending state, retry and list update`, async ({ page }) => {
    const mock = await fixture(page, { empty: true })
    const messages = captureDiagnostics(page)
    await page.goto('/admin/sources')
    const dialog = await openAdd(page, kind)
    if (kind === 'url') await dialog.getByLabel('Địa chỉ liên kết').fill('https://www.vlu.edu.vn/new-source')
    else {
      await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
      await expect(dialog.getByRole('alert')).toContainText('Hãy chọn tài liệu')
      await dialog.getByLabel('Chọn tài liệu', { exact: true }).setInputFiles({ name: `new.${kind}`, mimeType: kind === 'pdf' ? 'application/pdf' : 'text/plain', buffer: Buffer.from('isolated fixture') })
    }
    await expect(dialog.getByText(/Thông tin bổ sung|Phân loại|Đối tượng/)).toHaveCount(0)
    mock.failMutations(503)
    let release!: () => void
    mock.hold(new Promise<void>(resolve => { release = resolve }))
    await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
    await expect(dialog.getByRole('status')).toContainText('Đang xử lý tài liệu')
    await expect(dialog.getByRole('button', { name: 'Đang xử lý…', exact: true })).toBeDisabled()
    await expect(dialog.getByRole('button', { name: 'Đóng hộp thoại' })).toBeDisabled()
    release(); await expect(dialog.getByRole('alert')).toContainText('Dịch vụ tạm thời chưa sẵn sàng.')
    mock.hold(); mock.failMutations(0)
    await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
    await expect(dialog).toHaveCount(0)
    await expect(page.getByRole('heading', { name: kind === 'url' ? 'new-source' : `new.${kind}`, exact: true })).toBeVisible()
    if (kind === 'pdf') {
      await expect.poll(() => messages.join(' ')).toContain('warning [RAG] rag-health · warnings[0] · code — chưa đọc được mã ngành · cohort')
      await expect.poll(() => messages.join(' ')).toContain('warning [RAG] OpenRouter · low')
      expect(messages.join(' ')).not.toMatch(/new\.pdf|0[.,]05/)
      await expect(page.locator('.admin-source-health')).toHaveCount(0)
      await expect(page.locator('body')).not.toContainText(/Sắp hết hạn mức|tài liệu cần kiểm tra|chưa đọc được mã ngành/)
    }
    const request = mock.requests.filter(request => request.method() === 'POST').at(-1)!
    if (kind === 'url') expect(request.postDataJSON()).toEqual({ url: 'https://www.vlu.edu.vn/new-source' })
    else {
      const body = request.postDataBuffer()?.toString()
      expect(body).toContain(`name="file"; filename="new.${kind}"`)
      expect(body).not.toMatch(/name="(?:category|audience)"/)
    }
  })
}

test('API mock: pause files and URLs, replace paused files, and hide retired actions', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/admin/sources')
  for (const source of [file, urlSource]) {
    await sourceAction(page, source.filename, 'Tạm ngưng')
    await expect(page.getByRole('dialog').getByRole('heading', { name: 'Tạm ngưng tài liệu?', exact: true })).toBeVisible()
    await expect(page.getByRole('dialog')).toContainText('câu trả lời đã lưu được giữ nguyên')
    expect(mock.requests.filter(request => request.url().endsWith('/status'))).toHaveLength(source === file ? 0 : 1)
    await page.getByRole('dialog').getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(page.getByText('Đã tạm ngưng 1 tài liệu.', { exact: true })).toBeVisible()
    const request = mock.requests.filter(request => request.url().endsWith('/status')).at(-1)!
    expect(request.url()).toContain(`/${source.id}/status`)
    expect(request.postDataJSON()).toEqual({ is_active: false })
    await expect(page.getByRole('heading', { name: source.filename, exact: true })).toHaveCount(0)
  }
  await expect(page.getByText('Hiển thị 0 / 0 tài liệu', { exact: true })).toBeVisible()
  await page.getByRole('tab', { name: 'Tạm ngưng', exact: true }).click()
  await expect(page.getByText('Hiển thị 2 / 2 tài liệu', { exact: true })).toBeVisible()
  let filename = file.filename
  for (const kind of ['pdf', 'txt']) {
    await sourceAction(page, filename, 'Thay file')
    const dialog = page.getByRole('dialog')
    await expect(dialog).toContainText('Thay file giữ nguyên trạng thái tạm ngưng')
    await dialog.getByLabel('Tài liệu thay thế', { exact: true }).setInputFiles({ name: `revised.${kind}`, mimeType: kind === 'pdf' ? 'application/pdf' : 'text/plain', buffer: Buffer.from('fixture') })
    mock.failMutations(503)
    await dialog.getByRole('button', { name: 'Thay file', exact: true }).click()
    await expect(dialog.getByRole('alert')).toBeVisible()
    mock.failMutations(0)
    await dialog.getByRole('button', { name: 'Thay file', exact: true }).click()
    await expect(dialog).toHaveCount(0)
    filename = `revised.${kind}`
    await expect(page.getByRole('heading', { name: filename, exact: true })).toBeVisible()
  }
  const panel = page.getByRole('tabpanel')
  await expect(panel.getByRole('checkbox').first()).toBeVisible()
  await expect(panel.getByRole('button', { name: 'Mở lại', exact: true })).toBeDisabled()
  await expect(page.getByRole('heading', { name: urlSource.filename, exact: true })).toBeVisible()
  await page.getByRole('button', { name: `Thao tác với ${urlSource.filename}`, exact: true }).click()
  await expect(page.getByRole('menuitem', { name: 'Mở trang gốc', exact: true })).toBeVisible()
  await expect(page.getByRole('menuitem', { name: /Cập nhật từ liên kết|Bật lại|Tạm ngưng/ })).toHaveCount(0)
  await page.keyboard.press('Escape')
  expect(mock.requests.filter(request => /\/(status|refresh)$/.test(request.url())).map(request => request.postDataJSON())).toEqual([
    { is_active: false }, { is_active: false },
  ])
  await page.getByRole('tab', { name: 'Đang sử dụng', exact: true }).click()
  await expect(page.getByRole('heading', { name: filename, exact: true })).toHaveCount(0)
  await expect(page.getByRole('heading', { name: urlSource.filename, exact: true })).toHaveCount(0)
})

test('API mock: paused row selection, confirmed delete and resume preserve scroll', async ({ page }) => {
  const mock = await fixture(page, { many: true })
  await page.goto('/admin/sources')
  const panel = page.getByRole('tabpanel')
  const dialog = page.getByRole('dialog')
  const remove = panel.getByRole('button', { name: 'Xóa', exact: true })
  await expect(remove).toHaveCount(0)
  await panel.getByRole('checkbox').first().check()
  await panel.getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
  await dialog.getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await page.getByRole('tab', { name: 'Tạm ngưng', exact: true }).click()
  const rows = panel.locator('.admin-source-row')
  await expect(rows).toHaveCount(20)
  await expect(remove).toBeDisabled()
  const main = page.locator('.admin-main')
  const scroll = () => main.evaluate(el => el.scrollTop)
  await main.evaluate(el => { el.scrollTop = 650 })
  const before = await scroll()
  expect(before).toBeGreaterThan(500)
  await rows.nth(6).locator('.admin-source-meta').click()
  await expect(rows.nth(6).getByRole('checkbox')).toBeChecked()
  await rows.nth(7).locator('.admin-source-name').click()
  await expect(rows.nth(7).getByRole('checkbox')).toBeChecked()
  await rows.nth(7).getByRole('checkbox').uncheck()
  await rows.nth(7).locator('.admin-file-badge').click()
  await expect(panel.getByText('Đã chọn 2')).toBeVisible()
  await remove.click()
  await dialog.getByRole('button', { name: 'Hủy', exact: true }).click()
  const deletes = () => mock.requests.filter(r => r.method() === 'DELETE')
  expect(deletes()).toHaveLength(0)
  await remove.click()
  await dialog.getByRole('button', { name: 'Xóa vĩnh viễn' }).click()
  await expect(rows).toHaveCount(18)
  expect(deletes()).toHaveLength(2)
  expect(deletes().every(r => r.url().endsWith('?paused_only=true'))).toBeTruthy()
  expect(await scroll()).toBeGreaterThan(before - 80)
  await rows.nth(7).locator('.admin-source-meta').click()
  await panel.getByRole('button', { name: 'Mở lại', exact: true }).click()
  await expect(rows).toHaveCount(17)
  expect(await scroll()).toBeGreaterThan(before - 80)
})

test('API mock: paused bulk delete retries only failed IDs after a new confirmation', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/admin/sources')
  const panel = page.getByRole('tabpanel')
  const dialog = page.getByRole('dialog')
  await panel.getByRole('checkbox').first().check()
  await panel.getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
  await dialog.getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
  await expect(panel.getByText('Hiển thị 0 / 0 tài liệu')).toBeVisible()
  await page.getByRole('tab', { name: 'Tạm ngưng', exact: true }).click()
  await page.route('**/admin/knowledge-sources/' + file.id + '?paused_only=true',
    route => route.fulfill({ status: 503, json: { detail: 'unavailable' } }), { times: 1 })
  await panel.getByRole('checkbox').first().check()
  await panel.getByRole('button', { name: 'Xóa', exact: true }).click()
  await dialog.getByRole('button', { name: 'Xóa vĩnh viễn' }).click()
  await expect(page.getByRole('alert')).toContainText(file.filename)
  await expect(panel.getByRole('checkbox', { name: 'Chọn ' + file.filename })).toBeChecked()
  await page.getByRole('button', { name: 'Thử lại các mục lỗi' }).click()
  await expect(dialog).not.toContainText(urlSource.filename)
  await dialog.getByRole('button', { name: 'Xóa vĩnh viễn' }).click()
  await expect(panel.getByText('Hiển thị 0 / 0 tài liệu')).toBeVisible()
  expect(mock.requests.filter(r => r.method() === 'DELETE' && r.url().includes(urlSource.id))).toHaveLength(1)
})

test('API mock: notify before reopening a source requiring OpenRouter embedding', async ({ page }) => {
  const mock = await fixture(page, { tabSamples: true })
  await page.goto('/admin/sources')
  await page.getByRole('tab', { name: 'Tạm ngưng', exact: true }).click()
  const panel = page.getByRole('tabpanel')
  const checkbox = panel.getByRole('checkbox', { name: 'Chọn Thông tin tuyển sinh 2025' })
  await checkbox.check()
  await expect(panel.getByText(/gửi văn bản của 1 tài liệu đã chọn tới OpenRouter/)).toBeVisible()
  expect(mock.requests.some(request => request.url().endsWith('/status'))).toBe(false)
  await panel.getByRole('button', { name: 'Mở lại', exact: true }).click()
  await expect(page.getByText('Đã mở lại 1 tài liệu.', { exact: true })).toBeVisible()
  await expect(checkbox).toHaveCount(0)
})

test('API mock: reopen selected paused sources with one click and retry only failures', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/admin/sources')
  const panel = page.getByRole('tabpanel')
  await panel.getByRole('checkbox', { name: 'Chọn tất cả tài liệu trên trang này' }).check()
  await panel.getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
  await expect(panel.getByText('Hiển thị 0 / 0 tài liệu')).toBeVisible()

  const pausedTab = page.getByRole('tab', { name: 'Tạm ngưng', exact: true })
  await pausedTab.click()
  const resume = panel.getByRole('button', { name: 'Mở lại', exact: true })
  await expect(resume).toBeDisabled()
  await expect(resume).toHaveCSS('background-color', 'rgb(22, 112, 68)')
  for (const source of [file, urlSource]) {
    await panel.getByRole('checkbox', { name: 'Chọn ' + source.filename, exact: true }).check()
  }
  mock.failStatus(urlSource.filename, 503)
  await resume.click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByText('Đã mở lại 1 tài liệu.', { exact: true })).toBeVisible()
  await expect(page.getByRole('alert')).toContainText(urlSource.filename)
  await expect(panel.getByRole('checkbox', { name: 'Chọn ' + urlSource.filename, exact: true })).toBeChecked()
  await expect(panel.getByRole('heading', { name: file.filename, exact: true })).toHaveCount(0)
  await expect(pausedTab).toBeFocused()

  mock.failStatus(urlSource.filename, 0)
  await page.getByRole('button', { name: 'Thử lại các mục lỗi', exact: true }).click()
  await expect(panel.getByText('Hiển thị 0 / 0 tài liệu')).toBeVisible()
  const reopened = mock.requests.filter(request => request.url().endsWith('/status') && request.postDataJSON().is_active)
  expect(reopened).toHaveLength(3)
  expect(reopened.filter(request => request.url().includes(file.id))).toHaveLength(1)
  expect(reopened.filter(request => request.url().includes(urlSource.id))).toHaveLength(2)
  await page.getByRole('tab', { name: 'Đang sử dụng', exact: true }).click()
  for (const source of [file, urlSource]) {
    await expect(panel.getByRole('heading', { name: source.filename, exact: true })).toBeVisible()
  }
})

test('API mock: bulk status only affects the current page, keeps failures for retry and recovers an empty last page', async ({ page }) => {
  const mock = await fixture(page, { many: true })
  await page.goto('/admin/sources')
  const panel = page.getByRole('tabpanel')
  const next = panel.getByRole('button', { name: 'Trang sau', exact: true })
  const all = panel.getByRole('checkbox', { name: 'Chọn tất cả tài liệu trên trang này', exact: true })
  const failed = 'Tài liệu kiểm thử 47.pdf'
  const statusRequests = () => mock.requests.filter(request => request.url().endsWith('/status'))
  await expect(page.getByRole('tab', { name: 'Đang sử dụng', selected: true })).toBeVisible()
  await panel.getByRole('checkbox', { name: `Chọn ${file.filename}`, exact: true }).check()
  await expect(all).toHaveJSProperty('indeterminate', true)
  await next.click()
  await next.click()
  await expect(panel.getByText('Hiển thị 10 / 50 tài liệu', { exact: true })).toBeVisible()
  await expect(all).not.toBeChecked()
  await all.check()
  await expect(panel.getByText('Đã chọn 10', { exact: true })).toBeVisible()
  await expect(panel.getByRole('checkbox', { checked: true })).toHaveCount(11)
  await expect(panel.getByRole('button', { name: 'Xóa vĩnh viễn', exact: true })).toHaveCount(0)

  mock.failStatus(failed, 503)
  await panel.getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText(failed)
  await expect(page.getByRole('alert')).toContainText('Dịch vụ tạm thời chưa sẵn sàng')
  await expect(page.getByText('Đã tạm ngưng 9 tài liệu.', { exact: true })).toBeVisible()
  await expect(panel.getByText('Hiển thị 1 / 41 tài liệu', { exact: true })).toBeVisible()
  await expect(panel.getByRole('checkbox', { name: `Chọn ${failed}`, exact: true })).toBeChecked()
  expect(statusRequests()).toHaveLength(10)
  expect(statusRequests().every(request => request.postDataJSON().is_active === false && !request.url().includes(file.id))).toBe(true)

  mock.failStatus(failed, 0)
  await page.getByRole('button', { name: 'Thử lại các mục lỗi', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(panel.getByText('Trang 2', { exact: true })).toBeVisible()
  await expect(panel.getByText('Hiển thị 20 / 40 tài liệu', { exact: true })).toBeVisible()
  expect(statusRequests()).toHaveLength(11)
  await all.check()
  await page.getByRole('tab', { name: 'Tạm ngưng', exact: true }).click()
  await expect(panel.getByText('Trang 1', { exact: true })).toBeVisible()
  await expect(panel.getByText('Hiển thị 10 / 10 tài liệu', { exact: true })).toBeVisible()
  await expect(panel.getByRole('checkbox').first()).toBeVisible()
  await expect(panel.getByRole('button', { name: 'Mở lại', exact: true })).toBeDisabled()
  expect(statusRequests()).toHaveLength(11)
  await page.getByRole('tab', { name: 'Đang sử dụng', exact: true }).click()
  await expect(panel.getByText('Hiển thị 20 / 40 tài liệu', { exact: true })).toBeVisible()
})

test('API mock: opens the stored URL and confirms document deletion', async ({ page }) => {
  const mock = await fixture(page)
  await page.goto('/admin/sources')
  await page.getByRole('button', { name: `Thao tác với ${file.filename}`, exact: true }).click()
  await expect(page.getByRole('menu').getByRole('menuitem', { name: 'Mở bản gốc', exact: true })).toHaveCount(0)
  await expect(page.getByRole('menu').getByRole('menuitem', { name: 'Sửa thông tin', exact: true })).toHaveCount(0)
  await page.keyboard.press('Escape')
  await page.evaluate(() => {
    window.open = (url, target, features) => {
      document.documentElement.dataset.openedSource = JSON.stringify({ url, target, features })
      return null
    }
  })
  await sourceAction(page, urlSource.filename, 'Mở trang gốc')
  expect(JSON.parse(await page.evaluate(() => document.documentElement.dataset.openedSource!))).toEqual({ url: urlSource.source_url, target: '_blank', features: 'noopener,noreferrer' })
  expect(mock.requests.some(request => request.url().endsWith('/original'))).toBe(false)
  await sourceAction(page, file.filename, 'Xóa vĩnh viễn')
  await expect(page.getByRole('button', { name: 'Giữ lại' })).toBeFocused()
  await page.keyboard.press('Escape')
  expect(mock.requests.filter(request => request.method() === 'DELETE')).toHaveLength(0)
  await sourceAction(page, file.filename, 'Xóa vĩnh viễn')
  mock.failMutations(503)
  await page.getByRole('dialog').getByRole('button', { name: 'Xóa tài liệu', exact: true }).click()
  await expect(page.getByRole('dialog').getByRole('alert')).toBeVisible()
  mock.failMutations(0)
  await page.getByRole('dialog').getByRole('button', { name: 'Xóa tài liệu', exact: true }).click()
  await expect(page.getByRole('heading', { name: file.filename })).toHaveCount(0)
})

test('API mock: loading and safe list errors, URL validation, 401/403 remove controls', async ({ browser }) => {
  for (const status of [401, 403]) {
    const page = await browser.newPage()
    const mock = await fixture(page)
    mock.failLists(503)
    await page.goto('http://127.0.0.1:5178/admin/sources')
    await expect(page.getByRole('alert')).toBeVisible()
    mock.failLists(0); await page.getByRole('button', { name: 'Thử tải lại' }).click()
    const dialog = await openAdd(page, 'url')
    await dialog.getByLabel('Địa chỉ liên kết').fill('https://example.com/test')
    await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
    await expect(dialog.getByRole('alert')).toContainText('Dùng URL HTTPS thuộc')
    await dialog.getByLabel('Địa chỉ liên kết').fill('https://www.vlu.edu.vn/new-source')
    mock.failMutations(status)
    await dialog.getByRole('button', { name: 'Thêm tài liệu', exact: true }).click()
    if (status === 401) {
      await expect(page.getByRole('heading', { name: 'Phiên đăng nhập đã hết hạn' })).toBeVisible()
    } else {
      await expect(page).toHaveURL(/\/chat$/)
    }
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await page.close()
  }
})

test('guest redirected and expired session can log in again without the admin layout', async ({ browser }) => {
  for (const denied of [0, 401]) {
    const page = await browser.newPage()
    const mock = await fixture(page, { auth: denied !== 0, denied })
    await page.goto('http://127.0.0.1:5178/admin/sources')
    if (!denied) { await expect(page).toHaveURL(/\/login$/); expect(mock.requests).toHaveLength(0) }
    if (denied === 401) {
      await expect(page.getByRole('heading', { name: 'Phiên đăng nhập đã hết hạn' })).toBeVisible()
      await page.getByRole('button', { name: 'Đăng nhập lại' }).click()
      await expect(page).toHaveURL(/\/login$/)
    }
    await expect(page).not.toHaveTitle(/admin/i)
    await page.close()
  }
})

test('ordinary user opening any admin URL stays out of the admin layout and returns to chat', async ({ page }) => {
  const mock = await fixture(page, { denied: 403 })
  let release!: () => void
  mock.holdPermission(new Promise<void>(resolve => { release = resolve }))
  await page.goto('/admin/sources?type=file#list')
  await expect(page.getByText('Đang xác nhận quyền truy cập…', { exact: true })).toBeVisible()
  await expect(page).not.toHaveTitle(/admin/i)
  await expect(page.locator('a[href^="/admin"]')).toHaveCount(0)
  release()
  await expect(page).toHaveURL(/\/chat$/)

  for (const path of ['/admin', '/admin/notifications', '/admin/unknown']) {
    await page.goto(path)
    await expect(page).toHaveURL(/\/chat$/)
    await expect(page).not.toHaveTitle(/admin/i)
    await expect(page.locator('a[href^="/admin"]')).toHaveCount(0)
  }
  expect(mock.requests.some(request => new URL(request.url()).pathname.startsWith('/admin'))).toBe(false)
})

test('ordinary user signing in after opening an admin URL goes directly to chat', async ({ page }) => {
  const mock = await fixture(page, { auth: false, denied: 403 })
  await page.goto('/admin/sources')
  await expect(page).toHaveURL(/\/login$/)
  await expect(page).not.toHaveTitle(/admin/i)
  await signIn(page)
  await expect(page).toHaveURL(/\/chat$/)
  expect(mock.requests.some(request => new URL(request.url()).pathname.startsWith('/admin'))).toBe(false)
})

test('admin opening chat is redirected before chat or history mount, including after token refresh', async ({ page }) => {
  const mock = await fixture(page)
  let release!: () => void
  mock.holdPermission(new Promise<void>(resolve => { release = resolve }))
  await page.goto('/chat')
  await expect(page.getByText('Đang xác nhận quyền truy cập…', { exact: true })).toBeVisible()
  await expect(page.getByRole('textbox', { name: 'Câu hỏi của bạn' })).toHaveCount(0)
  expect(mock.requests.some(request => new URL(request.url()).pathname.startsWith('/conversations'))).toBe(false)
  release()
  await expect(page).toHaveURL(/\/admin$/)
  await mock.refreshSession()
  await expect(page.getByRole('heading', { name: 'Tổng quan', exact: true })).toBeVisible()
  await page.goto('/chat')
  await expect(page).toHaveURL(/\/admin$/)
  expect(mock.requests.some(request => new URL(request.url()).pathname.startsWith('/conversations') || new URL(request.url()).pathname.startsWith('/questions'))).toBe(false)
})


test('API mock: admin and ordinary chat user can retry logout and cannot reopen protected content', async ({ browser }) => {
  for (const denied of [0, 403]) {
    const page = await browser.newPage()
    await fixture(page, { denied })
    let failLogout = true
    await page.route('http://127.0.0.1:48081/**/logout*', route => {
      const status = failLogout ? 400 : 204
      failLogout = false
      return status === 204 ? route.fulfill({ status }) : route.fulfill({ status, json: { message: 'fixture logout error' } })
    })
    await page.goto(`http://127.0.0.1:5178/${denied ? 'chat' : 'admin'}`)
    await page.getByRole('button', { name: 'Đăng xuất', exact: true }).click()
    await expect(page.getByRole('alert')).toContainText('Không thể đăng xuất.')
    await expect(page.getByRole('button', { name: 'Đăng xuất', exact: true })).toBeEnabled()
    await page.getByRole('button', { name: 'Đăng xuất', exact: true }).click()
    await expect(page).toHaveURL(/\/$/)
    expect(await page.evaluate(() => localStorage.getItem('sb-127-auth-token'))).toBeNull()
    await page.goto('http://127.0.0.1:5178/admin')
    await expect(page).toHaveURL(/\/login$/)
    await expect(page.getByRole('heading', { name: 'Tổng quan', exact: true })).toHaveCount(0)
    await page.close()
  }
})


test('login waits for backend permission, sends admin to admin and ordinary user to chat', async ({ browser }) => {
  for (const denied of [0, 403]) {
    const page = await browser.newPage()
    const mock = await fixture(page, { auth: false, denied })
    let release!: () => void
    mock.holdPermission(new Promise<void>(resolve => { release = resolve }))
    await page.goto('http://127.0.0.1:5178/login')
    await signIn(page)
    await expect(page.getByText('Đang xác nhận quyền truy cập…', { exact: true })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Tổng quan', exact: true })).toHaveCount(0)
    expect(mock.requests.filter(request => new URL(request.url()).pathname === '/conversations')).toHaveLength(0)
    release()
    await expect(page).toHaveURL(denied ? /\/chat$/ : /\/admin$/)
    await expect(page.getByRole('heading', { name: denied ? 'Bạn cần tìm thông tin gì tại Văn Lang?' : 'Tổng quan', exact: true })).toBeVisible()
    if (denied) await expect(page.getByRole('link', { name: 'Mở trang quản trị' })).toHaveCount(0)
    await page.close()
  }
})

test('permission network and 5xx errors stay on login with retry instead of assuming ordinary user', async ({ browser }) => {
  for (const status of [503, 'network'] as const) {
    const page = await browser.newPage()
    const mock = await fixture(page, { auth: false })
    mock.failPermission(status)
    await page.goto('http://127.0.0.1:5178/login')
    await signIn(page)
    await expect(page.getByRole('heading', { name: 'Chưa thể xác nhận quyền truy cập' })).toBeVisible()
    await expect(page).toHaveURL(/\/login$/)
    expect(mock.requests.some(request => new URL(request.url()).pathname === '/conversations')).toBe(false)
    mock.failPermission(0)
    await page.getByRole('button', { name: 'Thử lại', exact: true }).click()
    await expect(page).toHaveURL(/\/admin$/)
    await page.close()
  }
})

test('default route resolves role and admin login overrides an explicit chat return route', async ({ browser }) => {
  for (const denied of [0, 403]) {
    const page = await browser.newPage()
    await fixture(page, { denied })
    await page.goto('http://127.0.0.1:5178/')
    await expect(page).toHaveURL(denied ? /\/chat$/ : /\/admin$/)
    await page.reload()
    await expect(page).toHaveURL(denied ? /\/chat$/ : /\/admin$/)
    await expect(page.getByRole('heading', { name: denied ? 'Bạn cần tìm thông tin gì tại Văn Lang?' : 'Tổng quan', exact: true })).toBeVisible()
    await page.close()
  }
  const page = await browser.newPage()
  await fixture(page, { auth: false })
  await page.goto('http://127.0.0.1:5178/chat')
  await expect(page).toHaveURL(/\/login$/)
  await signIn(page)
  await expect(page).toHaveURL(/\/admin$/)
  await expect(page.getByRole('heading', { name: 'Tổng quan', exact: true })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Tổng quan', exact: true })).toBeVisible()
  await expect(page).toHaveURL(/\/admin$/)
  await page.close()
})

for (const width of [1440, 390]) {
  test(`Home draft login routes Admin to the overview, hides chat links and logout clears draft at ${width}px`, async ({ page }) => {
    const mock = await fixture(page, { auth: false })
    await page.setViewportSize({ width, height: 844 })
    await page.goto('/')
    await page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true }).fill('Câu nháp trước khi đăng nhập Admin')
    await page.getByRole('button', { name: 'Đăng nhập để gửi', exact: true }).click()
    await page.getByRole('button', { name: 'Tiếp tục bằng email', exact: true }).click()
    await signIn(page)
    await expect(page).toHaveURL(/\/admin$/)
    await expect(page.getByRole('heading', { name: 'Tổng quan', exact: true })).toBeVisible()
    await expect(page.getByRole('link', { name: 'Về trò chuyện', exact: true })).toHaveCount(0)
    if (width === 390) {
      await page.getByRole('button', { name: 'Mở điều hướng', exact: true }).click()
      await expect(page.getByRole('dialog').getByRole('link', { name: 'Về trò chuyện', exact: true })).toHaveCount(0)
    }
    await page.getByRole('button', { name: 'Đăng xuất', exact: true }).filter({ visible: true }).click()
    await expect(page).toHaveURL(/\/$/)
    await expect(page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })).toHaveValue('')
    expect(await page.evaluate(() => sessionStorage.getItem('vlu.pending-chat-question'))).toBeNull()
    await page.reload()
    await expect(page).toHaveURL(/\/$/)
    await expect(page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })).toHaveValue('')
    expect(mock.requests.some(request => /^\/(conversations|questions)(\/|$)/.test(new URL(request.url()).pathname))).toBe(false)
  })
}

for (const width of [1440, 390]) {
  test(`Google callback routes Admin by backend permission before mounting chat at ${width}px`, async ({ page }) => {
    const mock = await fixture(page, { auth: false })
    await page.setViewportSize({ width, height: 844 })
    await page.goto('/')
    await page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true }).fill('Câu nháp Google của Admin')
    await page.getByRole('button', { name: 'Đăng nhập để gửi', exact: true }).click()
    expect(mock.oauthRequests).toHaveLength(0)
    await page.getByRole('button', { name: 'Tiếp tục bằng Google', exact: true }).click()
    await expect(page).toHaveURL(/\/admin$/)
    await expect(page.getByRole('heading', { name: 'Tổng quan', exact: true })).toBeVisible()
    await expect(page.getByRole('dialog', { name: 'Đăng nhập hoặc đăng ký', exact: true })).toHaveCount(0)
    expect(mock.oauthRequests).toHaveLength(1)
    expect(mock.requests.some(request => /^\/(questions|conversations)(\/|$)/.test(new URL(request.url()).pathname))).toBe(false)
  })

  test(`authenticated User and Admin never see the Home login prompt at ${width}px`, async ({ browser }) => {
    for (const denied of [0, 403]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } })
      const mock = await fixture(page, { denied })
      await page.goto('http://127.0.0.1:5178/')
      await expect(page).toHaveURL(denied ? /\/chat$/ : /\/admin$/)
      await expect(page.getByRole('heading', { name: denied ? 'Bạn cần tìm thông tin gì tại Văn Lang?' : 'Tổng quan', exact: true })).toBeVisible()
      await expect(page.getByRole('dialog', { name: 'Đăng nhập hoặc đăng ký', exact: true })).toHaveCount(0)
      expect(mock.oauthRequests).toHaveLength(0)
      await page.close()
    }
  })
}

for (const failure of [503, 'network', 401] as const) {
  test(`direct chat blocks mount on permission ${failure} and can recover`, async ({ page }) => {
    const mock = await fixture(page)
    mock.failPermission(failure)
    await page.goto('/chat')
    await expect(page.getByRole('heading', { name: failure === 401 ? 'Phiên đăng nhập đã hết hạn' : 'Chưa thể xác nhận quyền truy cập' })).toBeVisible()
    await expect(page.getByRole('textbox', { name: 'Câu hỏi của bạn', exact: true })).toHaveCount(0)
    expect(mock.requests.some(request => new URL(request.url()).pathname.startsWith('/conversations'))).toBe(false)
    mock.failPermission(0)
    if (failure === 401) {
      await page.getByRole('button', { name: 'Đăng nhập lại', exact: true }).click()
      await expect(page).toHaveURL(/\/login$/)
      await signIn(page)
    } else await page.getByRole('button', { name: 'Thử lại', exact: true }).click()
    await expect(page).toHaveURL(/\/admin$/)
    expect(mock.requests.some(request => new URL(request.url()).pathname.startsWith('/conversations'))).toBe(false)
  })
}

test('API mock: viewport sidebar, sticky add, pagination and reference screenshots', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await fixture(page, { many: true })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto('/admin/sources')
  await mkdir(reviewDir, { recursive: true })
  await expect(page.getByRole('heading', { name: file.filename })).toBeVisible()
  await page.screenshot({ path: join(reviewDir, 'sources-desktop.png') })
  await expect(page.getByRole('button', { name: 'Mở điều hướng', exact: true })).toBeHidden()
  const logout = page.getByRole('button', { name: 'Đăng xuất', exact: true })
  const before = await logout.boundingBox()
  await page.locator('#admin-main').evaluate(element => { element.scrollTop = element.scrollHeight })
  await expect(logout).toBeVisible()
  expect((await logout.boundingBox())!.y).toBe(before!.y)
  await expect(page.getByRole('button', { name: '+ Thêm tài liệu', exact: true })).toBeInViewport()
  await page.getByRole('button', { name: 'Trang sau', exact: true }).click()
  await expect(page.getByText('Trang 2', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: file.filename })).toHaveCount(0)
  await page.getByRole('button', { name: 'Trang trước', exact: true }).click()
  await page.locator('#admin-main').evaluate(element => { element.scrollTop = 0 })
  await page.getByRole('button', { name: `Thao tác với ${file.filename}`, exact: true }).click()
  await page.screenshot({ path: join(reviewDir, 'source-menu-desktop.png') })
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: /^Bộ lọc/ }).click()
  await page.screenshot({ path: join(reviewDir, 'filters-desktop.png') })
  await page.keyboard.press('Escape')
  await openAdd(page)
  await page.screenshot({ path: join(reviewDir, 'add-desktop.png') })
  await page.keyboard.press('Escape')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: join(reviewDir, 'sources-mobile.png') })
  await page.getByRole('button', { name: 'Mở điều hướng', exact: true }).click()
  const nav = page.getByRole('dialog', { name: 'Điều hướng quản trị' })
  await expect(nav.getByRole('button', { name: 'Đăng xuất', exact: true })).toBeInViewport()
  await page.screenshot({ path: join(reviewDir, 'admin-menu-mobile.png') })
  await expect(nav.getByRole('link', { name: 'Thông báo', exact: true })).toHaveCount(0)
  await nav.getByRole('link', { name: 'Quản lý tài liệu', exact: true }).click()
  await expect(nav).toHaveCount(0)
  await expect(page.getByRole('heading', { name: 'Quản lý tài liệu', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Mở điều hướng', exact: true }).click()
  await page.getByRole('dialog').getByRole('link', { name: 'Quản lý tài liệu', exact: true }).click()
  await openAdd(page)
  await page.screenshot({ path: join(reviewDir, 'add-mobile.png') })
  for (const viewport of [{ width: 390, height: 480 }, { width: 320, height: 568 }]) {
    await page.setViewportSize(viewport)
    await expect(page.getByRole('dialog').getByRole('button', { name: 'Thêm tài liệu', exact: true })).toBeInViewport()
    const body = page.locator('.admin-dialog-body')
    await body.evaluate(element => { element.scrollTop = element.scrollHeight })
    await expect(page.getByRole('dialog').getByRole('button', { name: 'Thêm tài liệu', exact: true })).toBeInViewport()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth && document.documentElement.scrollHeight <= innerHeight)).toBe(true)
  }
  await page.keyboard.press('Escape')
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: 844 })
    await page.getByRole('button', { name: `Thao tác với ${urlSource.filename}`, exact: true }).click()
    const menu = page.getByRole('menu', { name: `Thao tác với ${urlSource.filename}`, exact: true })
    await expect(menu.getByRole('menuitem', { name: 'Mở trang gốc', exact: true })).toHaveAttribute('title', 'Mở trang gốc')
    await expect(menu.getByRole('menuitem', { name: 'Cập nhật từ liên kết', exact: true })).toHaveCount(0)
    expect(await menu.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true)
    const menuBox = (await menu.boundingBox())!
    expect(menuBox.x).toBeGreaterThanOrEqual(0)
    expect(menuBox.x + menuBox.width).toBeLessThanOrEqual(width)
    await page.screenshot({ path: join(reviewDir, `document-menu-${width}.png`) })
    await page.keyboard.press('Escape')
    const checkbox = page.getByRole('checkbox', { name: `Chọn ${file.filename}`, exact: true })
    await checkbox.check()
    await page.getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByRole('button', { name: 'Tạm ngưng', exact: true })).toBeInViewport()
    expect(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true)
    expect(await dialog.locator('.admin-dialog__actions button').evaluateAll(buttons => buttons.every(button => button.scrollWidth <= button.clientWidth))).toBe(true)
    await page.screenshot({ path: join(reviewDir, `document-pause-${width}.png`) })
    await page.keyboard.press('Escape')
    await checkbox.uncheck()
    await page.getByRole('button', { name: /^Bộ lọc/ }).click()
    const filterDialog = page.getByRole('dialog')
    await expect(filterDialog.getByLabel('Loại tài liệu', { exact: true })).toBeVisible()
    await expect(filterDialog.getByLabel('Trạng thái sử dụng', { exact: true })).toHaveCount(0)
    expect(await filterDialog.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true)
    await page.screenshot({ path: join(reviewDir, `document-filters-${width}.png`) })
    await page.keyboard.press('Escape')
  }
  expect(errors).toEqual([])
})

for (const width of [1440, 390]) {
  test(`API mock: source tabs, long filenames and keyboard focus at ${width}px`, async ({ page }) => {
    await fixture(page, { tabSamples: true })
    await page.setViewportSize({ width, height: 844 })
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.goto('/admin/sources')
    const activeTab = page.getByRole('tab', { name: 'Đang sử dụng', exact: true })
    const pausedTab = page.getByRole('tab', { name: 'Tạm ngưng', exact: true })
    const panel = page.getByRole('tabpanel')
    const selectAll = panel.getByRole('checkbox', { name: 'Chọn tất cả tài liệu trên trang này', exact: true })
    const longName = panel.getByRole('button', { name: longFilename, exact: true })
    const longCheck = panel.getByRole('checkbox', { name: `Chọn ${longFilename}`, exact: true })
    await expect(activeTab).toHaveAttribute('aria-selected', 'true')
    await expect(panel).toHaveAccessibleName('Đang sử dụng')
    await expect(longName).toBeVisible()
    await expect(longName).toHaveAttribute('title', longFilename)
    expect(await longName.evaluate(element => element.scrollWidth > element.clientWidth && getComputedStyle(element).textOverflow === 'ellipsis')).toBe(true)
    expect((await selectAll.boundingBox())!.x).toBe((await longCheck.boundingBox())!.x)
    expect(await panel.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true)
    await longCheck.focus()
    await page.keyboard.press('Space')
    await expect(longCheck).toBeChecked()
    await page.screenshot({ path: join(reviewDir, `sources-active-${width}.png`) })
    await page.keyboard.press('Tab')
    await expect(longName).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(page.getByRole('dialog').getByText(longFilename, { exact: true })).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(longName).toBeFocused()
    await panel.getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Tạm ngưng', exact: true }).click()
    await expect(activeTab).toBeFocused()
    await page.keyboard.press('ArrowRight')
    await expect(pausedTab).toBeFocused()
    await expect(pausedTab).toHaveAttribute('aria-selected', 'true')
    await expect(pausedTab).toHaveCSS('outline-style', 'solid')
    await expect(activeTab).toHaveAttribute('tabindex', '-1')
    await expect(panel).toHaveAccessibleName('Tạm ngưng')
    await expect(longName).toBeVisible()
    await expect(longCheck).toBeVisible()
    await expect(longCheck).not.toBeChecked()
    await expect(panel.getByRole('button', { name: 'Mở lại', exact: true })).toBeDisabled()
    await expect(panel.getByRole('button', { name: `Thao tác với ${longFilename}`, exact: true })).toBeInViewport()
    expect(await panel.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true)
    await page.screenshot({ path: join(reviewDir, `sources-paused-${width}.png`) })
    await page.keyboard.press('Home')
    await expect(activeTab).toBeFocused()
    await page.keyboard.press('Tab')
    await expect(panel.getByRole('searchbox')).toBeFocused()
  })
}

test('API mock: Chat sidebar and mobile drawer keep account footer visible with long history', async ({ page }) => {
  await fixture(page, { many: true, denied: 403 })
  await page.goto('/chat')
  await expect(page.getByRole('complementary', { name: 'Lịch sử trò chuyện', exact: true })).toBeVisible()
  await expect(page.locator('.history-sidebar .conversation-select')).toHaveCount(60)
  expect(await page.locator('.history-sidebar .conversation-list').evaluate(element => element.scrollHeight > element.clientHeight)).toBe(true)
  await expect(page.getByRole('button', { name: 'Đăng xuất', exact: true })).toBeInViewport()
  await page.locator('.history-sidebar .conversation-list').evaluate(element => { element.scrollTop = element.scrollHeight })
  await expect(page.getByRole('button', { name: 'Đăng xuất', exact: true })).toBeInViewport()
  await page.screenshot({ path: join(reviewDir, 'chat-desktop.png') })
  await page.setViewportSize({ width: 390, height: 640 })
  await page.getByRole('button', { name: 'Mở lịch sử trò chuyện', exact: true }).click()
  const drawer = page.getByRole('dialog', { name: 'Lịch sử trò chuyện', exact: true })
  await drawer.evaluate(element => Promise.all(element.getAnimations().map(animation => animation.finished)))
  await expect(drawer.getByRole('button', { name: 'Đăng xuất', exact: true })).toBeInViewport()
  await drawer.locator('.conversation-list').evaluate(element => { element.scrollTop = element.scrollHeight })
  await expect(drawer.getByRole('button', { name: 'Đăng xuất', exact: true })).toBeInViewport()
  await page.screenshot({ path: join(reviewDir, 'chat-menu-mobile.png') })
  await page.keyboard.press('Escape')
  await expect(drawer).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Mở lịch sử trò chuyện', exact: true })).toBeFocused()
})

test('reference export: render only decoded concept and scoped CSS in light mode without runtime', async ({ page }) => {
  const exported = await readFile('../docs/ui-reference/admin-sources-reference.html', 'utf8')
  const match = exported.match(/data-srcdoc\s*=\s*(["'])([\s\S]*?)\1/)
  expect(match).not.toBeNull()
  const reference = await page.evaluate(value => {
    const decoder = document.createElement('textarea'); decoder.innerHTML = value
    const doc = new DOMParser().parseFromString(decoder.value, 'text/html')
    const concept = doc.querySelector('#vlu-admin-concept')!
    const rows = concept.querySelector('[data-rows]')!
    rows.innerHTML = '<article class="va-source-row"><div class="va-name-cell"><span class="va-type">PDF</span><div class="va-name-content"><button class="va-source-name">Chương trình Marketing.pdf</button><span class="va-source-meta">PDF · 17 đoạn tài liệu</span></div></div><div class="va-status-cell"><span class="va-status">Đang sử dụng</span></div><span class="va-date">30/10/2026</span><button class="va-icon-button va-row-more">⋯</button></article>'
    return { css: Array.from(doc.querySelectorAll('style')).filter(style => style.textContent?.includes('#vlu-admin-concept')).map(style => style.textContent).join('\n'), html: concept.outerHTML }
  }, match![2])
  await page.setContent(`<html style="color-scheme:light"><head><style>body{margin:0}*{box-sizing:border-box}${reference.css}</style></head><body>${reference.html}</body></html>`)
  await mkdir(reviewDir, { recursive: true })
  await page.screenshot({ path: join(reviewDir, 'approved-reference-light.png') })
})
