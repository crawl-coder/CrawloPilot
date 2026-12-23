// 操作审计（补充）：结果"失败"、按团队筛选（选非默认团队）、时间范围筛选、重置
import { expect, uniqName, tableRow } from '../fixtures/index.js'
import { test, pickOption } from '../fixtures/admin-helpers.js'

const rows = (page) => page.locator('.audit-logs .el-table__body > tbody > tr.el-table__row')
const filters = (page) => page.locator('.audit-logs .filters')

/** 北京时间"墙上时间"文本（浏览器时区为 Asia/Shanghai） */
function fmt(d) {
  const p = (n) => String(n).padStart(2, '0')
  const t = new Date(d.getTime() + 8 * 3600_000)
  return `${t.getUTCFullYear()}-${p(t.getUTCMonth() + 1)}-${p(t.getUTCDate())} ${p(t.getUTCHours())}:${p(t.getUTCMinutes())}:${p(t.getUTCSeconds())}`
}

async function clearTeam(page) {
  const teamSelect = filters(page).locator('.el-select').filter({ has: page.getByText('默认团队', { exact: true }) })
  if (await teamSelect.count()) {
    await teamSelect.hover()
    await teamSelect.locator('.el-select__clear').click()
  }
}

async function setRange(page, from, to) {
  const start = filters(page).getByPlaceholder('开始时间')
  const end = filters(page).getByPlaceholder('结束时间')
  await start.click()
  await start.fill(fmt(from))
  await start.press('Enter')
  await end.click()
  await end.fill(fmt(to))
  await end.press('Enter')
  await page.keyboard.press('Escape')
}

test.describe('操作审计（补充）', () => {
  test('结果"失败"：重名创建团队（HTTP 400）被记为失败', async ({ adminPage: page, api }) => {
    const name = uniqName('audf')
    const team = await api.post('/teams', { name })
    const dup = await api.raw('POST', '/teams', { name })
    expect(dup.status).toBe(400)

    await page.goto('/audit')
    await clearTeam(page)
    await filters(page).getByPlaceholder('动作（如 spider.* 或 user.create）').fill('team.create')
    await pickOption(page, filters(page).locator('.el-select').filter({ hasText: '结果' }), '失败')
    await filters(page).getByRole('button', { name: '查询' }).click()
    await expect(rows(page).filter({ hasText: 'team.create' }).first()).toBeVisible()
    await expect(rows(page).filter({ hasText: 'team.create' }).filter({ hasNotText: '失败' })).toHaveCount(0)
    // 成功的那条（team.create，资源 ID = 新团队）不在失败结果里
    await filters(page).getByPlaceholder('资源 ID').fill(String(team.id))
    await filters(page).getByRole('button', { name: '查询' }).click()
    await expect(page.locator('.audit-logs .el-table__empty-text')).toBeVisible()
  })

  test('按团队筛选（非默认团队）只显示该团队的记录；时间范围筛选；重置', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('audt') })
    const projName = uniqName('audtp')
    const project = await api.createProject({ name: projName, teamId: team.id })

    await page.goto('/audit')
    await clearTeam(page)
    await pickOption(page, filters(page).locator('.el-select').filter({ hasText: '团队' }), team.name)
    await filters(page).getByRole('button', { name: '查询' }).click()
    const row = tableRow(page.locator('.audit-logs'), 'project.create')
    await expect(row).toBeVisible()
    await expect(row).toContainText(String(project.id))
    // 只有该团队的记录（每行团队列都是该团队）
    await expect(rows(page).filter({ hasText: /\.(create|update|delete)/ }).filter({ hasNotText: team.name })).toHaveCount(0)

    // 时间范围：明天 → 空；最近一小时 → 有
    const now = new Date()
    await setRange(page, new Date(now.getTime() + 24 * 3600_000), new Date(now.getTime() + 48 * 3600_000))
    await filters(page).getByRole('button', { name: '查询' }).click()
    await expect(page.locator('.audit-logs .el-table__empty-text')).toBeVisible()
    await setRange(page, new Date(now.getTime() - 3600_000), new Date(now.getTime() + 3600_000))
    await filters(page).getByRole('button', { name: '查询' }).click()
    await expect(tableRow(page.locator('.audit-logs'), 'project.create')).toBeVisible()

    await filters(page).getByRole('button', { name: '重置' }).click()
    await expect(filters(page).getByPlaceholder('开始时间')).toHaveValue('')
    await expect(rows(page).first()).toBeVisible()
  })
})
