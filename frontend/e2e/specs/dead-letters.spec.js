// 死信：页面加载与空状态；用 E2E 栈专用 Redis（stack.redisUrl，默认 9152 端口）建集群连接，
// 预置 Crawlo 格式的死信流，测查询 / 统计 / 重试 / 丢弃 / 重试全部，最后删除连接
import { execFileSync } from 'node:child_process'
import crypto from 'node:crypto'
import { expect, expectMessage, uniqName, confirmBox } from '../fixtures/index.js'
import { test, pickOption } from '../fixtures/runs-helpers.js'

function redisCli(redisUrl, ...args) {
  const u = new URL(redisUrl)
  const db = (u.pathname || '/0').slice(1) || '0'
  return execFileSync(process.env.E2E_REDIS_CLI || 'redis-cli', ['-h', u.hostname, '-p', u.port, '-n', db, ...args],
    { encoding: 'utf8' }).trim()
}

test.describe('死信管理', () => {
  test('页面加载：统计卡与消息表空状态；无连接时提示创建', async ({ adminPage: page, api }) => {
    const conns = await api.get('/cluster-connections')
    await page.goto('/dead-letters')
    await expect(page.getByRole('heading', { name: '死信管理' })).toBeVisible()
    await expect(page.getByText('死信总数')).toBeVisible()
    await expect(page.getByText('暂无死信消息（请选择集群连接、项目名与爬虫名）')).toBeVisible()
    await expect(page.getByRole('button', { name: '管理连接' })).toBeVisible()
    const hint = page.getByText('还没有可用的集群连接')
    if (!conns.length) await expect(hint).toBeVisible()
    else await expect(hint).toHaveCount(0)
  })

  test('集群连接（专用 Redis）：新建 → 查询死信 → 重试 / 丢弃 / 重试全部 → 删除连接', async ({ adminPage: page, api, stack }) => {
    test.skip(!stack.redisUrl, '本机没有 redis-server：只测空状态')
    const connName = uniqName('dl')
    const project = `e2edl_${crypto.randomBytes(3).toString('hex')}`
    const spider = 'dlspider'
    const base = `crawlo:${project}:${spider}`
    // 预置 3 条死信（字段与 Crawlo 1.8 死信流一致）
    const ids = []
    for (let i = 1; i <= 3; i++) {
      ids.push(redisCli(stack.redisUrl, 'XADD', `${base}:stream:failed`, '*',
        'url', `${stack.demoUrl}/news/${i}`, 'retry_count', '3', 'dead_at', String(Date.now() / 1000),
        'dead_reason', `e2e error ${i}`, 'original_message_id', `0-${i}`))
    }

    try {
      await page.goto('/dead-letters')
      // 新建连接（平台级）
      await page.getByRole('button', { name: '管理连接' }).click()
      const dlg = page.locator('.el-dialog').filter({ hasText: '新建集群连接' })
      await dlg.getByRole('button', { name: '创建' }).click()
      await expectMessage(page, '请填写连接名称')
      await dlg.locator('.el-form-item').filter({ hasText: '名称' }).first().locator('input').fill(connName)
      await dlg.locator('.el-form-item').filter({ hasText: '归属' }).locator('.el-select').click()
      await pickOption(page, '平台级（仅管理员）')
      await dlg.getByPlaceholder('redis://[:password@]host:6379/0 或 rediss://...').fill(stack.redisUrl)
      await dlg.getByRole('button', { name: '创建' }).click()
      await expectMessage(page, '集群连接已创建')
      const connRow = dlg.locator('.el-table__body tr').filter({ hasText: connName })
      const port = new URL(stack.redisUrl).port
      await expect(connRow).toContainText(`127.0.0.1:${port}`)
      await expect(connRow).toContainText('平台级')
      // 地址只写不读：列表不回显完整 URL
      await expect(dlg.locator('.el-table')).not.toContainText('redis://')
      // 创建后表单清空（回到新建状态），再点"创建"不会重复创建同名连接
      await expect(dlg.locator('.el-form-item').filter({ hasText: '名称' }).first().locator('input')).toHaveValue('')
      await expect(dlg.getByPlaceholder('redis://[:password@]host:6379/0 或 rediss://...')).toHaveValue('')
      await dlg.getByRole('button', { name: '创建' }).click()
      await expectMessage(page, '请填写连接名称')
      await expect(dlg.locator('.el-table__body tr').filter({ hasText: connName })).toHaveCount(1)
      await dlg.getByRole('button', { name: '关闭', exact: true }).click()

      // 选中连接 → 按项目 / 爬虫查询
      await page.locator('.filters .el-select').click()
      await pickOption(page, connName)
      await page.getByPlaceholder('项目名（PROJECT_NAME）').fill(project)
      await page.getByPlaceholder('爬虫名').fill(spider)
      await page.getByRole('button', { name: '查询' }).click()
      const statsCard = page.locator('.el-card').filter({ hasText: '死信总数' })
      await expect(statsCard.locator('.el-descriptions')).toContainText('3')
      await expect(statsCard.locator('.el-table__body tr').filter({ hasText: project })).toContainText(spider)
      const msgCard = page.locator('.el-card').filter({ hasText: '死信消息' })
      await expect(msgCard).toContainText('（共 3 条）')
      const msgRows = msgCard.locator('.el-table__body-wrapper .el-table__body tr')
      await expect(msgRows).toHaveCount(3)
      await expect(msgCard).toContainText('e2e error 2')
      await expect(msgCard).toContainText(`${stack.demoUrl}/news/1`)

      // 重试一条 → 回到主任务流
      await msgRows.filter({ hasText: ids[0] }).getByRole('button', { name: '重试' }).click()
      await expectMessage(page, '已重新入队 1 条，剩余死信 2 条')
      await expect(msgCard).toContainText('（共 2 条）')
      expect(redisCli(stack.redisUrl, 'XLEN', `${base}:stream:tasks`)).toBe('1')

      // 丢弃一条
      await msgRows.filter({ hasText: ids[1] }).getByRole('button', { name: '丢弃' }).click()
      await confirmBox(page, '确定')
      await expectMessage(page, '已丢弃 1 条')
      await expect(msgCard).toContainText('（共 1 条）')

      // 重试全部（最近 100）
      await msgCard.getByRole('button', { name: '重试全部（最近 100）' }).click()
      await confirmBox(page, '确定')
      await expectMessage(page, '已重新入队 1 条，剩余死信 0 条')
      await expect(msgCard).toContainText('（共 0 条）')
      expect(redisCli(stack.redisUrl, 'XLEN', `${base}:stream:failed`)).toBe('0')
      expect(redisCli(stack.redisUrl, 'XLEN', `${base}:stream:tasks`)).toBe('2')

      // 删除连接
      await page.getByRole('button', { name: '管理连接' }).click()
      const dlg2 = page.locator('.el-dialog').filter({ hasText: '集群连接' })
      await dlg2.locator('.el-table__body tr').filter({ hasText: connName }).getByRole('button', { name: '删除' }).click()
      await confirmBox(page, '确定')
      await expectMessage(page, '已删除')
      await expect(dlg2.locator('.el-table__body tr').filter({ hasText: connName })).toHaveCount(0)
    } finally {
      redisCli(stack.redisUrl, 'DEL', `${base}:stream:failed`, `${base}:stream:tasks`)
      for (const c of await api.get('/cluster-connections')) {
        if (c.name === connName) await api.del(`/cluster-connections/${c.id}`)
      }
    }
  })
})
