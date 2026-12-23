// 服务器（界面补充）：人设状态筛选、刷新、添加服务器（团队 / 槽位 / 备注）、页签切换、旧通道（类型筛选 / 编辑 / 删除）、
// 详情返回、切换为停用、状态与容量（团队归属 / 单用户隔离警告）、Agent 面板（控制面地址 / 停用旧 Agent / 复制命令与令牌）。
// 所有状态变更只在本用例新建的服务器上做，不动 E2E 栈的本机服务器 e2e-local。
import { expect, expectMessage, uniqName, confirmBox, dialog, formItem } from '../fixtures/index.js'
import { test, sqliteExec, pickOption } from '../fixtures/admin-helpers.js'

const serverRow = (page, name) => page.locator('.el-table__body-wrapper .el-table__body tr').filter({ hasText: name })
const headerTags = (page) => page.locator('.el-page-header .el-tag')
const keywordInput = (page) => page.getByPlaceholder('搜索名称 / 地址')

async function filterKeyword(page, kw) {
  await keywordInput(page).fill(kw)
  await keywordInput(page).press('Enter')
}

/**
 * 旧通道：LEGACY_EXECUTORS=false（默认）时新建接口拒绝（POST /nodes、POST /servers/:id/nodes 返回 400），
 * 而列表 / 编辑 / 删除仍可用。这里直接往 E2E 栈的 SQLite 插入一条旧通道记录（status 按枚举名存储；数值列须非空，否则列表接口的响应校验失败）。
 */
function insertLegacyNode({ name, type, serverId, port }) {
  sqliteExec(
    'insert into node (name, host, port, connect_type, ssh_host, ssh_port, ssh_user, status, server_id, labels, ' +
    'cpu_cores, memory_total, disk_total, cpu_usage, memory_usage, disk_usage, agent_status, container_count, created_at, updated_at) ' +
    "values (?, '127.0.0.1', ?, ?, '127.0.0.1', ?, 'root', 'OFFLINE', ?, '{}', 0, 0, 0, 0, 0, 0, 'offline', 0, datetime('now'), datetime('now'))",
    [name, port, type, port, serverId]
  )
}

