// 登录日志：列表、按用户名 / 结果筛选、分页
import { expect, tableRow, Api } from '../fixtures/index.js'
import { test, uniqIdent, pickOption as chooseOption } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'

const rows = (page) => page.locator('.login-logs .el-table__body > tbody > tr.el-table__row')

test.describe('登录日志', () => {
  test('按用户名与结果筛选成功 / 失败登录', async ({ adminPage: page, api }) => {
    const username = uniqIdent('ll')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId() })
    await expect(Api.login(username, 'wrong-password-1')).rejects.toThrow(/401/)
    await Api.login(username, PASSWORD)

    await page.goto('/login-logs')
    await expect(page.getByRole('heading', { name: '登录日志' })).toBeVisible()
    await expect(rows(page).first()).toBeVisible()

    await page.getByPlaceholder('按用户名搜索').fill(username)
    await page.locator('.login-logs .toolbar').getByRole('button', { name: '查询' }).click()
    await expect(rows(page)).toHaveCount(2)
    await expect(rows(page).filter({ hasText: '成功' })).toHaveCount(1)
    const failed = rows(page).filter({ hasText: '失败' })
    await expect(failed).toHaveCount(1)
    await expect(failed).toContainText('用户名或密码错误')
    await expect(failed).toContainText('127.0.0.1')

    await chooseOption(page, page.locator('.login-logs .toolbar .el-select'), '失败')
    await expect(rows(page)).toHaveCount(1)
    await expect(tableRow(page.locator('.login-logs'), username)).toContainText('失败')

    await chooseOption(page, page.locator('.login-logs .toolbar .el-select'), '成功')
    await expect(rows(page)).toHaveCount(1)
    await expect(tableRow(page.locator('.login-logs'), username)).toContainText('成功')

    // 清空结果筛选：回到全部（2 条）
    const resultSelect = page.locator('.login-logs .toolbar .el-select')
    await resultSelect.hover()
    await resultSelect.locator('.el-select__clear').click()
    await expect(rows(page)).toHaveCount(2)
    await expect(page.locator('.el-message--error')).toHaveCount(0)

    // 回车查询（关键字不存在 → 空）
    await page.getByPlaceholder('按用户名搜索').fill(`${username}-none`)
    await page.getByPlaceholder('按用户名搜索').press('Enter')
    await expect(page.locator('.login-logs .el-table__empty-text')).toBeVisible()
  })

  test('分页：翻页与每页条数', async ({ adminPage: page, api }) => {
    const total = (await api.get('/auth/login-logs?limit=1')).total
    test.skip(total <= 20, '登录日志不足一页')
    await page.goto('/login-logs')
    const pager = page.locator('.login-logs .el-pagination')
    await expect(pager.locator('.el-pagination__total')).toContainText(/共 \d+ 条/)
    await expect(rows(page)).toHaveCount(20)
    const first = await rows(page).first().innerText()
    await pager.locator('.btn-next').click()
    await expect(pager.locator('.el-pager li.is-active')).toHaveText('2')
    await expect.poll(async () => rows(page).first().innerText()).not.toBe(first)
    await chooseOption(page, pager.locator('.el-pagination__sizes .el-select'), '10条/页')
    await expect(rows(page)).toHaveCount(10)
  })
})
