// 爬虫的界面细节：登记 / 编辑对话框（启用 / 超时 / 并发、默认设置与环境变量、调度子表单、取消），
// 爬虫详情（返回、运行趋势图、无版本代码页签、设置页签的名称 / 描述 / 并发 / 所属项目链接），
// 运行对话框（Agent 不在线的排队提示、Crawlo 设置 -s）
import { expect, uniqName, expectMessage, poll } from '../fixtures/index.js'
import { test, dialogByTitle } from '../fixtures/projects-helpers.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'

/** 表单项（标签全文匹配，避免"超时（秒）"命中"调度超时（秒）"） */
const field = (scope, label) => scope.locator('.el-form-item')
  .filter({ has: scope.page().locator('.el-form-item__label', { hasText: new RegExp(`^${label.replace(/[()（）]/g, '.')}$`) }) }).first()

async function fillNumber(scope, label, value) {
  const input = field(scope, label).locator('input')
  await input.fill(String(value))
  await input.blur()
}

async function pickIn(page, scope, label, optionText) {
  await field(scope, label).locator('.el-select').click()
  await page.locator('.el-select-dropdown__item:visible').filter({ hasText: optionText }).first().click()
}

const listRow = (page, name) => page.locator('.el-table__body tr').filter({ hasText: name }).first()

async function openList(page, projectId) {
  await page.goto(`/spiders?project_id=${projectId}`)
  await page.locator('.el-radio-button', { hasText: '列表' }).click()
}