test.describe('服务器（界面补充）', () => {
  test('列表：人设状态筛选（正常 / 维护 / 排空中 / 停用）、刷新显示接口新建的服务器', async ({ adminPage: page, api }) => {
    const base = uniqName('sflt')
    const created = []
    try {
      const states = { a: 'active', m: 'maintenance', d: 'draining', x: 'disabled' }
      for (const [suffix, state] of Object.entries(states)) {
        const s = await api.post('/servers', { name: `${base}-${suffix}`, host: '127.0.0.1' })
        created.push(s)
        if (state !== 'active') await api.patch(`/servers/${s.id}/admin`, { admin_state: state })
      }
      await page.goto('/servers')
      await filterKeyword(page, base)
      await expect(serverRow(page, base)).toHaveCount(4)
      const stateSelect = page.locator('.toolbar .el-select').filter({ hasText: '人设状态' })
      for (const [suffix, label] of [['m', '维护'], ['d', '排空中'], ['x', '停用'], ['a', '正常']]) {
        await pickOption(page, page.locator('.toolbar .el-select').nth(0), label)
        await expect(serverRow(page, base)).toHaveCount(1)
        await expect(serverRow(page, `${base}-${suffix}`)).toContainText(label)
      }
      // 清空人设状态筛选：四台都回来
      await page.locator('.toolbar .el-select').nth(0).hover()
      await page.locator('.toolbar .el-select').nth(0).locator('.el-select__clear').click()
      await expect(serverRow(page, base)).toHaveCount(4)
      await expect(stateSelect).toHaveCount(1)

      // 刷新：接口新建一台同前缀的服务器，界面点"刷新"后出现
      const late = await api.post('/servers', { name: `${base}-late`, host: '127.0.0.2' })
      created.push(late)
      await expect(serverRow(page, `${base}-late`)).toHaveCount(0)
      await page.locator('.toolbar').getByRole('button', { name: '刷新' }).click()
      await expect(serverRow(page, `${base}-late`)).toHaveCount(1)
      await expect(serverRow(page, base)).toHaveCount(5)
    } finally {
      for (const s of created) await api.del(`/servers/${s.id}`).catch(() => {})
    }
  })

  test('添加服务器：选择团队、设置槽位与备注 → 列表与详情显示', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('srvt') })
    const name = uniqName('sadd')
    try {
      await page.goto('/servers')
      await page.getByRole('button', { name: '添加服务器' }).click()
      const dlg = dialog(page, '添加服务器')
      await formItem(dlg, '名称').locator('input').fill(name)
      await formItem(dlg, '主机地址').locator('input').fill('10.9.8.7')
      await pickOption(page, formItem(dlg, '团队').locator('.el-select'), team.name)
      const slots = formItem(dlg, '槽位').locator('input')
      await slots.fill('3')
      await slots.blur()
      await formItem(dlg, '备注').locator('textarea').fill('e2e 备注：机房 A 机柜 3')
      await dlg.getByRole('button', { name: '保存' }).click()
      await expectMessage(page, '已保存')
      await filterKeyword(page, name)
      const row = serverRow(page, name)
      await expect(row).toContainText(team.name)
      const s = api.items(await api.get(`/servers?keyword=${name}`)).find((x) => x.name === name)
      expect(s).toMatchObject({ team_id: team.id, slots_total: 3, description: 'e2e 备注：机房 A 机柜 3' })
      await row.getByRole('button', { name: '详情' }).click()
      const overview = page.locator('.el-descriptions').filter({ hasText: '主机' }).first()
      await expect(overview).toContainText(team.name)
      await expect(overview).toContainText('e2e 备注：机房 A 机柜 3')
      await expect(page.locator('.el-card').filter({ hasText: 'agent_id' })).toContainText('设置 3')
    } finally {
      const s = api.items(await api.get(`/servers?keyword=${name}`)).find((x) => x.name === name)
      if (s) await api.del(`/servers/${s.id}`).catch(() => {})
    }
  })

  test('页签切换 服务器 / 旧通道；旧通道类型筛选、编辑、删除', async ({ adminPage: page, api }) => {
    const server = await api.post('/servers', { name: uniqName('slg'), host: '127.0.0.1' })
    const sshName = uniqName('lgssh')
    const dockerName = uniqName('lgdk')
    insertLegacyNode({ name: sshName, type: 'ssh', serverId: server.id, port: 2201 })
    insertLegacyNode({ name: dockerName, type: 'docker', serverId: server.id, port: 2375 })
    const legacyRow = (n) => page.locator('.legacy .el-table__body-wrapper .el-table__body tr').filter({ hasText: n })
    try {
      await page.goto('/servers')
      await expect(page.locator('.el-tabs__item.is-active')).toContainText('服务器 (')
      await page.locator('.el-tabs__item', { hasText: '旧通道（弃用）' }).click()
      await expect(page.locator('.legacy-alert')).toContainText('LEGACY_EXECUTORS')
      await expect(page.locator('.toolbar .el-input', { has: page.getByPlaceholder('搜索名称 / 地址') })).toHaveCount(0)
      await expect(legacyRow(sshName)).toContainText('SSH')
      // "服务器"列显示关联的服务器（回归：NodeResponse 此前不含 server_id，恒显示"未关联"）
      await expect(legacyRow(sshName)).not.toContainText('未关联')
      await expect(legacyRow(dockerName)).toContainText('Docker')

      // 类型筛选：SSH / Docker / 旧 Agent / 全部
      const radios = page.locator('.legacy .el-radio-button')
      await radios.filter({ hasText: 'SSH' }).click()
      await expect(legacyRow(sshName)).toBeVisible()
      await expect(legacyRow(dockerName)).toHaveCount(0)
      await radios.filter({ hasText: 'Docker' }).click()
      await expect(legacyRow(dockerName)).toBeVisible()
      await expect(legacyRow(sshName)).toHaveCount(0)
      await radios.filter({ hasText: '旧 Agent' }).click()
      await expect(legacyRow(sshName)).toHaveCount(0)
      await expect(legacyRow(dockerName)).toHaveCount(0)
      await radios.filter({ hasText: '全部' }).click()
      await expect(legacyRow(sshName)).toBeVisible()
      await expect(legacyRow(dockerName)).toBeVisible()

      // 编辑（旧执行器关闭时仍允许编辑）：改名称、端口、SSH 用户
      await legacyRow(sshName).getByRole('button', { name: '编辑' }).click()
      const dlg = dialog(page, '编辑旧通道')
      await expect(formItem(dlg, '名称').locator('input')).toHaveValue(sshName)
      await formItem(dlg, '名称').locator('input').fill(`${sshName}-v2`)
      const port = formItem(dlg, '端口').locator('input')
      await port.fill('2202')
      await port.blur()
      await formItem(dlg, 'SSH 用户').locator('input').fill('e2e-ops')
      await dlg.getByRole('button', { name: '保存' }).click()
      await expectMessage(page, '已保存')
      await expect(dlg).toBeHidden()
      await expect(legacyRow(`${sshName}-v2`)).toBeVisible()
      await expect(legacyRow(sshName).filter({ hasNotText: '-v2' })).toHaveCount(0)
      const edited = (await api.get('/nodes')).find((n) => n.name === `${sshName}-v2`)
      // SSH 通道编辑端口时 ssh_port 一起更新，地址列显示新端口（回归：此前只改 port）
      expect(edited).toMatchObject({ connect_type: 'ssh', port: 2202, ssh_port: 2202, ssh_user: 'e2e-ops' })
      await expect(legacyRow(`${sshName}-v2`)).toContainText(':2202')

      // 删除（取消 → 仍在；确认 → 消失）
      await legacyRow(dockerName).getByRole('button', { name: '删除' }).click()
      await page.locator('.el-message-box:visible').getByRole('button', { name: '取消' }).click()
      await expect(legacyRow(dockerName)).toBeVisible()
      await legacyRow(dockerName).getByRole('button', { name: '删除' }).click()
      await confirmBox(page)
      await expectMessage(page, '已删除')
      await expect(legacyRow(dockerName)).toHaveCount(0)
      expect((await api.get('/nodes')).some((n) => n.name === dockerName)).toBe(false)

      // 切回服务器页签
      await page.locator('.el-tabs__item', { hasText: '服务器 (' }).click()
      await expect(keywordInput(page)).toBeVisible()
    } finally {
      for (const n of await api.get('/nodes').catch(() => [])) {
        if (n.server_id === server.id) await api.del(`/nodes/${n.id}`).catch(() => {})
      }
      await api.del(`/servers/${server.id}`).catch(() => {})
    }
  })

  test('详情：返回按钮回到列表；切换状态为停用（确认后状态标签为停用）', async ({ adminPage: page, api }) => {
    const server = await api.post('/servers', { name: uniqName('sdis'), host: '127.0.0.1' })
    try {
      await page.goto('/servers')
      await filterKeyword(page, server.name)
      await serverRow(page, server.name).getByRole('button', { name: '详情' }).click()
      await expect(page).toHaveURL(new RegExp(`/servers/${server.id}$`))
      await expect(page.locator('.page-title')).toHaveText(server.name)

      await page.getByRole('button', { name: '切换状态' }).click()
      await page.locator('.el-dropdown-menu__item:visible').filter({ hasText: '停用' }).click()
      const box = page.locator('.el-message-box:visible')
      await expect(box).toContainText('吊销 Agent 令牌')
      await box.getByRole('button', { name: '确定' }).click()
      await expectMessage(page, '已切换为 停用')
      await expect(headerTags(page).first()).toHaveText('停用')
      expect((await api.get(`/servers/${server.id}`)).admin_state).toBe('disabled')
      // 停用的服务器"停用"项不可再选
      await page.getByRole('button', { name: '切换状态' }).click()
      await expect(page.locator('.el-dropdown-menu__item:visible').filter({ hasText: '停用' })).toHaveClass(/is-disabled/)
      await page.keyboard.press('Escape')

      // 返回按钮：回到上一页（列表）
      await page.locator('.el-page-header__back').click()
      await expect(page).toHaveURL(/\/servers$/)
      await expect(keywordInput(page)).toBeVisible()
    } finally {
      await api.del(`/servers/${server.id}`).catch(() => {})
    }
  })

  test('状态与容量：单用户隔离的共享服务器提示必须指定团队 → 选择团队保存后提示消失', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('siso') })
    const server = await api.post('/servers', { name: uniqName('siso'), host: '127.0.0.1' })
    // Agent 上报的隔离方式（capabilities.isolation）：没有真实单用户 Agent，直接改库
    sqliteExec('update server set capabilities = ? where id = ?', [JSON.stringify({ isolation: 'single_user' }), server.id])
    try {
      await page.goto(`/servers/${server.id}`)
      const pageAlert = page.locator('.server-detail > .el-alert')
      await expect(pageAlert).toContainText('单用户隔离')
      await expect(pageAlert).toContainText('该服务器是全平台共享的')
      await expect(pageAlert).toHaveClass(/el-alert--error/)

      await page.getByRole('button', { name: '状态与容量' }).click()
      const dlg = dialog(page, '状态与容量')
      const teamItem = formItem(dlg, '团队')
      await expect(teamItem.locator('.el-alert')).toContainText('不能设为全平台共享')
      await pickOption(page, teamItem.locator('.el-select'), team.name)
      await expect(teamItem.locator('.el-alert')).toHaveCount(0)
      // 选"停用"时出现吊销令牌提示；改回"正常"后消失
      await dlg.locator('.el-radio-button', { hasText: '停用' }).click()
      await expect(dlg.locator('.el-alert', { hasText: '吊销 Agent 的节点令牌' })).toBeVisible()
      await dlg.locator('.el-radio-button', { hasText: '正常' }).click()
      await expect(dlg.locator('.el-alert', { hasText: '吊销 Agent 的节点令牌' })).toHaveCount(0)
      await dlg.getByRole('button', { name: '保存' }).click()
      await expect(dlg).toBeHidden()
      expect((await api.get(`/servers/${server.id}`)).team_id).toBe(team.id)
      // 归属团队后：页面提示变为警告级别（不再提示"全平台共享"）
      await expect(pageAlert).toHaveClass(/el-alert--warning/)
      await expect(pageAlert).not.toContainText('该服务器是全平台共享的')
      await expect(page.locator('.el-descriptions').filter({ hasText: '主机' }).first()).toContainText(team.name)

      // 后端同样拒绝把单用户隔离服务器改回全平台共享
      const res = await api.raw('PATCH', `/servers/${server.id}/admin`, { team_id: null })
      expect(res.status).toBe(400)
    } finally {
      await api.del(`/servers/${server.id}`).catch(() => {})
    }
  })

  test('Agent 面板：自定义控制面地址进入安装命令；一键安装带"停用旧 Agent"；复制命令 / 令牌到剪贴板', async ({ adminPage: page, api, context }) => {
    await context.grantPermissions(['clipboard-read', 'clipboard-write'])
    const server = await api.post('/servers', { name: uniqName('sagp'), host: '127.0.0.1' })
    // 一键安装需要管理通道：指向不监听的端口，作业会因连接失败结束（不影响断言请求参数）
    await api.put(`/servers/${server.id}/access`, { port: 1, user: 'e2e', auth_type: 'password', secret: 'x-e2e' })
    const readClipboard = () => page.evaluate(() => navigator.clipboard.readText())
    try {
      await page.goto(`/servers/${server.id}`)
      const panel = page.locator('.el-card').filter({ hasText: 'agent_id' })
      const urlInput = panel.getByPlaceholder('控制面地址（Agent 连接用）')
      // 默认是当前页面的地址
      await expect(urlInput).toHaveValue(new URL(page.url()).origin)
      const customUrl = 'http://cp-e2e.example.invalid:8080'
      await urlInput.fill(customUrl)

      // 生成一行安装命令：命令里是自定义的控制面地址；复制到剪贴板
      await panel.getByRole('button', { name: '生成一行安装命令' }).click()
      const cmdBox = panel.locator('.secret-box').filter({ hasText: '安装命令' })
      const cmd = await cmdBox.locator('textarea').inputValue()
      expect(cmd).toContain(customUrl)
      await cmdBox.getByRole('button', { name: '复制' }).click()
      await expectMessage(page, '已复制')
      expect(await readClipboard()).toBe(cmd)

      // 仅生成注册令牌：复制
      await panel.getByRole('button', { name: '仅生成注册令牌' }).click()
      const tokBox = panel.locator('.secret-box').filter({ hasText: '注册令牌' })
      const tok = await tokBox.locator('input').inputValue()
      expect(tok.length).toBeGreaterThan(10)
      await tokBox.getByRole('button', { name: '复制' }).click()
      await expect.poll(readClipboard).toBe(tok)

      // 勾选"停用旧 Agent"后一键安装：请求带 server_url 与 stop_legacy
      await panel.locator('.el-checkbox', { hasText: '停用旧 Agent' }).click()
      const reqPromise = page.waitForRequest((r) => r.url().includes(`/servers/${server.id}/agent/install`) && r.method() === 'POST')
      await panel.getByRole('button', { name: '一键安装' }).click()
      const req = await reqPromise
      expect(req.postDataJSON()).toMatchObject({ server_url: customUrl, stop_legacy: true })
      await expectMessage(page, '安装作业 #')
      const jobs = api.items(await api.get(`/servers/${server.id}/jobs`))
      expect(jobs.length).toBeGreaterThanOrEqual(1)
      expect(JSON.stringify(jobs[0])).not.toContain('x-e2e')
    } finally {
      await api.del(`/servers/${server.id}/access`).catch(() => {})
      await api.del(`/servers/${server.id}`).catch(() => {})
    }
  })
})
