// 死信管理（补充，需要栈的专用 Redis）：团队级集群连接（描述 / 启用）→ 编辑连接（改名、停用、地址留空不变）；
// 只填项目名回车查询 → 流统计表"查看死信"切到该爬虫 → 刷新
import crypto from 'node:crypto'
import { expect, expectMessage, uniqName, confirmBox } from '../fixtures/index.js'
import { test, pickOption } from '../fixtures/admin-helpers.js'
import { redisCli } from '../fixtures/dist-helpers.js'

test.describe('死信管理（补充）', () => {
  test.beforeEach(({ stack }) => {
    test.skip(!stack.redisUrl, '本机没有 redis-server：死信需要 Redis')
  })

  test('团队级连接（描述 / 启用）→ 编辑（改名、停用）；回车查询 → 查看死信 → 刷新', async ({ adminPage: page, api, stack }) => {
    const name = uniqName('dlt')
    const project = `e2edlm_${crypto.randomBytes(3).toString('hex')}`
    const base = `crawlo:${project}:dlmspider`
    redisCli(stack.redisUrl, 'XADD', `${base}:stream:failed`, '*', 'url', `${stack.demoUrl}/news/9`, 'retry_count', '3',
      'dead_at', String(Date.now() / 1000), 'dead_reason', 'e2e more', 'original_message_id', '0-9')
    try {
      await page.goto('/dead-letters')
      await page.getByRole('button', { name: '管理连接' }).click()
      const dlg = page.locator('.el-dialog:visible').filter({ hasText: '集群连接' })
      await dlg.locator('.el-form-item').filter({ hasText: '名称' }).first().locator('input').fill(name)
      await pickOption(page, dlg.locator('.el-form-item').filter({ hasText: '归属' }).locator('.el-select'), '默认团队')
      await dlg.getByPlaceholder('redis://[:password@]host:6379/0 或 rediss://...').fill(stack.redisUrl)
      await dlg.locator('.el-form-item').filter({ hasText: '描述' }).locator('input, textarea').first().fill('e2e 团队级连接')
      await dlg.getByRole('button', { name: '创建' }).click()
      await expectMessage(page, '集群连接已创建')
      const row = dlg.locator('.el-table__body tr').filter({ hasText: name })
      await expect(row).toContainText('默认团队')

      // 编辑：改名 + 停用，地址留空保持不变
      await row.getByRole('button', { name: '编辑' }).click()
      await expect(dlg.getByPlaceholder('redis://[:password@]host:6379/0 或 rediss://...')).toHaveValue('')
      await dlg.locator('.el-form-item').filter({ hasText: '名称' }).first().locator('input').fill(`${name}-v2`)
      await dlg.locator('.el-form-item').filter({ hasText: '启用' }).first().locator('.el-switch').click()
      await dlg.getByRole('button', { name: '保存' }).click()
      await expectMessage(page, '集群连接已更新')
      // 停用的连接默认不在列表里：带 include_inactive 查
      const conn = (await api.get('/cluster-connections?include_inactive=true')).find((c) => c.name === `${name}-v2`)
      expect(conn).toMatchObject({ is_active: false, description: 'e2e 团队级连接' })
      expect(conn.port).toBe(Number(new URL(stack.redisUrl).port))
      // 重新启用后用于查询
      await api.patch(`/cluster-connections/${conn.id}`, { is_active: true })
      await dlg.locator('.el-dialog__footer').getByRole('button', { name: '关闭' }).click()

      await page.reload()
      await page.locator('.filters .el-select').click()
      await page.locator('.el-select-dropdown__item:visible').filter({ hasText: `${name}-v2` }).first().click()
      const proj = page.getByPlaceholder('项目名（PROJECT_NAME）')
      await proj.fill(project)
      await proj.press('Enter')
      const statsCard = page.locator('.el-card').filter({ hasText: '死信总数' })
      const streamRow = statsCard.locator('.el-table__body tr').filter({ hasText: 'dlmspider' })
      await expect(streamRow).toBeVisible()
      await streamRow.getByRole('button', { name: '查看死信' }).click()
      await expect(page.getByPlaceholder('爬虫名')).toHaveValue('dlmspider')
      const msgCard = page.locator('.el-card').filter({ hasText: '死信消息' })
      await expect(msgCard).toContainText('（共 1 条）')
      await expect(msgCard).toContainText('e2e more')
      // 刷新：外部新增一条后刷新可见
      redisCli(stack.redisUrl, 'XADD', `${base}:stream:failed`, '*', 'url', `${stack.demoUrl}/news/8`, 'retry_count', '3',
        'dead_at', String(Date.now() / 1000), 'dead_reason', 'e2e more 2', 'original_message_id', '0-8')
      await page.locator('.filters').getByRole('button', { name: '刷新' }).click()
      await expect(msgCard).toContainText('（共 2 条）')

      // 删除连接
      await page.getByRole('button', { name: '管理连接' }).click()
      await dlg.locator('.el-table__body tr').filter({ hasText: `${name}-v2` }).getByRole('button', { name: '删除' }).click()
      await confirmBox(page, '确定')
      await expectMessage(page, '已删除')
    } finally {
      redisCli(stack.redisUrl, 'DEL', `${base}:stream:failed`)
      for (const c of await api.get('/cluster-connections?include_inactive=true')) {
        if (c.name.startsWith(name)) await api.del(`/cluster-connections/${c.id}`)
      }
    }
  })
})
