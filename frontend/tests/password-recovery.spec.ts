import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const appOrigin = 'http://127.0.0.1:5178'
const authOrigin = 'http://127.0.0.1:48081'
const apiOrigin = 'http://127.0.0.1:48080'
const user = {
  id: '11111111-1111-4111-8111-111111111111', email: 'account@example.test',
  aud: 'authenticated', role: 'authenticated', app_metadata: {}, user_metadata: {},
}
const recoveredUser = { ...user, id: '22222222-2222-4222-8222-222222222222', email: 'recovery@example.test' }
const sessionKey = 'sb-127-auth-token'

function sessionFor(account: typeof user) {
  const expires_at = Math.floor(Date.now() / 1000) + 3600
  const claims = Buffer.from(JSON.stringify({ sub: account.id, exp: expires_at })).toString('base64url')
  return {
    access_token: 'eyJhbGciOiJIUzI1NiJ9.' + claims + '.fixture',
    refresh_token: account.id + '-refresh', token_type: 'bearer',
    expires_in: 3600, expires_at, user: account,
  }
}

async function mockRecovery(page: Page, options: { signedIn?: boolean; invalidLink?: boolean } = {}) {
  const recovery = sessionFor(recoveredUser)
  const signIn = sessionFor(user)
  const emailRequests: { email: string; redirect: string | null }[] = []
  const updates: { password: string; authorization: string | undefined }[] = []
  const appSessions: (string | undefined)[] = []
  const logout = new Set<string | undefined>()
  let emailStatus = 200
  if (options.signedIn) {
    await page.addInitScript(({ key, session }) => localStorage.setItem(key, JSON.stringify(session)), {
      key: sessionKey, session: signIn,
    })
  }

  await page.route('**/*', async route => {
    const request = route.request()
    const url = new URL(request.url())
    const authorization = request.headers().authorization
    if (url.origin === appOrigin) return route.continue()
    if (url.origin === apiOrigin && url.pathname === '/auth/session') {
      appSessions.push(authorization)
      return route.fulfill({ json: { role: 'user' } })
    }
    if (url.origin !== authOrigin) return route.abort()

    if (url.pathname === '/auth/v1/recover') {
      emailRequests.push({ email: request.postDataJSON().email, redirect: url.searchParams.get('redirect_to') })
      const code = emailStatus === 404 ? 'user_not_found' : 'unexpected_failure'
      return route.fulfill({
        status: emailStatus,
        json: emailStatus === 200 ? {} : { code, msg: 'raw provider response' },
      })
    }
    if (url.pathname === '/auth/v1/user') {
      if (request.method() === 'PUT') {
        updates.push({ password: request.postDataJSON().password, authorization })
        return route.fulfill({ json: recoveredUser })
      }
      if (options.invalidLink && authorization === 'Bearer ' + recovery.access_token) {
        return route.fulfill({ status: 401, json: { code: 'bad_jwt', msg: 'raw provider response' } })
      }
      return route.fulfill({ json: authorization === 'Bearer ' + recovery.access_token ? recoveredUser : user })
    }
    if (url.pathname === '/auth/v1/logout') {
      logout.add(authorization)
      return route.fulfill({ status: 204 })
    }
    return route.abort()
  })

  function callback(path = '/reset-password', type = 'recovery') {
    const { access_token, refresh_token, expires_in, expires_at, token_type } = recovery
    return path + '#' + new URLSearchParams({
      access_token, refresh_token, type, token_type, expires_in: String(expires_in), expires_at: String(expires_at),
    })
  }

  return { callback, emailRequests, updates, appSessions, logout, signIn, recovery, setEmailStatus: (status: number) => { emailStatus = status } }
}

test('sends recovery email from login with account-neutral feedback', async ({ page }) => {
  const mock = await mockRecovery(page)
  await page.goto('/login')
  await page.getByRole('textbox', { name: 'Email', exact: true }).fill('account@example.test')
  await page.getByRole('link', { name: 'Quên mật khẩu?' }).click()
  await expect(page).toHaveURL(/\/forgot-password$/)
  const email = page.getByRole('textbox', { name: 'Email', exact: true })
  await expect(email).toHaveValue('account@example.test')
  await page.getByRole('button', { name: 'Gửi liên kết đặt lại', exact: true }).click()
  const notice = page.getByRole('status')
  await expect(notice).toContainText('Nếu email đã được đăng ký')
  const confirmation = await notice.textContent()

  mock.setEmailStatus(404)
  await email.fill('unknown@example.test')
  await page.getByRole('button', { name: 'Gửi liên kết đặt lại', exact: true }).click()
  await expect(notice).toHaveText(confirmation ?? '')
  expect(mock.emailRequests).toEqual([
    { email: 'account@example.test', redirect: appOrigin + '/reset-password' },
    { email: 'unknown@example.test', redirect: appOrigin + '/reset-password' },
  ])
})

