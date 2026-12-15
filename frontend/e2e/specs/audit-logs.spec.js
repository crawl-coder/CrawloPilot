// 操作审计：列表、筛选（动作 / 资源类型 / 操作者 / 结果）、展开详情、重置、分页
import { expect, uniqName, tableRow, Api } from '../fixtures/index.js'
import { test, uniqIdent, pickOption as chooseOption } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'

const rows = (page) => page.locator('.audit-logs .el-table__body > tbody > tr.el-table__row')
const filters = (page) => page.locator('.audit-logs .filters')

test.describe('操作审计', () => {
  test('按动作 + 资源类型筛选到新建团队的记录，展开看请求详情', async ({ adminPage: page, api }) => {
    const teamName = uniqName('aud')
    const team = await api.post('/teams', { name: teamName })

    await page.goto('/audit')
    await expect(page.getByRole('heading', { name: '操作审计' })).toBeVisible()
    await expect(rows(page).first()).toBeVisible()

    // 团队筛选默认取"当前团队"（管理员只属于一个团队时自动选中它）；新团队的记录要先清空团队筛选
    const teamSelect = filters(page).locator('.el-select').filter({ has: page.getByText('默认团队', { exact: true }) })
    if (await teamSelect.count()) {
      await teamSelect.hover()
      await teamSelect.locator('.el-select__clear').click()
    }
    await filters(page).getByPlaceholder('动作（如 spider.* 或 user.create）').fill('team.*')
    await chooseOption(page, filters(page).locator('.el-select').filter({ hasText: '资源类型' }), '团队')
    await filters(page).getByPlaceholder('资源 ID').fill(String(team.id))
    await filters(page).getByRole('button', { name: '查询' }).click()

    const row = tableRow(page.locator('.audit-logs'), 'team.create')
    await expect(row).toContainText('admin')
    await expect(row).toContainText('成功')
    await expect(row).toContainText(`#${team.id}`)
    await expect(rows(page)).toHaveCount(1)

    // 展开：请求方法与路径、变更内容
    await row.locator('.el-table__expand-icon').click()
    const expand = page.locator('.audit-logs .expand').first()
    await expect(expand).toContainText('POST /api/v1/teams')
    await expect(expand.locator('.changes')).toContainText(teamName)

    // 重置：清空筛选，回到全部记录
    await filters(page).getByRole('button', { name: '重置' }).click()
    await expect(filters(page).getByPlaceholder('资源 ID')).toHaveValue('')
    await expect.poll(async () => rows(page).count()).toBeGreaterThan(1)
  })

  test('按操作者 + 结果"拒绝"筛选越权操作', async ({ adminPage: page, api }) => {
    const username = uniqIdent('aud')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId(), role: 'viewer' })
    const viewer = await Api.login(username, PASSWORD)
    const res = await viewer.raw('POST', '/projects', { name: uniqName('deny'), team_id: await api.defaultTeamId() })
    expect(res.status).toBe(403)

    await page.goto('/audit')
    await filters(page).getByPlaceholder('操作者').fill(username)
    await chooseOption(page, filters(page).locator('.el-select').filter({ hasText: '结果' }), '拒绝')
    await filters(page).getByRole('button', { name: '查询' }).click()
    // 等筛选结果生效：只剩该用户的"拒绝"记录（未筛选的初始列表里也可能有这个用户的行）
    await expect(rows(page).filter({ hasNotText: username })).toHaveCount(0)
    await expect(rows(page).filter({ hasNotText: '拒绝' })).toHaveCount(0)
    const row = tableRow(page.locator('.audit-logs'), username)
    await expect(row).toContainText('project.create')

    // 改成"成功"后该用户没有记录
    await chooseOption(page, filters(page).locator('.el-select').filter({ hasText: '拒绝' }), '成功')
    await filters(page).getByRole('button', { name: '查询' }).click()
    await expect(page.locator('.audit-logs .el-table__empty-text')).toBeVisible()
  })

  test('分页：翻页与每页条数', async ({ adminPage: page, api }) => {
    // 保证至少 25 条记录
    for (let i = 0; i < 3; i++) await api.post('/teams', { name: uniqName('pg') })
    const total = (await api.get('/audit/logs?limit=1')).total
    test.skip(total <= 20, '审计记录不足一页')

    await page.goto('/audit')
    const pager = page.locator('.audit-logs .el-pagination')
    await expect(pager.locator('.el-pagination__total')).toContainText(/共 \d+ 条/)
    await expect(rows(page)).toHaveCount(20)
    const firstPage = await rows(page).first().innerText()
    await pager.locator('.el-pager li').filter({ hasText: /^2$/ }).click()
    await expect(pager.locator('.el-pager li.is-active')).toHaveText('2')
    await expect.poll(async () => rows(page).first().innerText()).not.toBe(firstPage)

    await chooseOption(page, pager.locator('.el-pagination__sizes .el-select'), '10条/页')
    await expect(rows(page)).toHaveCount(10)
  })
})
