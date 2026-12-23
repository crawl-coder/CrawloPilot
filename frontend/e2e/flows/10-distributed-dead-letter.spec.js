// 流程 10（分布式运行 → 死信 → 重投）：分布式运行（2 worker）里 3 个请求连接失败、重试耗尽 → 进入 Crawlo 死信流
// → 死信管理按运行的命名空间查到 3 条 → 勾选 2 条"重试选中"重新入队、勾选 1 条"丢弃选中"
// → 同一命名空间再跑一次分布式运行，消费重投的请求（仍然失败，再次进入死信）
import { expect, expectMessage, uniqName, confirmBox, poll } from '../fixtures/index.js'
import { test, stopIfActive, pickOption } from '../fixtures/runs-helpers.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'
import { runHeaderStatus } from '../fixtures/flow-helpers.js'
import { seedClusterConnection, runDistributedViaUi, redisCli } from '../fixtures/dist-helpers.js'

test('分布式运行 → 死信 → 勾选重投 / 丢弃 → 下一次运行消费重投的请求', async ({ adminPage: page, api, stack }) => {
  test.skip(!stack.redisUrl, '本机没有 redis-server：分布式运行需要 Redis')
  test.setTimeout(300_000)
  const conn = await seedClusterConnection(api, stack, 'dlf')
  const spider = uniqIdent('dl')
  const { spiders } = await api.seedProject({ name: uniqName('flow-dl'), spiders: [{ name: spider, kind: 'deadletter' }] })
  const ns = uniqName('dlns')
  const base = `crawlo:${ns}:${spider}`
  const runs = []
  try {
    // 1. 分布式运行：正常页面成功、坏地址进入死信；运行本身成功结束
    runs.push(await runDistributedViaUi(page, spiders[spider].id, { connName: conn.name, workers: 2, namespace: ns }))
    const done = await api.waitRun(runs[0], ['success', 'failed', 'cancelled', 'lost'], 150_000)
    expect(done.status).toBe('success')
    await page.getByRole('button', { name: '刷新' }).click()
    await expect(runHeaderStatus(page)).toHaveText('成功')
    await poll(async () => Number(redisCli(stack.redisUrl, 'XLEN', `${base}:stream:failed`)) === 3, { what: '3 条死信' })

    // 2. 死信管理：选连接、按命名空间 / 爬虫查询
    await page.goto('/dead-letters')
    await page.locator('.filters .el-select').click()
    await pickOption(page, conn.name)
    await page.getByPlaceholder('项目名（PROJECT_NAME）').fill(ns)
    await page.getByPlaceholder('爬虫名').fill(spider)
    await page.getByRole('button', { name: '查询' }).click()
    const msgCard = page.locator('.el-card').filter({ hasText: '死信消息' })
    await expect(msgCard).toContainText('（共 3 条）')
    const rows = msgCard.locator('.el-table__body-wrapper .el-table__body tr')
    await expect(rows).toHaveCount(3)
    await expect(msgCard).toContainText('127.0.0.1:1/e2e-dead-letter-1')

    // 3. 勾选 2 条 → 重试选中（重新入队到主任务流）
    const retryBtn = msgCard.getByRole('button', { name: '重试选中' })
    await expect(retryBtn).toBeDisabled()
    await rows.filter({ hasText: 'e2e-dead-letter-1' }).locator('.el-checkbox').click()
    await rows.filter({ hasText: 'e2e-dead-letter-2' }).locator('.el-checkbox').click()
    await retryBtn.click()
    await expectMessage(page, '已重新入队 2 条，剩余死信 1 条')
    await expect(msgCard).toContainText('（共 1 条）')
    expect(redisCli(stack.redisUrl, 'XLEN', `${base}:stream:failed`)).toBe('1')

    // 4. 勾选剩下 1 条 → 丢弃选中
    await rows.first().locator('.el-checkbox').click()
    await msgCard.getByRole('button', { name: '丢弃选中' }).click()
    await confirmBox(page, '确定')
    await expectMessage(page, '已丢弃 1 条')
    await expect(msgCard).toContainText('（共 0 条）')

    // 5. 同一命名空间再跑一次分布式运行：重投的 2 个请求被消费（仍连不上 → 再次进入死信）
    runs.push(await runDistributedViaUi(page, spiders[spider].id, { connName: conn.name, workers: 2, namespace: ns }))
    const done2 = await api.waitRun(runs[1], ['success', 'failed', 'cancelled', 'lost'], 150_000)
    expect(done2.status).toBe('success')
    await page.goto('/dead-letters')
    await page.locator('.filters .el-select').click()
    await pickOption(page, conn.name)
    await page.getByPlaceholder('项目名（PROJECT_NAME）').fill(ns)
    await page.getByPlaceholder('爬虫名').fill(spider)
    await page.getByRole('button', { name: '查询' }).click()
    await expect(msgCard).not.toContainText('（共 0 条）')
    await expect(msgCard).toContainText('e2e-dead-letter-1')
    await expect(msgCard).toContainText('e2e-dead-letter-2')
  } finally {
    for (const id of runs) await stopIfActive(api, id)
    const keys = redisCli(stack.redisUrl, 'KEYS', `crawlo:${ns}:*`).split('\n').filter(Boolean)
    if (keys.length) redisCli(stack.redisUrl, 'DEL', ...keys)
    await api.del(`/cluster-connections/${conn.id}`).catch(() => {})
  }
})
