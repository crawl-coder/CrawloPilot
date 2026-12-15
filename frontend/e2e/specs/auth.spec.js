// 登录 / 首次改密 / 登出 / 登录失败 / 注册入口
import { test, expect, expectMessage, uniqName, Api } from '../fixtures/index.js'

const PASSWORD = 'E2e-Passw0rd-1'

async function fillLogin(page, username, password) {
  await page.goto('/login')
  await page.getByPlaceholder('用户名或手机号').fill(username)
  await page.getByPlaceholder('密码').fill(password)
  await page.getByRole('button', { name: '登录' }).click()
}

test.describe('登录与账号', () => {
  test('开放注册关闭时登录页不显示注册入口', async ({ page }) => {
    await page.goto('/login')
    await expect(page.getByRole('heading', { name: 'CrawloPilot 登录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '登录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '注册新账号' })).toHaveCount(0)
  })

  test('未登录访问受保护页面跳转到登录页', async ({ page }) => {
    await page.goto('/projects')
    await expect(page).toHaveURL(/\/login/)
  })

  test('登录失败提示且停留在登录页', async ({ page }) => {
    await fillLogin(page, 'admin', 'wrong-password-xyz')
    await expect(page.locator('.el-message--error')).toBeVisible()
    await expect(page).toHaveURL(/\/login/)
  })

  test('表单校验：用户名与密码必填', async ({ page }) => {
    await page.goto('/login')
    await page.getByRole('button', { name: '登录' }).click()
    await expect(page.getByText('请输入用户名')).toBeVisible()
    await expect(page.getByText('请输入密码')).toBeVisible()
  })

  test('首次登录强制改密 → 改密后进入系统 → 登出', async ({ page, api }) => {
    const username = uniqName('pw').replace(/-/g, '_')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId(), mustChange: true })

    await fillLogin(page, username, PASSWORD)
    await expect(page).toHaveURL(/\/change-password/)
    await expect(page.getByText('首次登录或密码被管理员重置后')).toBeVisible()

    // 未改密时访问其他页面仍被拦回改密页
    await page.goto('/projects')
    await expect(page).toHaveURL(/\/change-password/)

    // 两次输入不一致的校验
    await page.getByLabel('当前密码').fill(PASSWORD)
    await page.getByLabel('新密码', { exact: true }).fill('E2e-NewPassw0rd-2')
    await page.getByLabel('确认新密码').fill('mismatch-123456')
    await page.getByRole('button', { name: '保存' }).click()
    await expect(page.getByText('两次输入的密码不一致')).toBeVisible()

    await page.getByLabel('确认新密码').fill('E2e-NewPassw0rd-2')
    await page.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '密码已修改')
    await expect(page).toHaveURL(/\/projects|\/dashboard/)
    await expect(page.locator('.user-name')).toContainText(username)

    // 旧密码不能再登录，新密码可以
    await expect(Api.login(username, PASSWORD)).rejects.toThrow(/401/)
    await Api.login(username, 'E2e-NewPassw0rd-2')

    // 登出：回到登录页，token 被清除且服务端吊销
    const tokenBefore = await page.evaluate(() => localStorage.getItem('token'))
    await page.locator('.user-name').click()
    await page.getByRole('menuitem', { name: '退出登录' }).click()
    await expectMessage(page, '已退出登录')
    await expect(page).toHaveURL(/\/login/)
    expect(await page.evaluate(() => localStorage.getItem('token'))).toBeNull()
    const res = await new Api(api.backendUrl, tokenBefore).raw('GET', '/auth/me')
    expect(res.status).toBe(401)
  })

  test('正常登录跳转仪表盘并显示用户名', async ({ page, api }) => {
    const username = uniqName('li').replace(/-/g, '_')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId() })
    await fillLogin(page, username, PASSWORD)
    await expectMessage(page, '登录成功')
    await expect(page).toHaveURL(/\/dashboard/)
    await expect(page.locator('.user-name')).toContainText(username)
    // 普通成员看不到系统管理菜单
    await expect(page.getByText('系统管理')).toHaveCount(0)
  })

  test('停用账号登录被拒绝', async ({ page, api }) => {
    const username = uniqName('dis').replace(/-/g, '_')
    const u = await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId() })
    await api.post(`/users/${u.id}/toggle-status`)
    await fillLogin(page, username, PASSWORD)
    await expect(page.locator('.el-message--error')).toContainText('停用')
    await expect(page).toHaveURL(/\/login/)
  })
})
