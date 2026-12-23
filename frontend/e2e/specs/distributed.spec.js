// 分布式运行（E2E 栈专用 Redis + 本机 Agent，2 个 worker 由同一台服务器的两个槽位领取）：
// 运行对话框选分布式 → 运行详情 worker 列表 / 分布式标记 / 按 worker 看日志 → 成功；
// 一个 worker 故意失败 → 降级成功标记；集群暂停 → 恢复 → 停止（Agent 执行 `crawlo cluster pause/resume/shutdown`）
import { expect, expectMessage, uniqName, confirmBox, poll } from '../fixtures/index.js'
import { test, stopIfActive } from '../fixtures/runs-helpers.js'
import { runHeaderStatus } from '../fixtures/flow-helpers.js'
import { seedClusterConnection, runDistributedViaUi } from '../fixtures/dist-helpers.js'

const workerRows = (page) => page.locator('.el-card').filter({ hasText: '执行进程' }).locator('.el-table__body-wrapper tr')

test.describe('分布式运行', () => {
  test.beforeEach(({ stack }) => {
    test.skip(!stack.redisUrl, '本机没有 redis-server：分布式运行需要 Redis')
  })

  test('运行对话框选分布式（2 worker）→ 详情 worker 列表与分布式标记 → 成功 → 按 worker 查看日志', async ({ adminPage: page, api, stack }) => {
    const conn = await seedClusterConnection(api, stack)
    const { spiders } = await api.seedProject({ name: uniqName('dist'), spiders: [{ name: 'okd', kind: 'ok' }] })
    const ns = uniqName('ns')
    const runId = await runDistributedViaUi(page, spiders.okd.id, { connName: conn.name, workers: 2, namespace: ns })
    try {
      await expect(page.locator('.el-page-header')).toContainText('分布式 · 2 workers')
      await api.waitRun(runId, ['success', 'failed', 'cancelled', 'lost'], 120_000)
      await page.getByRole('button', { name: '刷新' }).click()
      await expect(runHeaderStatus(page)).toHaveText('成功')
      // 集群命名空间与连接（不回显 Redis 地址里的密码 / 完整 URL）
      const ov = page.locator('.el-descriptions').first()
      await expect(ov).toContainText(ns)
      await expect(ov).toContainText(conn.name)
      await expect(ov).not.toContainText('redis://')
      // worker 列表：w0 / w1 均由本机服务器领取并成功
      await expect(workerRows(page)).toHaveCount(2)
      for (const w of ['w0', 'w1']) {
        const row = workerRows(page).filter({ hasText: w })
        await expect(row).toContainText(stack.serverName)
        await expect(row).toContainText('成功')
      }
      await expect(page.locator('.el-page-header')).not.toContainText('降级')
      // 按 worker 查看日志：切到日志页签并选中该 worker
      await workerRows(page).filter({ hasText: 'w1' }).getByRole('button', { name: '查看日志' }).click()
      await expect(page.locator('.el-tabs__item.is-active')).toHaveText('日志')
      const viewer = page.locator('.run-log-viewer')
      await expect(viewer).toBeVisible()
      await expect(viewer.locator('.toolbar .el-select').first()).toContainText('w1')
      const detail = await api.get(`/runs/${runId}`)
      expect(detail.distribution_mode).toBe('distributed')
      expect(detail.workers.map((w) => w.worker_id).sort()).toEqual(['w0', 'w1'])
      expect(detail.items).toBe(3)
    } finally {
      await stopIfActive(api, runId)
      await api.del(`/cluster-connections/${conn.id}`).catch(() => {})
    }
  })

  test('一个 worker 失败、另一个成功 → 运行成功并标记降级', async ({ adminPage: page, api, stack }) => {
    const conn = await seedClusterConnection(api, stack)
    const { spiders } = await api.seedProject({ name: uniqName('degr'), spiders: [{ name: 'dgr', kind: 'degrade' }] })
    const runId = await runDistributedViaUi(page, spiders.dgr.id, { connName: conn.name, workers: 2, namespace: uniqName('dg') })
    try {
      await api.waitRun(runId, ['success', 'failed', 'cancelled', 'lost'], 120_000)
      await page.getByRole('button', { name: '刷新' }).click()
      await expect(runHeaderStatus(page)).toHaveText('成功')
      await expect(page.locator('.el-page-header .el-tag', { hasText: '降级' })).toBeVisible()
      await expect(page.getByText('部分 worker 失败，但集群其余 worker 正常结束')).toBeVisible()
      await expect(workerRows(page).filter({ hasText: '失败' })).toHaveCount(1)
      await expect(workerRows(page).filter({ hasText: '成功' })).toHaveCount(1)
      const d = await api.get(`/runs/${runId}`)
      expect(d.degraded).toBe(true)
    } finally {
      await stopIfActive(api, runId)
      await api.del(`/cluster-connections/${conn.id}`).catch(() => {})
    }
  })

  test('集群暂停 → 已暂停（心跳继续）→ 集群恢复 → 集群停止', async ({ adminPage: page, api, stack }) => {
    const conn = await seedClusterConnection(api, stack)
    const { spiders } = await api.seedProject({ name: uniqName('dpz'), spiders: [{ name: 'slw', kind: 'slow' }] })
    const runId = await runDistributedViaUi(page, spiders.slw.id, { connName: conn.name, workers: 2, namespace: uniqName('pz') })
    try {
      await api.waitRun(runId, ['running'], 60_000)
      await page.getByRole('button', { name: '刷新' }).click()
      await page.getByRole('button', { name: '集群暂停' }).click()
      await expectMessage(page, '已请求集群暂停')
      await expect(runHeaderStatus(page)).toHaveText('已暂停', { timeout: 30_000 })
      // 暂停期间心跳照常上报
      const hb1 = (await api.get(`/runs/${runId}`)).last_heartbeat_at
      await poll(async () => (await api.get(`/runs/${runId}`)).last_heartbeat_at !== hb1, { timeout: 30_000, what: '暂停期间心跳更新' })
      expect((await api.get(`/runs/${runId}`)).status).toBe('paused')

      await page.getByRole('button', { name: '集群恢复' }).click()
      await expectMessage(page, '已请求集群恢复')
      await expect(runHeaderStatus(page)).toHaveText('运行中', { timeout: 30_000 })

      await page.getByRole('button', { name: '集群停止' }).click()
      await confirmBox(page)
      await api.waitRun(runId, ['cancelled', 'success', 'failed'], 90_000)
      await page.getByRole('button', { name: '刷新' }).click()
      await expect(runHeaderStatus(page)).toHaveText('已取消')
      // 两个 worker 都已结束
      const d = await api.get(`/runs/${runId}`)
      expect(d.workers.every((w) => !['running', 'paused', 'pending'].includes(w.status))).toBe(true)
    } finally {
      await stopIfActive(api, runId)
      await api.del(`/cluster-connections/${conn.id}`).catch(() => {})
    }
  })
})
