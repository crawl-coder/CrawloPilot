// 分布式运行 / 死信用例的辅助：集群连接、运行对话框选分布式、专用 Redis 的 redis-cli
import { execFileSync } from 'node:child_process'
import { expect, uniqName } from './index.js'
import { pickOption } from './admin-helpers.js'

/** 建平台级集群连接（指向栈的专用 Redis），返回连接 */
export async function seedClusterConnection(api, stack, label = 'cc') {
  return api.post('/cluster-connections', { name: uniqName(label), redis_url: stack.redisUrl, team_id: null })
}

/** 爬虫详情 → 运行对话框选分布式（连接、worker 数、命名空间）→ 确认，返回运行 ID */
export async function runDistributedViaUi(page, spiderId, { connName, workers = 2, namespace }) {
  await page.goto(`/spiders/${spiderId}`)
  await page.getByRole('button', { name: '运行', exact: true }).click()
  const dlg = page.locator('.el-dialog:visible').filter({ hasText: '运行爬虫 -' })
  await expect(dlg).toBeVisible()
  await dlg.locator('.el-radio-button', { hasText: '分布式' }).click()
  await pickOption(page, dlg.locator('.el-form-item', { hasText: '集群连接' }).locator('.el-select'), connName)
  const wc = dlg.locator('.el-form-item', { hasText: 'Worker 数' }).locator('input')
  await wc.fill(String(workers))
  await wc.blur()
  if (namespace) await dlg.locator('.el-form-item', { hasText: '项目命名空间' }).locator('input').fill(namespace)
  await dlg.getByRole('button', { name: '确认运行' }).click()
  await expect(page).toHaveURL(/\/tasks\/\d+/)
  return Number(page.url().match(/\/tasks\/(\d+)/)[1])
}

/** 对栈的专用 Redis 执行 redis-cli（E2E_REDIS_CLI 可覆盖可执行文件） */
export function redisCli(redisUrl, ...args) {
  const u = new URL(redisUrl)
  const db = (u.pathname || '/0').slice(1) || '0'
  return execFileSync(process.env.E2E_REDIS_CLI || 'redis-cli', ['-h', u.hostname, '-p', u.port, '-n', db, ...args],
    { encoding: 'utf8' }).trim()
}
