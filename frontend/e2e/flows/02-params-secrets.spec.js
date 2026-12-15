// 流程 2（参数与密钥）：项目设置建密钥 → 爬虫默认 env 写 secret:<名> → 运行 → 运行详情 env 显示 ******、日志中密钥值被打码
import crypto from 'node:crypto'
import zlib from 'node:zlib'
import { test, expect, expectMessage } from '../fixtures/index.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'
import { dialogByTitle, openTab, runFromSpiderDetail, runHeaderStatus } from '../fixtures/flow-helpers.js'

test('参数与密钥：项目密钥 → 爬虫默认 env 引用 → 运行详情与日志打码', async ({ adminPage: page, api, stack }) => {
  const spider = uniqIdent('sec')
  const seed = await api.seedProject({ name: `e2e-flow-sec-${spider}`, spiders: [{ name: spider, kind: 'secret' }] })
  const secretName = `E2E_FLOW_${crypto.randomBytes(3).toString('hex').toUpperCase()}`
  const secretValue = `TopSecret-${crypto.randomBytes(6).toString('hex')}`

  // 1. 项目设置 → 密钥管理 → 新建项目级密钥
  await page.goto(`/projects/${seed.project.id}?tab=settings`)
  const sm = page.locator('.secret-manager')
  await sm.getByRole('button', { name: '新建密钥' }).click()
  const sdlg = dialogByTitle(page, '新建密钥')
  await sdlg.getByPlaceholder('如 WEBSITE_PASSWORD（不含空白与冒号）').fill(secretName)
  await sdlg.getByPlaceholder('请输入密钥值（只写不读）').fill(secretValue)
  await sdlg.getByRole('button', { name: '保存' }).click()
  await expect(sdlg).toBeHidden()
  await expect(sm.locator('.el-table__body tr').filter({ hasText: secretName })).toContainText('项目级')
  await expect(page.locator('body')).not.toContainText(secretValue)

  // 2. 爬虫设置：默认环境变量 E2E_SECRET = secret:<名>
  await page.goto(`/spiders/${seed.spiders[spider].id}`)
  await openTab(page, '设置')
  const pane = page.locator('.spider-settings-tab')
  const envItem = pane.locator('.el-form-item').filter({ has: page.locator('.el-form-item__label', { hasText: '默认环境变量' }) })
  await envItem.getByPlaceholder('如 API_REGION').fill('E2E_SECRET')
  await envItem.getByPlaceholder('值，或 secret:<名称>').fill(`secret:${secretName}`)
  await pane.getByRole('button', { name: '保存设置' }).click()
  await expectMessage(page, '设置已保存')
  expect((await api.get(`/spiders/${seed.spiders[spider].id}`)).default_env).toEqual({ E2E_SECRET: `secret:${secretName}` })

  // 3. 运行
  const runId = await runFromSpiderDetail(page, seed.spiders[spider].id, { serverName: stack.serverName })
  await expect(runHeaderStatus(page)).toHaveText('成功', { timeout: 90_000 })

  // 4. 运行详情：env 显示 ******，不出现明文
  const params = page.locator('.el-card').filter({ hasText: '环境变量' }).first()
  await expect(params).toContainText('E2E_SECRET=******')
  await expect(page.locator('body')).not.toContainText(secretValue)
  const run = await api.get(`/runs/${runId}`)
  expect(run.env).toEqual({ E2E_SECRET: '******' })
  expect(JSON.stringify(run)).not.toContain(secretValue)

  // 5. 日志：爬虫打印了密钥值（stdout 与 logger 各一次），平台展示时已打码
  await openTab(page, '日志')
  const logBox = page.locator('.log-box')
  await expect(logBox).toContainText('E2E_SECRET=******')
  await expect(logBox).toContainText('E2E_SECRET in log: ******')
  await expect(logBox).not.toContainText(secretValue)
  // 接口与下载的日志同样不含明文
  const logs = await api.get(`/runs/${runId}/logs?limit=1000`)
  expect(JSON.stringify(logs)).not.toContain(secretValue)
  // 日志下载（gzip）
  const res = await fetch(`${api.base}/runs/${runId}/logs/download`, { headers: { Authorization: `Bearer ${api.token}` } })
  expect(res.status).toBe(200)
  const text = zlib.gunzipSync(Buffer.from(await res.arrayBuffer())).toString('utf8')
  expect(text).not.toContain(secretValue)
  expect(text).toContain('E2E_SECRET=******')
})
