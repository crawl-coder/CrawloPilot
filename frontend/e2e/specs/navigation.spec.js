// 侧边栏结构：一级菜单分组（任务 / 告警 / 系统管理）、详情页高亮与自动展开、旧路径跳转
import { expect } from '../fixtures/index.js'
import { test } from '../fixtures/runs-helpers.js'

const aside = (page) => page.locator('.el-aside')
// 一级菜单：根 ul 的直接子项（el-menu-item 或 el-sub-menu），标题取首行文字
const topLevel = (page) => aside(page).locator('ul.el-menu--vertical').first().locator('> li')

test.describe('侧边栏导航', () => {
  test('管理员：一级菜单分组与子菜单内容', async ({ adminPage: page }) => {
    await page.goto('/dashboard')
    await expect(topLevel(page).first()).toBeVisible()
    const titles = (await topLevel(page).allInnerTexts()).map((t) => t.split('\n')[0].trim())
    expect(titles).toEqual(['仪表盘', '项目管理', '爬虫管理', '任务', '服务器', '告警', '团队', '系统管理'])

    // 子菜单展开后的条目
    await aside(page).getByText('任务', { exact: true }).click()
    for (const name of ['任务管理', '定时任务', '死信管理']) {
      await expect(aside(page).getByText(name, { exact: true })).toBeVisible()
    }
    await aside(page).getByText('告警', { exact: true }).click()
    for (const name of ['告警记录', '告警规则', '通知渠道']) {
      await expect(aside(page).getByText(name, { exact: true })).toBeVisible()
    }
    await aside(page).getByText('系统管理', { exact: true }).click()
    for (const name of ['用户管理', '安全审计', '升级待办']) {
      await expect(aside(page).getByText(name, { exact: true })).toBeVisible()
    }
    // 已合并 / 移走的旧入口不再出现
    for (const name of ['操作审计', '登录日志']) {
      await expect(aside(page).getByText(name, { exact: true })).toHaveCount(0)
    }
  })

  test('当前页面所在分组自动展开并高亮', async ({ adminPage: page }) => {
    await page.goto('/alerts/rules')
    const active = aside(page).locator('.el-menu-item.is-active')
    await expect(active).toHaveText(/告警规则/)
    await expect(aside(page).getByText('告警记录', { exact: true })).toBeVisible()
  })

  test('旧路径跳转：/nodes → /servers，/login-logs → 安全审计的登录日志页签', async ({ adminPage: page }) => {
    await page.goto('/nodes')
    await expect(page).toHaveURL(/\/servers$/)
    await expect(aside(page).locator('.el-menu-item.is-active')).toHaveText(/服务器/)

    await page.goto('/login-logs')
    await expect(page).toHaveURL(/\/audit\?tab=login/)
    await expect(page.locator('.el-tabs__item.is-active')).toHaveText('登录日志')
    await expect(page.getByRole('heading', { name: '登录日志' })).toBeVisible()

    // 切回操作审计页签，地址栏去掉 tab
    await page.locator('.el-tabs__item', { hasText: '操作审计' }).click()
    await expect(page).toHaveURL(/\/audit$/)
    await expect(page.getByRole('heading', { name: '操作审计' })).toBeVisible()
  })
})