test('recovers from email delivery errors without displaying provider details', async ({ page }) => {
  const mock = await mockRecovery(page)
  await page.setViewportSize({ width: 320, height: 640 })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto('/forgot-password')
  await page.getByRole('textbox', { name: 'Email' }).fill('account@example.test')
  mock.setEmailStatus(503)
  await page.getByRole('button', { name: 'Gửi liên kết đặt lại', exact: true }).click()
  await expect(page.getByRole('alert')).toHaveText('Chưa thể xử lý yêu cầu. Vui lòng kiểm tra kết nối rồi thử lại.')
  await expect(page.locator('.password-recovery .login-panel__inner')).toHaveCSS('transform', 'none')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
  mock.setEmailStatus(200)
  await page.getByRole('button', { name: 'Gửi liên kết đặt lại', exact: true }).click()
  await expect(page.getByRole('status')).toContainText('Nếu email đã được đăng ký')
})

test('sets a password through a verified recovery session and clears the callback', async ({ page }) => {
  const mock = await mockRecovery(page)
  await page.goto(mock.callback())
  await expect(page.getByRole('heading', { name: 'Đặt mật khẩu mới' })).toBeFocused()
  await expect(page).toHaveURL(/\/reset-password$/)
  expect(await page.evaluate(key => localStorage.getItem(key), sessionKey)).toBeNull()
  const password = page.getByLabel('Mật khẩu mới', { exact: true })
  const confirmation = page.getByLabel('Xác nhận mật khẩu mới', { exact: true })
  const save = page.getByRole('button', { name: 'Lưu mật khẩu mới', exact: true })

  await password.fill('short')
  await confirmation.fill('short')
  await save.click()
  await expect(page.getByRole('alert')).toHaveText('Nhập mật khẩu có ít nhất 8 ký tự.')
  await password.fill('new-test-password')
  await save.click()
  await expect(page.getByRole('alert')).toHaveText('Mật khẩu xác nhận chưa khớp.')
  expect(mock.updates).toHaveLength(0)

  await confirmation.fill('new-test-password')
  await save.click()
  await expect(page.getByRole('heading', { name: 'Đã cập nhật mật khẩu' })).toBeVisible()
  expect(mock.updates).toEqual([{ password: 'new-test-password', authorization: 'Bearer ' + mock.recovery.access_token }])
  await expect.poll(() => mock.logout.has('Bearer ' + mock.recovery.access_token)).toBe(true)
  expect(mock.appSessions).toHaveLength(0)
  await page.getByRole('link', { name: 'Về đăng nhập' }).click()
  await expect(page).toHaveURL(/\/login$/)
  await page.goto('/reset-password')
  await expect(page.getByRole('heading', { name: 'Liên kết không còn hiệu lực' })).toBeVisible()
})

test('requires a recovery link even if another account is signed in', async ({ page }) => {
  const mock = await mockRecovery(page, { signedIn: true })
  await page.goto(mock.callback('/reset-password', 'invite'))
  await expect(page).toHaveURL(/\/reset-password$/)
  await expect(page.getByRole('heading', { name: 'Liên kết không còn hiệu lực' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Lưu mật khẩu mới' })).toHaveCount(0)
  await expect.poll(() => mock.appSessions).toEqual(['Bearer ' + mock.signIn.access_token])
  expect(mock.updates).toHaveLength(0)
  await page.getByRole('link', { name: 'Yêu cầu liên kết mới' }).click()
  await expect(page).toHaveURL(/\/forgot-password$/)
})

test('rejects an invalid recovery session and strips its parameters', async ({ page }) => {
  const mock = await mockRecovery(page, { invalidLink: true })
  await page.goto(mock.callback())
  await expect(page.getByRole('heading', { name: 'Liên kết không còn hiệu lực' })).toBeVisible()
  await expect(page).toHaveURL(/\/reset-password$/)
  await expect(page.getByText('raw provider response')).toHaveCount(0)
  expect(mock.updates).toHaveLength(0)
})

test('keeps the signed-in account when a recovery email returns to the Site URL', async ({ page }) => {
  const mock = await mockRecovery(page, { signedIn: true })
  await page.goto(mock.callback('/'))
  await expect(page).toHaveURL(/\/reset-password$/)
  await expect(page.getByRole('heading', { name: 'Đặt mật khẩu mới' })).toBeVisible()
  await page.getByLabel('Mật khẩu mới', { exact: true }).fill('new-test-password')
  await page.getByLabel('Xác nhận mật khẩu mới', { exact: true }).fill('new-test-password')
  await page.getByRole('button', { name: 'Lưu mật khẩu mới' }).click()
  await expect(page.getByRole('heading', { name: 'Đã cập nhật mật khẩu' })).toBeVisible()
  expect(mock.updates[0]?.authorization).toBe('Bearer ' + mock.recovery.access_token)
  expect(await page.evaluate(key => JSON.parse(localStorage.getItem(key) ?? '{}').user?.id, sessionKey)).toBe(user.id)
})
