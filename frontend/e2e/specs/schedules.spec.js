// 定时任务：新建（cron / 间隔 / 一次性）、时区、重叠 / 错过策略、预览、立即执行、启停、触发记录抽屉、历史、删除
import crypto from 'node:crypto'
import { expect, expectMessage, uniqName, confirmBox, rowWithCell } from '../fixtures/index.js'
import { test, pickOption } from '../fixtures/runs-helpers.js'

// 本文件创建的爬虫名：用例失败时 afterEach 兜底删除其调度（避免残留调度持续产生运行）
const created = []
const spiderName = (p) => {
  const n = `${p}_${crypto.randomBytes(3).toString('hex')}`
  created.push(n)
  return n
}

/** 调度列表中某爬虫的行 */
const schedRow = (page, name) => page.locator('.el-table__body-wrapper .el-table__body tr').filter({ hasText: name })

/** 打开新建对话框并选好项目 / 爬虫 */
async function openCreate(page, projectName, spider) {
  await page.goto('/schedules')
  await page.getByRole('button', { name: '新建定时任务' }).click()
  const dlg = page.locator('.el-dialog').filter({ hasText: '新建定时任务' })
  await expect(dlg).toBeVisible()
  await dlg.locator('.el-form-item').filter({ hasText: '项目' }).first().locator('.el-select').click()
  await pickOption(page, projectName)
  await dlg.locator('.el-form-item').filter({ has: page.locator('.el-form-item__label', { hasText: /^爬虫$/ }) }).locator('.el-select').click()
  await pickOption(page, spider)
  return dlg
}

const formSelect = (page, dlg, label) =>
  dlg.locator('.el-form-item').filter({ has: page.locator('.el-form-item__label', { hasText: label }) }).locator('.el-select').first()

/** 删除调度（界面） */
async function deleteViaUi(page, name) {
  await schedRow(page, name).getByRole('button', { name: '删除' }).click()
  await confirmBox(page, '确定')
  await expectMessage(page, '已删除')
  await expect(schedRow(page, name)).toHaveCount(0)
}

