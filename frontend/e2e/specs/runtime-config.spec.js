// 运行时配置表单（RuntimeConfigForm）：项目默认 runtime（venv + Python 版本 + Crawlo 版本）保存回显；
// 爬虫级"继承项目默认" / 覆盖（Docker 时显示镜像项与能力提示）保存回显；Crawlo 版本不在允许列表时拒绝；
// 运行详情显示生效的运行时
import { expect, expectMessage, poll, uniqName } from '../fixtures/index.js'
import { test, pickOption } from '../fixtures/admin-helpers.js'
import { openTab } from '../fixtures/flow-helpers.js'

const item = (scope, label) => scope.locator('.runtime-form .el-form-item').filter({ has: scope.page().locator('.el-form-item__label', { hasText: label }) }).first()

test.describe('运行时配置', () => {
  test('项目默认 runtime：venv + Python 3.12 保存回显 → 运行详情显示运行时', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('rt'), spiders: [{ name: 'okrt', kind: 'ok' }] })
    await page.goto(`/projects/${seed.project.id}?tab=settings`)
    const card = page.locator('.section-card').filter({ hasText: '默认运行环境（runtime）' })
    await expect(item(card, '运行时').locator('.el-select')).toContainText('venv')
    await pickOption(page, item(card, 'Python 版本').locator('.el-select'), '3.12')
    // Docker 才显示"镜像"与能力提示；切回 venv 后消失
    await pickOption(page, item(card, '运行时').locator('.el-select'), 'Docker')
    await expect(item(card, '镜像')).toBeVisible()
    await expect(card).toContainText('Agent 需上报 docker 能力')
    await pickOption(page, item(card, '运行时').locator('.el-select'), 'venv')
    await expect(card.locator('.el-form-item__label', { hasText: '镜像' })).toHaveCount(0)
    await page.getByRole('button', { name: '保存设置' }).click()
    await expectMessage(page, '设置已保存')
    await poll(async () => (await api.get(`/projects/${seed.project.id}`)).runtime?.python === '3.12', { what: '项目 runtime 已保存' })
    expect((await api.get(`/projects/${seed.project.id}`)).runtime.kind).toBe('venv')

    await page.reload()
    await openTab(page, '设置')
    await expect(item(page.locator('.section-card').filter({ hasText: '默认运行环境（runtime）' }), 'Python 版本').locator('.el-select')).toContainText('3.12')

    // 运行：本机 Agent 的解释器就是 Python 3.12，运行成功且详情显示 venv · Python 3.12
    const run = await api.startRun(seed.spiders.okrt.id)
    const done = await api.waitRun(run.id)
    expect(done.status).toBe('success')
    await page.goto(`/tasks/${run.id}`)
    await expect(page.locator('.el-descriptions').first()).toContainText('venv · Python 3.12')
  })

  test('爬虫级 runtime：默认继承项目 → 覆盖为 Docker + 镜像（Crawlo 版本不在允许列表被拒）→ 保存回显 → 改回继承', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('rts'), spiders: [{ name: 'okrs', kind: 'ok' }] })
    const spiderId = seed.spiders.okrs.id
    await page.goto(`/spiders/${spiderId}`)
    await openTab(page, '设置')
    const pane = page.locator('.spider-settings-tab')
    await expect(item(pane, '运行时').locator('.el-select')).toContainText('继承项目默认')
    await expect(pane.locator('.runtime-form .el-form-item__label', { hasText: 'Python 版本' })).toHaveCount(0)

    await pickOption(page, item(pane, '运行时').locator('.el-select'), 'Docker')
    await item(pane, '镜像').locator('input').fill('registry.e2e.example/runner:1')
    // Crawlo 版本覆盖：E2E 栈没有配置允许列表（CRAWLO_ALLOWED_VERSIONS 为空）→ 保存被拒绝并提示
    await item(pane, 'Crawlo 版本').locator('input').fill('1.8.0')
    await pane.getByRole('button', { name: '保存设置' }).click()
    await expect(page.locator('.el-message--error, .el-notification').filter({ hasText: '未开放 crawlo 版本覆盖' }).first()).toBeVisible()
    await item(pane, 'Crawlo 版本').locator('input').fill('')
    await pane.getByRole('button', { name: '保存设置' }).click()
    await expectMessage(page, '设置已保存')
    const saved = (await api.get(`/spiders/${spiderId}`)).runtime
    expect(saved).toMatchObject({ kind: 'docker', image: 'registry.e2e.example/runner:1' })
    expect(saved.crawlo_version ?? null).toBeNull()

    await page.reload()
    await openTab(page, '设置')
    await expect(item(pane, '镜像').locator('input')).toHaveValue('registry.e2e.example/runner:1')

    await pickOption(page, item(pane, '运行时').locator('.el-select'), '继承项目默认')
    await pane.getByRole('button', { name: '保存设置' }).click()
    await expectMessage(page, '设置已保存')
    await poll(async () => !(await api.get(`/spiders/${spiderId}`)).runtime, { what: '爬虫 runtime 清空（继承）' })
  })
})
