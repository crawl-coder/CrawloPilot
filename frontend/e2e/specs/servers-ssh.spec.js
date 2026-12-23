// 服务器 SSH 管理通道与一键安装 / 诊断 / 批量安装：本机没有可用的 SSH 目标（macOS 远程登录不应为测试打开，
// 也不应往 authorized_keys 里加测试公钥），因此管理通道指向一个不监听的端口（127.0.0.1:1），
// 测表单（保存 / 只写不读 / 删除）、按钮可用性、作业创建与"连接失败"的错误提示；真实安装 / 升级不在本机测
import { expect, expectMessage, uniqName, confirmBox, poll } from '../fixtures/index.js'
import { test, pickOption } from '../fixtures/admin-helpers.js'

const accessCard = (page) => page.locator('.el-card').filter({ hasText: '管理通道（SSH）' })
const jobsCard = (page) => page.locator('.el-card').filter({ hasText: '安装 / 升级 / 诊断作业' })
const field = (scope, label) => scope.locator('.el-form-item').filter({ has: scope.page().locator('.el-form-item__label', { hasText: label }) }).first()

test.describe('服务器 · SSH 管理通道（无可用 SSH 目标）', () => {
  test('管理通道：未配置时一键安装 / 诊断不可用 → 保存口令（只写不读）→ 一键安装与诊断作业因连接失败而失败 → 删除通道', async ({ adminPage: page, api }) => {
    test.setTimeout(180_000)
    const server = await api.post('/servers', { name: uniqName('ssh'), host: '127.0.0.1' })
    try {
      await page.goto(`/servers/${server.id}`)
      await expect(page.getByRole('button', { name: '一键安装' })).toBeDisabled()
      await expect(page.getByRole('button', { name: '诊断' })).toBeDisabled()
      await expect(page.getByRole('button', { name: '升级' })).toBeDisabled()
      await expect(jobsCard(page)).toContainText('暂无作业')

      const card = accessCard(page)
      await expect(field(card, '主机').locator('input')).toHaveAttribute('placeholder', '留空 = 127.0.0.1')
      const portInput = field(card, '端口 / 用户').locator('.el-input-number input')
      await portInput.fill('1')
      await portInput.blur()
      await field(card, '端口 / 用户').getByPlaceholder('root；非 root 需免密 sudo').fill('e2e')
      await card.locator('.el-radio', { hasText: '口令' }).click()
      await field(card, '口令').locator('input').fill('e2e-ssh-password')
      await card.getByRole('button', { name: '保存' }).click()
      await expectMessage(page, '管理通道已保存')
      await expect(card).toContainText('已保存口令')
      await expect(field(card, '口令').locator('input')).toHaveValue('')
      await expect(field(card, '口令').locator('input')).toHaveAttribute('placeholder', '留空 = 不修改')
      const access = await api.get(`/servers/${server.id}/access`)
      expect(access).toMatchObject({ configured: true, port: 1, user: 'e2e', auth_type: 'password', has_secret: true })
      expect(JSON.stringify(access)).not.toContain('e2e-ssh-password')

      // 一键安装 / 诊断：作业创建后连接失败（升级需要已注册的 Agent，仍不可用）
      await expect(page.getByRole('button', { name: '升级' })).toBeDisabled()
      await page.getByRole('button', { name: '一键安装' }).click()
      await expectMessage(page, '安装作业 #')
      await page.getByRole('button', { name: '诊断' }).click()
      await expectMessage(page, '诊断作业 #')
      await poll(async () => {
        const jobs = api.items(await api.get(`/servers/${server.id}/jobs`))
        return jobs.length >= 2 && jobs.every((j) => j.status === 'failed') ? jobs : null
      }, { timeout: 90_000, what: '作业因连接失败结束' })
      await jobsCard(page).getByRole('button', { name: '刷新' }).click()
      const rows = jobsCard(page).locator('.el-table__body tr')
      await expect(rows).toHaveCount(2)
      for (const type of ['安装', '诊断']) await expect(rows.filter({ hasText: type })).toContainText('失败')

      // 删除管理通道 → 按钮回到不可用
      await card.getByRole('button', { name: '删除' }).click()
      await confirmBox(page)
      await expectMessage(page, '已删除')
      await expect(page.getByRole('button', { name: '一键安装' })).toBeDisabled()
    } finally {
      await api.del(`/servers/${server.id}`).catch(() => {})
    }
  })

  test('批量安装 Agent v1：未配置管理通道的服务器标注出来；选中已配置的服务器提交 → 作业创建、结果列表', async ({ adminPage: page, api, stack }) => {
    const withAccess = await api.post('/servers', { name: uniqName('bat'), host: '127.0.0.1' })
    const noAccess = await api.post('/servers', { name: uniqName('bno'), host: '127.0.0.1' })
    await api.put(`/servers/${withAccess.id}/access`, { port: 1, user: 'e2e', auth_type: 'password', secret: 'x-e2e' })
    try {
      await page.goto('/servers')
      await page.getByRole('button', { name: '批量安装 Agent v1' }).click()
      const dlg = page.locator('.el-dialog:visible').filter({ hasText: '批量安装 Agent v1' })
      await expect(dlg.getByRole('button', { name: /安装/ }).last()).toBeDisabled()
      await dlg.locator('.el-select').first().click()
      await expect(page.locator('.el-select-dropdown__item:visible').filter({ hasText: noAccess.name })).toContainText('未配置管理通道')
      await page.keyboard.press('Escape')
      await pickOption(page, dlg.locator('.el-select').first(), withAccess.name, withAccess.name)
      await field(dlg, '控制面地址').locator('input').fill(stack.backendUrl)
      await dlg.locator('.el-dialog__footer .el-button--primary').click()
      await expectMessage(page, '安装作业已创建')
      await expect(dlg.locator('.el-table__body tr').filter({ hasText: withAccess.name })).toBeVisible()
      await poll(async () => api.items(await api.get(`/servers/${withAccess.id}/jobs`)).length >= 1, { what: '批量安装作业' })
    } finally {
      await api.del(`/servers/${withAccess.id}`).catch(() => {})
      await api.del(`/servers/${noAccess.id}`).catch(() => {})
    }
  })
})