test.describe('定时任务', () => {
  test.afterEach(async ({ api }) => {
    const left = (await api.get('/schedules?limit=200')).filter((x) => created.includes(x.spider_name))
    for (const x of left) await api.del(`/schedules/${x.id}`)
  })

  test('新建 Cron：时区、重叠 / 错过策略、指定服务器、预览；启停；编辑；删除', async ({ adminPage: page, api, stack }) => {
    const sp = spiderName('cron')
    const seed = await api.seedProject({ name: uniqName('sc'), spiders: [{ name: sp, kind: 'ok' }] })
    const dlg = await openCreate(page, seed.project.name, sp)

    // 校验：Cron 未填时预览 / 创建都提示
    await dlg.getByRole('button', { name: '预览下次触发' }).click()
    await expectMessage(page, '请先填写 Cron 表达式')

    await dlg.getByPlaceholder('如 */5 * * * *（每5分钟）').fill('0 3 * * *')
    await formSelect(page, dlg, '时区').click()
    await pickOption(page, /^UTC$/)
    await formSelect(page, dlg, '重叠策略').click()
    await pickOption(page, '排队一个')
    await formSelect(page, dlg, '错过策略').click()
    await pickOption(page, '补跑一次')
    await dlg.getByText('指定服务器').click()
    await formSelect(page, dlg, /^服务器$/).click()
    await pickOption(page, stack.serverName)
    // 创建为停用状态（之后在列表启用）
    await dlg.locator('.el-form-item').filter({ hasText: '立即启用' }).locator('.el-switch').click()

    // 预览：5 次，UTC 03:00 = 北京时间 11:00（浏览器时区为 Asia/Shanghai）
    await dlg.getByRole('button', { name: '预览下次触发' }).click()
    const items = dlg.locator('.preview-item')
    await expect(items).toHaveCount(5)
    for (const t of await items.allInnerTexts()) expect(t).toMatch(/11:00/)
    await expect(dlg.getByText('按当前表单的触发器与时区计算（UTC）')).toBeVisible()

    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '定时任务已创建')
    const row = schedRow(page, sp)
    await expect(row).toContainText('Cron')
    await expect(row).toContainText('0 3 * * *')
    await expect(row).toContainText(`服务器：${stack.serverName}`)
    await expect(row).toContainText('排队一个')
    await expect(row).toContainText('补跑一次')
    await expect(row.locator('.el-switch')).not.toHaveClass(/is-checked/)

    const [sched] = (await api.get('/schedules?limit=200')).filter((s) => s.spider_name === sp)
    expect(sched).toMatchObject({ schedule_type: 'cron', timezone: 'UTC', overlap_policy: 'queue', misfire_policy: 'run_once', enabled: false })
    expect(sched.target).toEqual({ server_id: stack.serverId })

    // 启用 → 下次运行显示；停用
    await row.locator('.el-switch').click()
    await expectMessage(page, '已启用')
    await expect(row.locator('.el-switch')).toHaveClass(/is-checked/)
    await expect(row).toContainText(/11:00/)
    await row.locator('.el-switch').click()
    await expectMessage(page, '已停用')
    await expect(row.locator('.el-switch')).not.toHaveClass(/is-checked/)
    expect((await api.get(`/schedules/${sched.id}`)).enabled).toBe(false)

    // 状态筛选：已启用里看不到
    await page.locator('.page-toolbar .el-select').first().click()
    await pickOption(page, '已启用')
    await expect(schedRow(page, sp)).toHaveCount(0)
    await page.locator('.page-toolbar .el-select').first().click()
    await pickOption(page, '已停用')
    await expect(schedRow(page, sp)).toHaveCount(1)

    // 编辑：改 Cron 表达式
    await schedRow(page, sp).getByRole('button', { name: '编辑' }).click()
    const edit = page.locator('.el-dialog').filter({ hasText: '编辑定时任务' })
    await expect(edit.getByPlaceholder('如 */5 * * * *（每5分钟）')).toHaveValue('0 3 * * *')
    await edit.getByPlaceholder('如 */5 * * * *（每5分钟）').fill('30 4 * * 1')
    await edit.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '定时任务已更新')
    await expect(schedRow(page, sp)).toContainText('30 4 * * 1')

    await deleteViaUi(page, sp)
  })

  test('间隔调度：立即执行 → 触发记录抽屉 / 运行历史显示该运行；删除', async ({ adminPage: page, api }) => {
    const sp = spiderName('intv')
    const seed = await api.seedProject({ name: uniqName('si'), spiders: [{ name: sp, kind: 'ok' }] })
    const dlg = await openCreate(page, seed.project.name, sp)
    await dlg.getByText('间隔', { exact: true }).click()
    const minutes = dlg.locator('.el-form-item').filter({ hasText: '间隔(分钟)' }).locator('input')
    await minutes.fill('30')
    await minutes.blur()
    await dlg.locator('.el-form-item').filter({ hasText: '立即启用' }).locator('.el-switch').click()
    await dlg.getByRole('button', { name: '预览下次触发' }).click()
    await expect(dlg.locator('.preview-item')).toHaveCount(5)
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '定时任务已创建')
    const row = schedRow(page, sp)
    await expect(row).toContainText('间隔')
    await expect(row).toContainText('每 30 分钟')
    await expect(row).toContainText('任意服务器')

    // 立即执行
    await row.getByRole('button', { name: '运行', exact: true }).click()
    const msg = page.locator('.el-message').filter({ hasText: '已触发立即执行' }).first()
    await expect(msg).toBeVisible()
    const runId = Number((await msg.innerText()).match(/#(\d+)/)[1])
    const run = await api.waitRun(runId)
    expect(run.status).toBe('success')
    expect(run.trigger).toBe('schedule')

    // 触发记录抽屉
    await row.getByRole('button', { name: '记录' }).click()
    const fires = page.locator('.el-drawer').filter({ hasText: `触发记录 - ${sp}` })
    await expect(fires).toBeVisible()
    await expect(rowWithCell(fires, runId)).toContainText('已触发')
    // 按结果筛选：重叠跳过 → 空
    await fires.locator('.fires-toolbar .el-select').click()
    await pickOption(page, '重叠跳过')
    await expect(fires.getByText('暂无触发记录')).toBeVisible()
    await fires.locator('.el-drawer__close-btn').click()
    await expect(fires).toBeHidden()

    // 运行历史抽屉
    await row.getByRole('button', { name: '历史' }).click()
    const hist = page.locator('.el-drawer').filter({ hasText: `运行历史 - ${sp}` })
    await expect(rowWithCell(hist, runId)).toContainText('成功')
    await hist.locator('.el-drawer__close-btn').click()

    // 最近结果
    await page.getByRole('button', { name: '刷新' }).click()
    await expect(schedRow(page, sp)).toContainText('成功')

    await deleteViaUi(page, sp)
  })

  test('一次性调度：调度时区与浏览器时区不同时，保存的触发时间与预览一致', async ({ adminPage: page, api }) => {
    const sp = spiderName('once')
    const seed = await api.seedProject({ name: uniqName('so'), spiders: [{ name: sp, kind: 'ok' }] })
    const dlg = await openCreate(page, seed.project.name, sp)
    await dlg.getByText('一次', { exact: true }).click()
    // 3 天后 10:00（调度时区 America/New_York）
    const d = new Date(Date.now() + 3 * 86400_000)
    const day = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
    const picker = dlg.getByPlaceholder('选择运行时间')
    await picker.fill(`${day} 10:00:00`)
    await picker.press('Enter')
    await formSelect(page, dlg, '时区').click()
    await pickOption(page, 'America/New_York')
    await dlg.getByRole('button', { name: '预览下次触发' }).click()
    const items = dlg.locator('.preview-item')
    await expect(items).toHaveCount(1)
    const previewText = (await items.first().innerText()).replace(/^1\.\s*/, '').trim()

    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '定时任务已创建')
    const row = schedRow(page, sp)
    await expect(row).toContainText('一次')
    // "下次运行"列与预览完全一致（修复前：run_at 按浏览器时区转 UTC 保存，差 12~13 小时）
    await expect(row).toContainText(previewText)
    const [sched] = (await api.get('/schedules?limit=200')).filter((s) => s.spider_name === sp)
    expect(sched.timezone).toBe('America/New_York')

    // 编辑回显：运行时间按调度时区显示为 10:00
    await row.getByRole('button', { name: '编辑' }).click()
    const edit = page.locator('.el-dialog').filter({ hasText: '编辑定时任务' })
    await expect(edit.getByPlaceholder('选择运行时间')).toHaveValue(`${day} 10:00:00`)
    await edit.getByRole('button', { name: '取消' }).click()

    await deleteViaUi(page, sp)
  })

  test('新建校验：未选爬虫不能创建', async ({ adminPage: page }) => {
    await page.goto('/schedules')
    await page.getByRole('button', { name: '新建定时任务' }).click()
    const dlg = page.locator('.el-dialog').filter({ hasText: '新建定时任务' })
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '请选择爬虫')
    await dlg.getByRole('button', { name: '取消' }).click()
    await expect(dlg).toBeHidden()
  })
})
