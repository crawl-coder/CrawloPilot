// 3.0.x 新功能：从模板创建项目（内置最小 Crawlo 模板 → 版本 #1 自动发布 → 运行成功）、
// 运行对话框"预览命令"（argv 与合并后参数；密钥引用只显示 secret:<名称>，不显示真实值）
import crypto from 'node:crypto'
import { expect, expectMessage, uniqName, poll } from '../fixtures/index.js'
import { test, stopIfActive } from '../fixtures/runs-helpers.js'
import { dialogByTitle, openTab } from '../fixtures/flow-helpers.js'

// 本文件自用：模板包名（小写字母开头、不以数字结尾）
const uniqPkg = (label) => `${label}_${crypto.randomBytes(3).toString('hex')}_p`

async function openRunDialog(page, spiderId) {
  await page.goto(`/spiders/${spiderId}`)
  await page.getByRole('button', { name: '运行', exact: true }).click()
  const dlg = page.locator('.el-dialog:visible').filter({ hasText: '运行爬虫 -' })
  await expect(dlg).toBeVisible()
  return dlg
}

test.describe('3.0.x：从模板创建项目', () => {
  test('新建项目选"从模板创建" → 自动发布出示例爬虫 → 运行成功', async ({ adminPage: page, api, stack }) => {
    const name = uniqName('tpl')
    const pkg = uniqPkg('tpl')
    await page.goto('/projects')
    await page.getByRole('button', { name: '创建项目' }).click()
    const dlg = dialogByTitle(page, '创建项目')
    await dlg.locator('.el-form-item', { hasText: '项目名称' }).locator('input').fill(name)
    await dlg.locator('.el-radio-button', { hasText: '从模板创建' }).click()
    // 前端校验：非法包名
    await dlg.locator('.el-form-item', { hasText: '包名' }).locator('input').fill('Bad-Name')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expect(dlg.locator('.el-form-item__error').first()).toContainText('包名应以小写字母开头')
    await dlg.locator('.el-form-item', { hasText: '包名' }).locator('input').fill(pkg)
    await dlg.locator('.el-form-item', { hasText: '示例爬虫名' }).locator('input').fill('tplnews')
    await dlg.locator('.el-form-item', { hasText: '起始 URL' }).locator('input').fill(`${stack.demoUrl}/news/1`)
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '已从模板创建并发布')

    // 项目工作台：版本 #1 来源"模板"、已是当前版本
    await page.locator('.el-table__body tr').filter({ hasText: name }).first().getByRole('button', { name: '详情' }).click()
    await expect(page.locator('.page-title')).toHaveText(name)
    await expect(page.locator('.title-tag', { hasText: '当前版本 #1' })).toBeVisible()
    await openTab(page, '版本')
    await expect(page.locator('.project-revisions-tab').getByText('模板').first()).toBeVisible()

    const projects = api.items(await api.get('/projects?limit=100'))
    const project = projects.find((p) => p.name === name)
    expect(project).toBeTruthy()
    const spiders = await poll(async () => {
      const l = await api.spiders(project.id)
      return l.length ? l : null
    }, { what: '示例爬虫同步' })
    expect(spiders.map((s) => s.name)).toEqual(['tplnews'])

    // 运行（界面）→ 成功
    const dlgRun = await openRunDialog(page, spiders[0].id)
    await dlgRun.getByRole('button', { name: '确认运行' }).click()
    await expect(page).toHaveURL(/\/tasks\/\d+/)
    const runId = Number(page.url().match(/\/tasks\/(\d+)/)[1])
    try {
      const run = await api.waitRun(runId, ['success', 'failed', 'cancelled', 'lost'], 180_000)
      expect(run.status, JSON.stringify({ err: run.error_message, reason: run.finish_reason })).toBe('success')
    } finally {
      await stopIfActive(api, runId)
    }
  })
})

test.describe('3.0.x：运行对话框预览命令', () => {
  test('预览显示 argv 与合并后参数，密钥引用不解析', async ({ adminPage: page, api }) => {
    const { project, spiders } = await api.seedProject({ name: uniqName('pv'), spiders: [{ name: 'okpv', kind: 'ok' }] })
    const secretName = `PV_${crypto.randomBytes(3).toString('hex').toUpperCase()}`
    const secretValue = `pv-secret-${crypto.randomBytes(6).toString('hex')}`
    await api.post('/secrets', { project_id: project.id, name: secretName, value: secretValue })
    await api.patch(`/projects/${project.id}`, { default_settings: { CONCURRENCY: 2 } })
    await api.patch(`/spiders/${spiders.okpv.id}`, { default_env: { API_TOKEN: `secret:${secretName}` }, default_args: { day: 'mon' } })

    const dlg = await openRunDialog(page, spiders.okpv.id)
    await dlg.getByRole('button', { name: '预览命令' }).click()
    const box = dlg.locator('[data-test="run-preview"]')
    await expect(box).toBeVisible()
    const argv = box.locator('pre.argv')
    await expect(argv).toContainText('-m crawlo.cli run okpv')
    await expect(argv).toContainText('--fresh')
    await expect(argv).toContainText('STATS_RECORD_DIR=${RUN_DIR}/stats')  // 占位符原样
    await expect(argv).toContainText('CONCURRENCY=2')
    await expect(argv).toContainText('day=mon')
    await expect(box).toContainText(`API_TOKEN=secret:${secretName}`)
    await expect(box).toContainText('可用（领取时解析，预览不显示值）')
    await expect(box).not.toContainText(secretValue)
    // 预览不创建运行：对话框仍在、地址未跳转
    await expect(page).toHaveURL(/\/spiders\/\d+/)
    await dlg.getByRole('button', { name: '取消' }).click()
  })
})
