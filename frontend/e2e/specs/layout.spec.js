// 全局布局：主题切换（暗色 / 浅色，刷新后保持）、用户菜单"个人信息"、点击侧边栏菜单跳转与面包屑、
// 已登录访问 /login 回到首页、无权限路由跳回仪表盘
import { test, expect, Api, loginWithToken } from '../fixtures/index.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'

test.describe('全局布局', () => {
  test('主题切换：暗色 ↔ 浅色，刷新后保持', async ({ adminPage: page }) => {
    const html = page.locator('html')
    const toggle = page.locator('.theme-toggle')
    const wasDark = await html.evaluate((el) => el.classList.contains('dark'))
    await toggle.click()
    await expect(html).toHaveClass(wasDark ? /^(?!.*\bdark\b).*$/ : /\bdark\b/)
    await page.reload()
    await expect(page.locator('.el-aside .el-menu').first()).toBeVisible()
    expect(await html.evaluate((el) => el.classList.contains('dark'))).toBe(!wasDark)
    expect(await page.evaluate(() => localStorage.getItem('cp-theme'))).toBe(wasDark ? 'light' : 'dark')
    // 再切回去
    await page.locator('.theme-toggle').click()
    expect(await html.evaluate((el) => el.classList.contains('dark'))).toBe(wasDark)
  })

  test('用户菜单"个人信息"进入个人中心；菜单点击跳转并更新面包屑', async ({ adminPage: page }) => {
    await page.locator('.user-name').click()
    await page.locator('.el-dropdown-menu__item:visible', { hasText: '个人信息' }).click()
    await expect(page).toHaveURL(/\/profile$/)
    await expect(page.locator('.el-breadcrumb')).toContainText('个人中心')

    const aside = page.locator('.el-aside')
    await aside.getByText('项目管理', { exact: true }).click()
    await expect(page).toHaveURL(/\/projects$/)
    await expect(page.locator('.el-breadcrumb')).toContainText('项目管理')
    await aside.getByText('任务', { exact: true }).click()
    await aside.getByText('定时任务', { exact: true }).click()
    await expect(page).toHaveURL(/\/schedules$/)
    await expect(page.locator('.el-breadcrumb')).toContainText('定时任务')
    await aside.getByText('告警', { exact: true }).click()
    await aside.getByText('通知渠道', { exact: true }).click()
    await expect(page).toHaveURL(/\/alerts\/channels$/)
    await expect(page.locator('.el-breadcrumb')).toContainText('通知渠道')
  })

  test('已登录访问 /login 回到首页；无权限访问平台页面跳回仪表盘', async ({ page, api }) => {
    const username = uniqIdent('lay')
    await api.createUser({ username, password: 'E2e-Passw0rd-1', teamId: await api.defaultTeamId(), role: 'viewer' })
    const u = await Api.login(username, 'E2e-Passw0rd-1')
    await loginWithToken(page, u.token, '/dashboard')
    await expect(page.locator('.el-aside .el-menu').first()).toBeVisible()
    await page.goto('/login')
    await expect(page).not.toHaveURL(/\/login/)
    // viewer 没有平台权限：用户管理 / 服务器 / 安全审计都跳回仪表盘
    for (const p of ['/users', '/servers', '/audit']) {
      await page.goto(p)
      await expect(page).toHaveURL(/\/dashboard/)
    }
  })
})
