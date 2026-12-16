// 服务器：列表 / 筛选、详情、Agent 在线状态、生成安装命令 / 注册令牌、维护 / 排空、标签与容量、编辑、删除
// 状态变更只在本用例新建的服务器上做，不改 E2E 栈的本机服务器 e2e-local
import { expect, expectMessage, uniqName, confirmBox } from '../fixtures/index.js'
import { test, pickOption } from '../fixtures/runs-helpers.js'

const serverRow = (page, name) => page.locator('.el-table__body-wrapper .el-table__body tr').filter({ hasText: name })
const headerTags = (page) => page.locator('.el-page-header .el-tag')

async function switchState(page, label) {
  await page.getByRole('button', { name: '切换状态' }).click()
  await page.locator('.el-dropdown-menu__item:visible').filter({ hasText: label }).click()
  await confirmBox(page, '确定')
  await expectMessage(page, `已切换为 ${label}`)
  await expect(headerTags(page).first()).toHaveText(label)
}

test.describe('服务器', () => {
  test('列表：本机 Agent 在线、能力与版本；关键字 / Agent 状态筛选', async ({ adminPage: page, stack }) => {
    await page.goto('/servers')
    await expect(page.getByRole('heading', { name: '服务器' })).toBeVisible()
    const row = serverRow(page, stack.serverName)
    await expect(row).toContainText('正常')
    await expect(row).toContainText('在线')
    await expect(row).toContainText(/v\d/)
    await expect(row).toContainText('venv')
    await expect(row).toContainText('e2e=true')
    await expect(page.locator('.summary')).toContainText(/在线 [1-9]/)

    // 关键字
    await page.getByPlaceholder('搜索名称 / 地址').fill('no-such-server-xyz')
    await page.getByPlaceholder('搜索名称 / 地址').press('Enter')
    await expect(serverRow(page, stack.serverName)).toHaveCount(0)
    await page.getByPlaceholder('搜索名称 / 地址').fill(stack.serverName)
    await page.getByPlaceholder('搜索名称 / 地址').press('Enter')
    await expect(serverRow(page, stack.serverName)).toHaveCount(1)
    await page.getByPlaceholder('搜索名称 / 地址').fill('')
    await page.getByPlaceholder('搜索名称 / 地址').press('Enter')

    // Agent 状态：未安装 → 不含 e2e-local；在线 → 含
    await page.locator('.toolbar .el-select').filter({ hasText: 'Agent 状态' }).click()
    await pickOption(page, '未安装')
    await expect(serverRow(page, stack.serverName)).toHaveCount(0)
    await page.locator('.toolbar .el-select').nth(1).click()
    await pickOption(page, /^在线$/)
    await expect(serverRow(page, stack.serverName)).toHaveCount(1)
  })

  test('详情：本机服务器 Agent v1 在线（只读查看）', async ({ adminPage: page, api, stack }) => {
    await page.goto('/servers')
    await serverRow(page, stack.serverName).getByRole('button', { name: '详情' }).click()
    await expect(page).toHaveURL(new RegExp(`/servers/${stack.serverId}$`))
    await expect(page.locator('.page-title')).toHaveText(stack.serverName)
    await expect(headerTags(page).nth(0)).toHaveText('正常')
    await expect(headerTags(page).nth(1)).toHaveText('Agent 在线')
    const s = await api.get(`/servers/${stack.serverId}`)
    const agentCard = page.locator('.el-card').filter({ hasText: 'Agent v1' }).filter({ hasText: 'agent_id' })
    await expect(agentCard).toContainText(s.agent.agent_id)
    await expect(agentCard).toContainText('在线')
    await expect(agentCard).toContainText('venv')
    await expect(page.locator('.el-descriptions').filter({ hasText: '主机' }).first()).toContainText('127.0.0.1')
  })

  test('新建服务器（带标签）→ 未安装；生成安装命令 / 注册令牌；维护 / 排空 / 恢复；状态与容量；编辑；删除', async ({ adminPage: page, api }) => {
    const name = uniqName('srv')
    await page.goto('/servers')

    // 添加服务器：校验 → 填写
    await page.getByRole('button', { name: '添加服务器' }).click()
    const dlg = page.locator('.el-dialog').filter({ hasText: '添加服务器' })
    await dlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '请填写名称和主机地址')
    await dlg.getByPlaceholder('如 beijing-crawler-01').fill(name)
    await dlg.getByPlaceholder('IP 或域名').fill('10.255.0.1')
    await dlg.locator('.el-form-item').filter({ hasText: '机房' }).locator('input').fill('e2e-room')
    await dlg.getByRole('button', { name: '+ 添加标签' }).click()
    await dlg.getByPlaceholder('如 region').fill('zone')
    await dlg.getByPlaceholder('如 sh').fill('e2e')
    await dlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '已保存')
    const row = serverRow(page, name)
    await expect(row).toContainText('未安装')
    await expect(row).toContainText('zone=e2e')
    await expect(row).toContainText('10.255.0.1 · e2e-room')
    const created = (await api.get(`/servers?keyword=${name}`)).items[0]

    try {
      await row.getByRole('button', { name: '详情' }).click()
      await expect(page).toHaveURL(new RegExp(`/servers/${created.id}$`))
      await expect(headerTags(page).nth(1)).toHaveText('Agent 未安装')

      // 生成一行安装命令（只显示一次）
      await page.getByRole('button', { name: '生成一行安装命令' }).click()
      const cmdBox = page.locator('.secret-box').filter({ hasText: '安装命令（只显示这一次）' })
      await expect(cmdBox).toBeVisible()
      const cmd = await cmdBox.locator('textarea').inputValue()
      expect(cmd).toContain('cpe_')
      expect(cmd).toMatch(/crawlo_agent_v1|agent/)
      // 仅生成注册令牌：替换掉命令框
      await page.getByRole('button', { name: '仅生成注册令牌' }).click()
      const tokBox = page.locator('.secret-box').filter({ hasText: '注册令牌（只显示这一次）' })
      await expect(tokBox.locator('input')).toHaveValue(/^cpe_/)
      await expect(cmdBox).toHaveCount(0)
      expect((await api.get(`/servers/${created.id}`)).agent.enroll_pending).toBe(true)

      // 维护 → 排空 → 正常
      await switchState(page, '维护')
      expect((await api.get(`/servers/${created.id}`)).admin_state).toBe('maintenance')
      await switchState(page, '排空中')
      expect((await api.get(`/servers/${created.id}`)).admin_state).toBe('draining')
      await switchState(page, '正常')

      // 状态与容量：维护 + 槽位 3 + 新标签
      await page.getByRole('button', { name: '状态与容量' }).click()
      const adm = page.locator('.el-dialog').filter({ hasText: '状态与容量' })
      await adm.getByText('维护', { exact: true }).click()
      await adm.locator('.el-form-item').filter({ hasText: '槽位' }).locator('input').fill('3')
      await adm.getByRole('button', { name: '+ 添加标签' }).click()
      await adm.getByPlaceholder('如 region').last().fill('tier')
      await adm.getByPlaceholder('如 sh').last().fill('gold')
      await adm.getByRole('button', { name: '保存' }).click()
      await expect(adm).toBeHidden()
      await expect(headerTags(page).first()).toHaveText('维护')
      const labelsCell = page.locator('.el-descriptions').filter({ hasText: '主机' }).first()
      await expect(labelsCell).toContainText('zone=e2e')
      await expect(labelsCell).toContainText('tier=gold')
      const s1 = await api.get(`/servers/${created.id}`)
      expect(s1).toMatchObject({ admin_state: 'maintenance', slots_total: 3, labels: { zone: 'e2e', tier: 'gold' } })

      // 编辑：备注
      await page.getByRole('button', { name: '编辑', exact: true }).click()
      const edit = page.locator('.el-dialog').filter({ hasText: '编辑服务器' })
      await expect(edit.getByPlaceholder('如 beijing-crawler-01')).toHaveValue(name)
      await edit.locator('textarea').fill('e2e 备注')
      await edit.getByRole('button', { name: '保存' }).click()
      await expectMessage(page, '已保存')
      await expect(labelsCell).toContainText('e2e 备注')

      // 删除
      await page.locator('.header-actions').getByRole('button', { name: '删除' }).click()
      await confirmBox(page, '确定')
      await expectMessage(page, '服务器已删除')
      await expect(page).toHaveURL(/\/servers$/)
      await expect(serverRow(page, name)).toHaveCount(0)
      expect((await api.raw('GET', `/servers/${created.id}`)).status).toBe(404)
    } finally {
      if ((await api.raw('GET', `/servers/${created.id}`)).status === 200) await api.del(`/servers/${created.id}`)
    }
  })

  test('列表删除服务器（未注册的空服务器）', async ({ adminPage: page, api }) => {
    const name = uniqName('srvd')
    await api.post('/servers', { name, host: '10.255.0.2' })
    await page.goto('/servers')
    await serverRow(page, name).getByRole('button', { name: '删除' }).click()
    await confirmBox(page, '确定')
    await expectMessage(page, '服务器已删除')
    await expect(serverRow(page, name)).toHaveCount(0)
  })
})