test.describe('爬虫 · 界面细节', () => {
  test('登记对话框：启用开关 / 超时 / 并发上限 / 默认设置（-s）与环境变量；取消不创建', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('sfrm'), publish: false })
    await page.goto('/spiders')

    // 取消：填了名称也不创建
    const cancelled = uniqIdent('cancel')
    await page.getByRole('button', { name: '登记爬虫' }).click()
    let dlg = dialogByTitle(page, '登记爬虫')
    await dlg.getByPlaceholder('请输入爬虫名称（与代码中 Spider.name 一致）').fill(cancelled)
    await dlg.getByRole('button', { name: '取消' }).click()
    await expect(dlg).toBeHidden()

    const name = uniqIdent('form')
    await page.getByRole('button', { name: '登记爬虫' }).click()
    dlg = dialogByTitle(page, '登记爬虫')
    await dlg.getByPlaceholder('请输入爬虫名称（与代码中 Spider.name 一致）').fill(name)
    await field(dlg, '所属项目').locator('.el-select').click()
    await page.keyboard.type(seed.project.name)
    await page.locator('.el-select-dropdown__item:visible', { hasText: seed.project.name }).click()
    await field(dlg, '启用').locator('.el-switch').click()
    await fillNumber(dlg, '超时（秒）', 120)
    await fillNumber(dlg, '并发上限', 2)
    const settings = field(dlg, '默认设置（-s）')
    await settings.getByPlaceholder('如 LOG_LEVEL').fill('LOG_LEVEL')
    await settings.getByPlaceholder('如 DEBUG').fill('DEBUG')
    const env = field(dlg, '默认环境变量')
    await env.getByPlaceholder('如 API_REGION').fill('API_REGION')
    await env.getByPlaceholder('值，或 secret:<名称>').fill('sh')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '爬虫登记成功')

    const list = await api.spiders(seed.project.id)
    expect(list.find((s) => s.name === cancelled)).toBeUndefined()
    const created = list.find((s) => s.name === name)
    expect(created.enabled).toBe(false)
    expect(created.timeout_seconds).toBe(120)
    expect(created.max_concurrent).toBe(2)
    expect(created.default_settings).toEqual({ LOG_LEVEL: 'DEBUG' })
    expect(created.default_env).toEqual({ API_REGION: 'sh' })

    // 编辑时回显
    await openList(page, seed.project.id)
    await listRow(page, name).getByRole('button', { name: '编辑' }).click()
    const edit = dialogByTitle(page, '编辑爬虫')
    await expect(field(edit, '启用').locator('.el-switch')).not.toHaveClass(/is-checked/)
    await expect(field(edit, '超时（秒）').locator('input')).toHaveValue('120')
    await expect(field(edit, '并发上限').locator('input')).toHaveValue('2')
    await expect(field(edit, '默认设置（-s）').getByPlaceholder('如 LOG_LEVEL')).toHaveValue('LOG_LEVEL')
    await expect(field(edit, '默认环境变量').getByPlaceholder('值，或 secret:<名称>')).toHaveValue('sh')
    await edit.getByRole('button', { name: '取消' }).click()
    await expect(edit).toBeHidden()
  })

  test('登记对话框 · 调度子表单：Cron + 时区 / 重叠 / 错过 / 宽限 / 超时 / 按标签 / 调度参数 → 编辑改为固定间隔 + 分布式 → 一次性', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('ssch'), publish: false })
    const name = uniqIdent('sched')
    let spiderId = null
    try {
      await page.goto('/spiders')
      await page.getByRole('button', { name: '登记爬虫' }).click()
      const dlg = dialogByTitle(page, '登记爬虫')
      await dlg.getByPlaceholder('请输入爬虫名称（与代码中 Spider.name 一致）').fill(name)
      await field(dlg, '所属项目').locator('.el-select').click()
      await page.keyboard.type(seed.project.name)
      await page.locator('.el-select-dropdown__item:visible', { hasText: seed.project.name }).click()

      await field(dlg, '开启调度').locator('.el-switch').click()
      await expect(field(dlg, '开启调度')).toContainText('已开启')
      await dlg.locator('.el-radio', { hasText: 'Cron表达式' }).click()
      await field(dlg, 'Cron表达式').locator('input').fill('0 3 1 1 *')
      await pickIn(page, dlg, '时区', 'UTC')
      await pickIn(page, dlg, '重叠策略', '排队一个')
      await pickIn(page, dlg, '错过策略', '补跑一次')
      await fillNumber(dlg, '错过宽限（秒）', 120)
      await fillNumber(dlg, '调度超时（秒）', 600)
      await dlg.locator('.el-radio-button', { hasText: '按标签' }).click()
      const labels = field(dlg, '服务器标签')
      await labels.getByPlaceholder('标签名，如 region').fill('region')
      await labels.getByPlaceholder('值，如 sh').fill('nowhere')
      await field(dlg, '调度设置（-s）').getByPlaceholder('如 LOG_LEVEL').fill('LOG_LEVEL')
      await field(dlg, '调度设置（-s）').getByPlaceholder('如 DEBUG（留空用默认）').fill('INFO')
      await field(dlg, '调度参数（-a）').getByPlaceholder('如 start_date').fill('day')
      await field(dlg, '调度参数（-a）').getByPlaceholder('如 2026-12-01（留空用默认）').fill('1')
      await field(dlg, '调度环境变量').getByPlaceholder('如 API_REGION').fill('ZONE')
      await field(dlg, '调度环境变量').getByPlaceholder('值，或 secret:<名称>').fill('z1')
      await field(dlg, '附加命令行参数').locator('input').fill('-a extra=1')
      await dlg.getByRole('button', { name: '确定' }).click()
      await expectMessage(page, '爬虫登记成功，定时调度已配置')

      const spider = (await api.spiders(seed.project.id)).find((s) => s.name === name)
      spiderId = spider.id
      const schedOf = async () => api.items(await api.get(`/schedules?spider_id=${spiderId}`)).find((s) => s.spider_id === spiderId)
      let sched = await poll(schedOf, { what: '调度' })
      expect(sched).toMatchObject({
        schedule_type: 'cron', cron_expr: '0 3 1 1 *', timezone: 'UTC', overlap_policy: 'queue', misfire_policy: 'run_once',
        misfire_grace_seconds: 120, timeout_seconds: 600, mode: 'standalone', enabled: true,
        settings: { LOG_LEVEL: 'INFO' }, spider_args: { day: '1' }, env: { ZONE: 'z1' }, args: '-a extra=1'
      })
      expect(sched.target).toEqual({ labels: { region: 'nowhere' } })

      // 编辑：回显调度 → 改为固定间隔 30 分钟、任意服务器、分布式 2 个 worker
      await openList(page, seed.project.id)
      await listRow(page, name).getByRole('button', { name: '编辑' }).click()
      const edit = dialogByTitle(page, '编辑爬虫')
      await expect(field(edit, '开启调度')).toContainText('已开启')
      await expect(field(edit, 'Cron表达式').locator('input')).toHaveValue('0 3 1 1 *')
      await expect(field(edit, '时区').locator('.el-select')).toContainText('UTC')
      await edit.locator('.el-radio', { hasText: '固定间隔' }).click()
      await fillNumber(edit, '间隔时间', 30)
      await edit.locator('.el-radio-button', { hasText: '任意服务器' }).click()
      await edit.locator('.el-radio-button', { hasText: '分布式' }).click()
      await fillNumber(edit, 'Worker 数', 2)
      await edit.getByRole('button', { name: '确定' }).click()
      await expectMessage(page, '更新成功')
      await expect(edit).toBeHidden()
      sched = await poll(async () => { const x = await schedOf(); return x.schedule_type === 'interval' ? x : null }, { what: '调度改为固定间隔' })
      expect(sched).toMatchObject({ schedule_type: 'interval', interval_seconds: 1800, mode: 'distributed', worker_count: 2 })
      expect(sched.target).toEqual({ any: true })

      // 再编辑：一次性（运行时间）
      await listRow(page, name).getByRole('button', { name: '编辑' }).click()
      const edit2 = dialogByTitle(page, '编辑爬虫')
      await expect(field(edit2, '间隔时间').locator('input')).toHaveValue('30')
      await edit2.locator('.el-radio', { hasText: '一次性' }).click()
      const picker = field(edit2, '运行时间').locator('input')
      await picker.click()
      const panel = page.locator('.el-picker-panel:visible')
      await panel.getByPlaceholder('选择日期').fill('2030-01-02')
      await panel.getByPlaceholder('选择日期').press('Enter')
      await panel.locator('.el-picker-panel__footer').getByRole('button', { name: '确定' }).click()
      await expect(picker).toHaveValue(/^2030-01-02 \d{2}:\d{2}:\d{2}$/)
      await edit2.getByRole('button', { name: '确定' }).click()
      await expect(edit2).toBeHidden()
      sched = await poll(async () => { const x = await schedOf(); return x.schedule_type === 'once' ? x : null }, { what: '调度改为一次性' })
      expect(String(sched.run_at)).toMatch(/^2030-01-0[123]/)
    } finally {
      if (spiderId) {
        for (const s of api.items(await api.get(`/schedules?spider_id=${spiderId}`))) await api.del(`/schedules/${s.id}`).catch(() => {})
        await api.del(`/spiders/${spiderId}`).catch(() => {})
      }
    }
  })

  test('爬虫详情：返回按钮回到列表；运行记录趋势图（空 → 刷新后出现柱 → 点击柱跳转任务详情）', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('strd') })
    const spider = seed.spiders.ok
    await openList(page, seed.project.id)
    await listRow(page, 'ok').getByRole('button', { name: '详情' }).click()
    await expect(page).toHaveURL(new RegExp(`/spiders/${spider.id}$`))
    // 返回：回到列表
    await page.locator('.top-bar-left').getByRole('button', { name: '返回' }).click()
    await expect(page).toHaveURL(/\/spiders(\?|$)/)

    await page.goto(`/spiders/${spider.id}`)
    await page.locator('.el-tabs__item', { hasText: '运行记录' }).click()
    const trend = page.locator('.trend')
    await expect(trend.getByText('暂无运行记录')).toBeVisible()

    const run = await api.startRun(spider.id)
    await api.waitRun(run.id, ['success'])
    await trend.getByRole('button', { name: '刷新' }).click()
    await expect(trend.locator('.title')).toHaveText('最近 1 次运行趋势')
    await expect(trend.locator('rect.bar')).toHaveCount(1)
    // 折线的圆点盖在柱的中上部：悬停 / 点击柱的底部
    const bar = trend.locator('rect.bar').first()
    const box = await bar.boundingBox()
    await bar.hover({ position: { x: box.width / 2, y: box.height - 3 } })
    await expect(trend.locator('.hover-tip')).toContainText(`#${run.id}`)
    await bar.click({ position: { x: box.width / 2, y: box.height - 3 } })
    await expect(page).toHaveURL(new RegExp(`/tasks/${run.id}$`))
  })

  test('爬虫详情 · 代码页签：项目没有当前版本时显示空状态', async ({ adminPage: page, api }) => {
    const project = await api.createProject({ name: uniqName('snov') })
    const spider = await api.post('/spiders', { name: uniqIdent('nov'), project_id: project.id })
    await page.goto(`/spiders/${spider.id}`)
    await page.locator('.el-tabs__item', { hasText: '代码' }).click()
    await expect(page.locator('.code-info')).toContainText('项目还没有当前版本')
    await expect(page.locator('.el-tree')).toHaveCount(0)
  })

  test('爬虫详情 · 设置页签：修改名称 / 描述 / 并发上限并保存；所属项目链接跳转项目工作台', async ({ adminPage: page, api }) => {
    const project = await api.createProject({ name: uniqName('sset') })
    const spider = await api.post('/spiders', { name: uniqIdent('set'), project_id: project.id })
    await page.goto(`/spiders/${spider.id}`)
    await page.locator('.el-tabs__item', { hasText: '设置' }).click()
    const tab = page.locator('.spider-settings-tab')
    const newName = uniqIdent('renamed')
    await field(tab, '爬虫名称').locator('input').fill(newName)
    await field(tab, '描述').locator('textarea').fill('设置页改的描述')
    await fillNumber(tab, '并发上限', 3)
    await tab.getByRole('button', { name: '保存设置' }).click()
    await expectMessage(page, '设置已保存')
    const saved = await api.get(`/spiders/${spider.id}`)
    expect(saved.name).toBe(newName)
    expect(saved.description).toBe('设置页改的描述')
    expect(saved.max_concurrent).toBe(3)
    await expect(page.locator('.spider-title')).toHaveText(newName)

    await field(tab, '所属项目').locator('.el-link', { hasText: project.name }).click()
    await expect(page).toHaveURL(new RegExp(`/projects/${project.id}`))
    await expect(page.locator('.page-title')).toHaveText(project.name)
  })

  test('运行对话框：指定不在线的服务器时提示"会排队"；Crawlo 设置（-s）随运行提交', async ({ adminPage: page, api, stack }) => {
    const seed = await api.seedProject({ name: uniqName('srdl') })
    const spider = seed.spiders.ok
    const offline = await api.post('/servers', { name: uniqName('offsrv'), host: '127.0.0.8' })
    let runId = null
    try {
      await page.goto(`/spiders/${spider.id}`)
      await page.getByRole('button', { name: '运行', exact: true }).click()
      const dlg = page.locator('.el-dialog:visible').filter({ hasText: '运行爬虫 -' })
      const serverSelect = field(dlg, '服务器').locator('.el-select')
      await serverSelect.click()
      await page.locator('.el-select-dropdown__item:visible', { hasText: offline.name }).click()
      await expect(dlg.locator('.hint.warn')).toContainText('该服务器的 Agent 当前不在线，任务会排队')
      // 换回在线的本机服务器：提示消失
      await serverSelect.click()
      await page.locator('.el-select-dropdown__item:visible', { hasText: stack.serverName || 'e2e-local' }).click()
      await expect(dlg.locator('.hint.warn')).toHaveCount(0)

      const settings = field(dlg, 'Crawlo 设置')
      await settings.getByRole('button', { name: '+ 添加设置（-s）' }).click()
      await settings.getByPlaceholder('如 LOG_LEVEL').fill('LOG_LEVEL')
      await settings.getByPlaceholder('如 DEBUG（留空用默认）').fill('DEBUG')
      await dlg.getByRole('button', { name: '确认运行' }).click()
      await expect(page).toHaveURL(/\/tasks\/\d+/)
      runId = Number(page.url().match(/\/tasks\/(\d+)/)[1])
      const run = await api.get(`/runs/${runId}`)
      expect(run.settings).toMatchObject({ LOG_LEVEL: 'DEBUG' })
      await expect(page.locator('.el-card, .el-descriptions').filter({ hasText: 'LOG_LEVEL' }).first()).toContainText('DEBUG')
    } finally {
      if (runId) await api.waitRun(runId).catch(() => {})
      await api.del(`/servers/${offline.id}`).catch(() => {})
    }
  })
})
