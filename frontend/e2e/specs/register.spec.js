// 开放注册：为本 spec 单独起第二个后端实例（ALLOW_OPEN_REGISTER=true，独立 SQLite 库），共享栈不受影响；
// 浏览器复用同一个前端，用 page.route 把 /api 请求转发到第二个后端。
// 覆盖：登录页显示注册入口 → 注册表单校验 → 注册（待审批）→ 待审批不能登录 → 管理员审批并加入团队 → 登录成功
import { test as base, expect } from '@playwright/test'
import { expectMessage, dialog, formItem, tableRow, stackState } from '../fixtures/index.js'
import { uniqIdent, pickOption } from '../fixtures/admin-helpers.js'
import { startExtraBackend } from '../stack/stack.js'

const PASSWORD = 'E2e-Passw0rd-1'

const test = base.extend({
  // 整个文件共用一个第二后端（worker 级，文件结束时停止并删除临时目录）
  // eslint-disable-next-line no-empty-pattern
  openBackend: [async ({}, use) => {
    const be = await startExtraBackend({ ALLOW_OPEN_REGISTER: 'true' }, { python: stackState().python })
    try { await use(be) } finally { await be.stop() }
  }, { scope: 'worker', timeout: 120_000 }]
})

/** 把页面的 /api 请求转发到第二个后端 */
async function routeApi(page, backendUrl) {
  await page.route('**/api/**', async (route) => {
    const u = new URL(route.request().url())
    const response = await route.fetch({ url: `${backendUrl}${u.pathname}${u.search}` })
    await route.fulfill({ response })
  })
}

async function login(page, username, password) {
  await page.goto('/login')
  await page.getByPlaceholder('用户名或手机号').fill(username)
  await page.getByPlaceholder('密码').fill(password)
  await page.getByRole('button', { name: '登录' }).click()
}

test.describe('开放注册（独立后端实例）', () => {
  test('注册 → 待审批不能登录 → 管理员审批并加入团队 → 登录成功', async ({ browser, openBackend }) => {
    const username = uniqIdent('reg')
    const ctx = await browser.newContext()
    const page = await ctx.newPage()
    await routeApi(page, openBackend.url)

    await page.goto('/login')
    await page.getByRole('button', { name: '注册新账号' }).click()
    const dlg = dialog(page, '注册')
    // 校验：用户名格式、邮箱格式、两次密码不一致
    await formItem(dlg, '用户名').locator('input').fill('a b')
    await formItem(dlg, '邮箱').locator('input').fill('not-an-email')
    await formItem(dlg, '密码').first().locator('input').fill(PASSWORD)
    await formItem(dlg, '确认密码').locator('input').fill(PASSWORD + 'x')
    await dlg.getByRole('button', { name: '注册', exact: true }).click()
    await expect(dlg).toContainText('请输入 3-64 位字母/数字/下划线，或 11 位手机号')
    await expect(dlg).toContainText('请输入有效的邮箱地址')
    await expect(dlg).toContainText('两次密码不一致')

    await formItem(dlg, '用户名').locator('input').fill(username)
    await formItem(dlg, '邮箱').locator('input').fill(`${username}@example.com`)
    await formItem(dlg, '确认密码').locator('input').fill(PASSWORD)
    await dlg.getByRole('button', { name: '注册', exact: true }).click()
    await expectMessage(page, '注册成功，账号待管理员审批')
    await expect(dlg).toBeHidden()

    // 待审批：登录被拒绝并提示
    await login(page, username, PASSWORD)
    await expect(page.locator('.el-message--error').filter({ hasText: '审批' })).toBeVisible()
    await expect(page).toHaveURL(/\/login/)

    // 管理员（第二个后端的 admin）登录 → 用户管理按"待审批"筛选 → 审批并加入默认团队（developer）
    // 管理员用单独的浏览器上下文（localStorage 里的登录 token 按上下文隔离）
    const adminCtx = await browser.newContext()
    const admin = await adminCtx.newPage()
    await routeApi(admin, openBackend.url)
    await login(admin, 'admin', openBackend.adminPassword)
    await expect(admin).toHaveURL(/\/dashboard/)
    await admin.goto('/users')
    await pickOption(admin, formItem(admin.locator('.search-form'), '状态').locator('.el-select'), '待审批')
    await admin.getByPlaceholder('请输入用户名').fill(username)
    await admin.getByRole('button', { name: '搜索' }).click()
    const row = tableRow(admin, username)
    await expect(row).toContainText('待审批')
    await row.getByRole('button', { name: '审批' }).click()
    const adlg = dialog(admin, '审批注册')
    await pickOption(admin, formItem(adlg, '团队').locator('.el-select'), '默认团队')
    await pickOption(admin, formItem(adlg, '角色').locator('.el-select'), '开发（developer）')
    await adlg.getByRole('button', { name: '通过' }).click()
    await expectMessage(admin, '已通过审批')

    // 审批后登录成功，进入仪表盘，所属团队为默认团队
    await login(page, username, PASSWORD)
    await expect(page).toHaveURL(/\/dashboard/)
    await expect(page.locator('.el-header')).toContainText(username)
    await ctx.close()
    await adminCtx.close()
  })

  test('共享栈的后端仍关闭开放注册（第二个实例不影响其他用例）', async ({ page, openBackend }) => {
    expect(openBackend.url).not.toBe('')
    await page.goto('/login')
    await expect(page.getByRole('button', { name: '登录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '注册新账号' })).toHaveCount(0)
  })
})
