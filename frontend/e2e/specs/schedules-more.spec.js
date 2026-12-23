// 定时任务（补充）：版本策略"固定到指定版本"、运行目标"按标签"、调度参数（设置 / 爬虫参数 / 环境变量 / 附加参数）、
// 超时；保存后接口回显，"立即执行"生成的运行带上这些参数并由匹配标签的服务器领取
import { expect, expectMessage, uniqName, poll } from '../fixtures/index.js'
import { test, uniqIdent, pickOption } from '../fixtures/admin-helpers.js'
import { openScheduleCreate, scheduleRow } from '../fixtures/flow-helpers.js'

const item = (dlg, label) => dlg.locator('.el-form-item').filter({ has: dlg.page().locator('.el-form-item__label', { hasText: label }) }).first()

test.describe('定时任务（补充）', () => {
  test('固定版本 + 按标签 + 调度参数 + 超时 → 保存回显 → 立即执行的运行带参数、由匹配标签的服务器领取', async ({ adminPage: page, api, stack }) => {
    const spider = uniqIdent('sch')
    const seed = await api.seedProject({ name: uniqName('schp'), spiders: [{ name: spider, kind: 'ok' }] })
    const dlg = await openScheduleCreate(page, seed.project.name, spider)
    await dlg.getByText('间隔', { exact: true }).click()
    const minutes = item(dlg, '间隔(分钟)').locator('input')
    await minutes.fill('600')
    await minutes.blur()
    const timeout = item(dlg, '超时(秒)').locator('input')
    await timeout.fill('900')
    await timeout.blur()
    await pickOption(page, item(dlg, '版本策略').locator('.el-select'), '固定到指定版本')
    await pickOption(page, item(dlg, '固定版本').locator('.el-select'), '#1')
    await dlg.locator('.el-radio-button', { hasText: '按标签' }).click()
    const labels = item(dlg, '服务器标签')
    await labels.getByPlaceholder('标签名，如 region').fill('e2e')
    await labels.getByPlaceholder('值，如 sh').fill('true')
    await dlg.getByPlaceholder('如 LOG_LEVEL').fill('LOG_LEVEL')
    await dlg.getByPlaceholder('如 DEBUG（留空用默认）').fill('DEBUG')
    await dlg.getByPlaceholder('如 start_date').fill('e2e_arg')
    await dlg.getByPlaceholder('如 2026-12-01（留空用默认）').fill('v1')
    await dlg.getByPlaceholder('如 API_REGION').fill('E2E_REGION')
    await dlg.getByPlaceholder('值，或 secret:<名称>').fill('sh')
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '定时任务已创建')

    const sched = await poll(async () => api.items(await api.get(`/schedules?spider_id=${seed.spiders[spider].id}`)).find((s) => s.spider_id === seed.spiders[spider].id), { what: '调度已创建' })
    expect(sched).toMatchObject({
      revision_policy: 'pinned', pinned_revision_id: seed.revision.id, timeout_seconds: 900,
      target: { labels: { e2e: 'true' } }, settings: { LOG_LEVEL: 'DEBUG' }, spider_args: { e2e_arg: 'v1' }, env: { E2E_REGION: 'sh' }
    })
    try {
      // 编辑回显：版本策略与标签
      const row = scheduleRow(page, spider)
      await row.getByRole('button', { name: '编辑' }).click()
      const edlg = page.locator('.el-dialog:visible').filter({ hasText: '编辑定时任务' })
      await expect(item(edlg, '版本策略').locator('.el-select')).toContainText('固定到指定版本')
      await expect(item(edlg, '服务器标签').getByPlaceholder('标签名，如 region')).toHaveValue('e2e')
      await edlg.getByRole('button', { name: '取消' }).click()

      // 立即执行 → 运行带参数，被带 e2e=true 标签的本机服务器领取
      await row.getByRole('button', { name: '运行', exact: true }).click()
      await expect(page.locator('.el-message').filter({ hasText: '已触发立即执行' }).first()).toBeVisible()
      const run = await poll(async () => api.items(await api.get(`/runs?spider_id=${seed.spiders[spider].id}&limit=5`))[0], { what: '立即执行的运行' })
      const done = await api.waitRun(run.id)
      expect(done.status).toBe('success')
      expect(done.server_id).toBe(stack.serverId)
      expect(done.timeout_seconds).toBe(900)
      expect(done.settings).toMatchObject({ LOG_LEVEL: 'DEBUG' })
      expect(done.spider_args).toEqual({ e2e_arg: 'v1' })
      expect(done.env).toEqual({ E2E_REGION: 'sh' })
    } finally {
      await api.del(`/schedules/${sched.id}`).catch(() => {})
    }
  })
})
