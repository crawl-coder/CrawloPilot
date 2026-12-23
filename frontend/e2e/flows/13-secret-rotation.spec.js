// 流程 13（密钥轮换）：项目密钥 + 爬虫默认 env 引用 → 运行 1 拿到旧值 → 项目设置里"编辑/改值"轮换
// → 运行 2 拿到新值（爬虫打印值的 SHA-256 前缀；值本身在日志里打码，两次都不出现明文）
import crypto from 'node:crypto'
import { test, expect, expectMessage, uniqName } from '../fixtures/index.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'
import { dialogByTitle, runFromSpiderDetail, runHeaderStatus, openTab } from '../fixtures/flow-helpers.js'

const sha16 = (v) => crypto.createHash('sha256').update(v).digest('hex').slice(0, 16)

async function shaInLog(api, runId) {
  const logs = await api.get(`/runs/${runId}/logs?q=E2E_SECRET_SHA&limit=20`)
  const m = logs.lines.map((l) => l.text).join('\n').match(/E2E_SECRET_SHA=([0-9a-f]{16})/)
  return m && m[1]
}

test('密钥轮换后，下一次运行使用新值', async ({ adminPage: page, api }) => {
  test.setTimeout(240_000)
  const spider = uniqIdent('rot')
  const seed = await api.seedProject({ name: uniqName('flow-rot'), spiders: [{ name: spider, kind: 'secret' }] })
  const spiderId = seed.spiders[spider].id
  const secretName = `E2E_ROT_${crypto.randomBytes(3).toString('hex').toUpperCase()}`
  const oldValue = `Old-${crypto.randomBytes(6).toString('hex')}`
  const newValue = `New-${crypto.randomBytes(6).toString('hex')}`
  await api.post('/secrets', { name: secretName, value: oldValue, project_id: seed.project.id })
  await api.put(`/spiders/${spiderId}`, { default_env: { E2E_SECRET: `secret:${secretName}` } })

  // 1. 运行 1：旧值
  const run1 = await runFromSpiderDetail(page, spiderId)
  await expect(runHeaderStatus(page)).toHaveText('成功', { timeout: 90_000 })
  expect(await shaInLog(api, run1)).toBe(sha16(oldValue))
  expect(JSON.stringify(await api.get(`/runs/${run1}/logs?limit=1000`))).not.toContain(oldValue)

  // 2. 项目设置 → 密钥管理 → 编辑/改值（值只写不读，编辑框为空）
  await page.goto(`/projects/${seed.project.id}?tab=settings`)
  const sm = page.locator('.secret-manager')
  const row = sm.locator('.el-table__body tr').filter({ hasText: secretName })
  await row.getByRole('button', { name: '编辑/改值' }).click()
  const dlg = dialogByTitle(page, '编辑密钥')
  const valueInput = dlg.getByPlaceholder('留空保持原值（只写不读，不会回显）')
  await expect(valueInput).toHaveValue('')
  await valueInput.fill(newValue)
  await dlg.getByRole('button', { name: '保存' }).click()
  await expectMessage(page, '密钥已更新')
  await expect(page.locator('body')).not.toContainText(newValue)

  // 3. 运行 2：新值；运行 2 的日志不含新旧明文
  const run2 = await runFromSpiderDetail(page, spiderId)
  await expect(runHeaderStatus(page)).toHaveText('成功', { timeout: 90_000 })
  expect(await shaInLog(api, run2)).toBe(sha16(newValue))
  expect(await shaInLog(api, run1)).toBe(sha16(oldValue))
  const log2 = JSON.stringify(await api.get(`/runs/${run2}/logs?limit=1000`))
  expect(log2).not.toContain(newValue)
  expect(log2).toContain('E2E_SECRET=******')
  await openTab(page, '日志')
  await expect(page.locator('.log-box')).toContainText('E2E_SECRET=******')
  await expect(page.locator('.log-box')).not.toContainText(newValue)
})

// 回归（方案 A）：领取时把密钥值加密存为运行快照，日志按"快照 + 当前值"打码；
// 密钥轮换（或删除）后，旧运行日志里的旧值仍被打码
test('密钥轮换后，旧运行日志里的旧值仍打码', async ({ adminPage: page, api }) => {
  test.setTimeout(180_000)
  const spider = uniqIdent('rotk')
  const seed = await api.seedProject({ name: uniqName('flow-rotk'), spiders: [{ name: spider, kind: 'secret' }] })
  const secretName = `E2E_ROTK_${crypto.randomBytes(3).toString('hex').toUpperCase()}`
  const oldValue = `Old-${crypto.randomBytes(6).toString('hex')}`
  const secret = await api.post('/secrets', { name: secretName, value: oldValue, project_id: seed.project.id })
  await api.put(`/spiders/${seed.spiders[spider].id}`, { default_env: { E2E_SECRET: `secret:${secretName}` } })
  const run1 = await api.startRun(seed.spiders[spider].id)
  await api.waitRun(run1.id)
  await api.patch(`/secrets/${secret.id}`, { value: `New-${crypto.randomBytes(6).toString('hex')}` })
  await page.goto(`/tasks/${run1.id}?tab=logs`)
  await expect(page.locator('.log-box')).toContainText('E2E_SECRET')
  expect(JSON.stringify(await api.get(`/runs/${run1.id}/logs?limit=1000`))).not.toContain(oldValue)
  await expect(page.locator('.log-box')).not.toContainText(oldValue)
  // 删除密钥后同样打码
  await api.del(`/secrets/${secret.id}`)
  expect(JSON.stringify(await api.get(`/runs/${run1.id}/logs?limit=1000`))).not.toContain(oldValue)
})
