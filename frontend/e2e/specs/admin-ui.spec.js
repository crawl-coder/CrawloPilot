// 管理类页面（界面补充）：告警规则按团队筛选 / 表单内启用开关 / "暂不可用"标签；团队资源概览卡片跳转、团队密钥编辑与启用、
// 团队 Git 凭据编辑（改为 SSH）与停用启用；全部 API Token / 登录日志 / 升级待办的刷新；
// 个人中心管理员 Git 凭据管理卡（平台 / 团队作用域新建、编辑、停用启用、删除）；API Token 明文复制（剪贴板授权）
import { expect, expectMessage, uniqName, dialog, formItem, confirmBox, tableRow, Api, loginWithToken, poll } from '../fixtures/index.js'
import { test, uniqIdent, sqliteExec, pickOption } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'

/** 团队页：在左侧列表选中团队 */
async function selectTeam(page, name) {
  await page.locator('.el-col').first().locator('.el-table__body tr').filter({ hasText: name }).first().click()
  await expect(page.locator('.team-name')).toHaveText(name)
}
const pane = (page) => page.locator('.el-tab-pane:visible')
const card = (page, title) => page.locator('.profile-card').filter({ has: page.locator('h3', { hasText: title }) })
const rulesRow = (page, name) => page.locator('.el-table__body-wrapper .el-table__body tr').filter({ hasText: name })

test.describe('管理类页面（界面补充）', () => {
  test('告警规则：按团队筛选；新建时关闭"启用"开关；不可用类型的旧规则显示"暂不可用"', async ({ adminPage: page, api }) => {
    const teamA = await api.post('/teams', { name: uniqName('arta') })
    const teamB = await api.post('/teams', { name: uniqName('artb') })
    const base = uniqName('artr')
    const ruleA = await api.post('/alerts/rules', { name: `${base}-a`, rule_type: 'run_failed', team_id: teamA.id, scope_type: 'team', enabled: false })
    const ruleB = await api.post('/alerts/rules', { name: `${base}-b`, rule_type: 'run_failed', team_id: teamB.id, scope_type: 'team', enabled: false })
    // "暂不可用"：dead_letter / runtime_alert 后端拒绝新建，只能是升级前已存在的规则——先建 run_failed 再改库模拟
    const ruleU = await api.post('/alerts/rules', { name: `${base}-u`, rule_type: 'run_failed', team_id: teamA.id, scope_type: 'team', enabled: false })
    sqliteExec("update alert_rule set rule_type = 'dead_letter' where id = ?", [ruleU.id])
    const ids = [ruleA.id, ruleB.id, ruleU.id]
    try {
      await page.goto('/alerts/rules')
      await expect(rulesRow(page, `${base}-a`)).toBeVisible()
      await expect(rulesRow(page, `${base}-b`)).toBeVisible()

      // 1. 新建规则：所属团队 A，关闭表单内"启用"开关
      await page.getByRole('button', { name: '新建规则' }).click()
      const dlg = dialog(page, '新建规则')
      await formItem(dlg, '规则名称').locator('input').fill(`${base}-c`)
      await pickOption(page, formItem(dlg, '所属团队').locator('.el-select'), teamA.name)
      // 新建时不提供不可用的规则类型
      await formItem(dlg, '规则类型').locator('.el-select').click()
      await expect(page.locator('.el-select-dropdown__item:visible').filter({ hasText: '死信（分布式）' })).toHaveCount(0)
      await page.keyboard.press('Escape')
      const enabledSwitch = formItem(dlg, '启用').locator('.el-switch')
      await expect(enabledSwitch).toHaveClass(/is-checked/)
      await enabledSwitch.click()
      await expect(enabledSwitch).not.toHaveClass(/is-checked/)
      await dlg.getByRole('button', { name: '创建' }).click()
      await expectMessage(page, '规则已创建')
      const ruleC = await poll(async () => api.items(await api.get('/alerts/rules?limit=500')).find((r) => r.name === `${base}-c`), { what: '规则 C' })
      ids.push(ruleC.id)
      expect(ruleC).toMatchObject({ enabled: false, team_id: teamA.id, scope_type: 'team' })
      await expect(rulesRow(page, `${base}-c`).locator('.el-switch')).not.toHaveClass(/is-checked/)

      // 2. 按团队筛选：A → a、c、u；不含 b；清空 → b 回来
      await pickOption(page, page.locator('.filters .el-select').first(), teamA.name)
      await expect(rulesRow(page, `${base}-a`)).toBeVisible()
      await expect(rulesRow(page, `${base}-c`)).toBeVisible()
      await expect(rulesRow(page, `${base}-b`)).toHaveCount(0)
      await expect(page.locator('.el-table__body-wrapper .el-table__body tr')).toHaveCount(3)
      await pickOption(page, page.locator('.filters .el-select').first(), teamB.name)
      await expect(rulesRow(page, `${base}-b`)).toBeVisible()
      await expect(page.locator('.el-table__body-wrapper .el-table__body tr')).toHaveCount(1)
      await page.locator('.filters .el-select').first().hover()
      await page.locator('.filters .el-select').first().locator('.el-select__clear').click()
      await expect(rulesRow(page, `${base}-a`)).toBeVisible()
      await expect(rulesRow(page, `${base}-b`)).toBeVisible()

      // 3. "暂不可用"标签 + 悬停原因
      const uRow = rulesRow(page, `${base}-u`)
      await expect(uRow).toContainText('死信（分布式）')
      const tag = uRow.locator('.el-tag', { hasText: '暂不可用' })
      await expect(tag).toBeVisible()
      await tag.hover()
      await expect(page.locator('.el-popper:visible').filter({ hasText: 'Redis Stream' })).toBeVisible()
      await expect(rulesRow(page, `${base}-a`).locator('.el-tag', { hasText: '暂不可用' })).toHaveCount(0)
      // 编辑已有的不可用规则：类型下拉禁用并显示其名称
      await uRow.getByRole('button', { name: '编辑' }).click()
      const edit = dialog(page, '编辑规则')
      await expect(formItem(edit, '规则类型').locator('.el-select')).toContainText('死信（分布式）')
      await edit.getByRole('button', { name: '取消' }).click()
    } finally {
      for (const id of ids) await api.del(`/alerts/rules/${id}`).catch(() => {})
    }
  })

  test('团队：资源概览爬虫 / 调度卡跳转；密钥页签编辑（改值、描述）→ 停用 → 启用', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('tres') })
    const secretName = `E2E_${uniqIdent('ts').toUpperCase()}`
    const secret = await api.post('/secrets', { name: secretName, value: 'old-team-value', team_id: team.id })
    try {
      await page.goto('/teams')
      await selectTeam(page, team.name)
      await page.locator('.el-tabs__item', { hasText: '资源概览' }).click()
      await pane(page).locator('.res-item', { hasText: '爬虫' }).click()
      await expect(page).toHaveURL(/\/spiders$/)
      await page.goBack()
      await selectTeam(page, team.name)
      await page.locator('.el-tabs__item', { hasText: '资源概览' }).click()
      await pane(page).locator('.res-item', { hasText: '调度（启用 / 全部）' }).click()
      await expect(page).toHaveURL(/\/schedules$/)
      await expect(page.getByRole('button', { name: '新建定时任务' })).toBeVisible()

      // 密钥：编辑（新值 + 描述）
      await page.goto('/teams')
      await selectTeam(page, team.name)
      await page.locator('.el-tabs__item').filter({ hasText: '密钥' }).click()
      const row = () => tableRow(pane(page), secretName)
      await row().getByRole('button', { name: '编辑/改值' }).click()
      const dlg = dialog(page, '编辑密钥')
      await expect(formItem(dlg, '新值').locator('input')).toHaveValue('')
      await expect(formItem(dlg, '新值').locator('input')).toHaveAttribute('placeholder', /留空保持原值/)
      await formItem(dlg, '新值').locator('input').fill('new-team-value')
      await formItem(dlg, '描述').locator('textarea').fill('e2e 团队密钥（已轮换）')
      await dlg.getByRole('button', { name: '保存' }).click()
      await expectMessage(page, '密钥已更新')
      await expect(row()).toContainText('e2e 团队密钥（已轮换）')
      await expect(pane(page)).not.toContainText('new-team-value')
      const after = api.items(await api.get(`/secrets?team_id=${team.id}`)).find((s) => s.id === secret.id)
      expect(after.description).toBe('e2e 团队密钥（已轮换）')
      expect(JSON.stringify(after)).not.toContain('new-team-value')

      // 停用 → 启用
      await row().getByRole('button', { name: '停用' }).click()
      await confirmBox(page)
      await expectMessage(page, '已停用')
      await expect(row().getByRole('button', { name: '启用' })).toBeVisible()
      await row().getByRole('button', { name: '启用' }).click()
      await confirmBox(page)
      await expectMessage(page, '已启用')
      await expect(row().getByRole('button', { name: '停用' })).toBeVisible()
      expect(api.items(await api.get(`/secrets?team_id=${team.id}`)).find((s) => s.id === secret.id).is_active).toBe(true)
    } finally {
      await api.del(`/secrets/${secret.id}`).catch(() => {})
    }
  })

  test('团队 Git 凭据页签：编辑（改为 SSH 密钥 + 口令 + 默认分支）→ 停用 → 启用', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('tgc') })
    const credName = uniqName('tgcred')
    const cred = await api.post('/git-credentials', {
      name: credName, scope: 'team', team_id: team.id, auth_type: 'password', username: 'bot', password: 'x-token', host: 'git.e2e.example'
    })
    const fakeKey = '-----BEGIN OPENSSH PRIVATE KEY-----\ne2e-team-key-material\n-----END OPENSSH PRIVATE KEY-----'
    try {
      await page.goto('/teams')
      await selectTeam(page, team.name)
      await page.locator('.el-tabs__item').filter({ hasText: 'Git 凭据' }).click()
      const row = () => tableRow(pane(page), credName)
      await expect(row()).toContainText('密码/Token')
      await row().getByRole('button', { name: '编辑' }).click()
      const dlg = dialog(page, '编辑 Git 凭据')
      await expect(formItem(dlg, '名称').locator('input')).toHaveValue(credName)
      await expect(formItem(dlg, '密码/Token').locator('input')).toHaveAttribute('placeholder', '已配置，留空保持不变')
      await dlg.locator('.el-radio', { hasText: 'SSH密钥' }).click()
      await expect(formItem(dlg, '密码/Token')).toHaveCount(0)
      const keyItem = formItem(dlg, 'SSH私钥')
      await keyItem.getByRole('button', { name: '显示' }).click()
      await keyItem.locator('textarea').fill(fakeKey)
      await formItem(dlg, '私钥口令').locator('input').fill('e2e-team-pass')
      await formItem(dlg, '默认分支').locator('input').fill('release')
      await dlg.getByRole('button', { name: '保存' }).click()
      await expectMessage(page, '凭据已更新')
      await expect(row()).toContainText('SSH密钥')
      await expect(row()).toContainText('release')
      await expect(pane(page)).not.toContainText('e2e-team-key-material')
      const info = api.items(await api.get(`/git-credentials?scope=team&team_id=${team.id}`)).find((c) => c.id === cred.id)
      expect(info).toMatchObject({ auth_type: 'ssh', default_branch: 'release', has_ssh_key: true, has_passphrase: true })
      expect(JSON.stringify(info)).not.toContain('e2e-team-key-material')
      expect(JSON.stringify(info)).not.toContain('e2e-team-pass')

      await row().getByRole('button', { name: '停用' }).click()
      await confirmBox(page)
      await expectMessage(page, '已停用')
      await expect(row().locator('.el-tag', { hasText: '停用' })).toBeVisible()
      await row().getByRole('button', { name: '启用' }).click()
      await confirmBox(page)
      await expectMessage(page, '已启用')
      await expect(row().locator('.el-tag', { hasText: '启用' })).toBeVisible()
    } finally {
      await api.del(`/git-credentials/${cred.id}`).catch(() => {})
    }
  })

  test('刷新：全部 API Token、登录日志、升级待办显示接口新产生的数据', async ({ adminPage: page, api }) => {
    const username = uniqIdent('rfs')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId() })

    // 1. 登录日志：该用户还没有登录记录 → 接口登录一次 → 刷新后出现
    await page.goto('/audit?tab=login')
    await page.getByPlaceholder('按用户名搜索').fill(username)
    await page.locator('.login-logs .toolbar').getByRole('button', { name: '查询' }).click()
    const logRows = page.locator('.login-logs .el-table__body > tbody > tr.el-table__row')
    await expect(page.locator('.login-logs .el-table__empty-text')).toBeVisible()
    const userApi = await Api.login(username, PASSWORD)
    await page.locator('.login-logs .header-actions').getByRole('button', { name: '刷新' }).click()
    await expect(logRows).toHaveCount(1)
    await expect(logRows.first()).toContainText(username)

    // 2. 全部 API Token：对话框打开后接口新建 Token → 刷新后出现
    await page.goto('/users')
    await page.getByRole('button', { name: '全部 API Token' }).click()
    const dlg = dialog(page, '全部 API Token')
    await dlg.getByPlaceholder('按用户名 / Token 名称 / 前缀筛选').fill(username)
    await expect(dlg.getByText('没有 API Token')).toBeVisible()
    const created = await userApi.post('/auth/me/tokens', { name: 'e2e-refresh', expires_in_days: 7 })
    await dlg.getByRole('button', { name: '刷新' }).click()
    await expect(tableRow(dlg, 'e2e-refresh')).toContainText(username)
    await expect(tableRow(dlg, 'e2e-refresh')).toContainText(`cpt_${created.prefix}_`)
    await userApi.del(`/auth/me/tokens/${created.id}`).catch(() => {})
    await page.keyboard.press('Escape')

    // 3. 升级待办：筛到新团队（无项目）→ 接口建一个没有版本的项目 → 刷新后计数 +1 且列出该项目
    const team = await api.post('/teams', { name: uniqName('rfg') })
    await page.goto('/governance/todos')
    await pickOption(page, page.locator('.filters .el-select'), team.name)
    const projCard = page.locator('.todo-card').filter({ has: page.locator('.title', { hasText: '没有当前版本的项目' }) })
    await expect(projCard.locator('.card-header .el-tag')).toHaveText('0')
    const project = await api.createProject({ name: uniqName('rfgp'), teamId: team.id })
    await page.locator('.filters').getByRole('button', { name: '刷新' }).click()
    await expect(projCard.locator('.card-header .el-tag')).toHaveText('1')
    await expect(projCard).toContainText(project.name)
  })

  test('个人中心 · Git 凭据管理卡（管理员）：新建平台 / 团队作用域 → 编辑 → 停用 / 启用 → 删除', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('pgc') })
    const platName = uniqName('pgplat')
    const teamName = uniqName('pgteam')
    try {
      await page.goto('/profile')
      const mgr = card(page, 'Git 凭据管理')
      await expect(mgr).toBeVisible()

      // 1. 平台作用域（默认）
      await mgr.getByRole('button', { name: '新建凭据' }).click()
      let dlg = dialog(page, '新建 Git 凭据')
      await expect(dlg.locator('.el-radio.is-checked')).toContainText(['平台（仅管理员可用）', '密码/Token'])
      await expect(formItem(dlg, '所属团队')).toHaveCount(0)
      await formItem(dlg, '名称').locator('input').fill(platName)
      await formItem(dlg, 'Host').locator('input').fill('git.plat.e2e.example')
      await formItem(dlg, '用户名').locator('input').fill('plat-bot')
      await formItem(dlg, '密码/Token').locator('input').fill('plat-secret-token')
      await dlg.getByRole('button', { name: '保存' }).click()
      await expectMessage(page, '凭据已创建')
      await expect(tableRow(mgr, platName)).toContainText('平台')
      await expect(tableRow(mgr, platName)).toContainText('git.plat.e2e.example')

      // 2. 团队作用域：选择团队
      await mgr.getByRole('button', { name: '新建凭据' }).click()
      dlg = dialog(page, '新建 Git 凭据')
      await dlg.locator('.el-radio', { hasText: '团队' }).click()
      await pickOption(page, formItem(dlg, '所属团队').locator('.el-select'), team.name, team.name)
      await formItem(dlg, '名称').locator('input').fill(teamName)
      await formItem(dlg, 'Host').locator('input').fill('git.team.e2e.example')
      await formItem(dlg, '密码/Token').locator('input').fill('team-secret-token')
      await dlg.getByRole('button', { name: '保存' }).click()
      await expectMessage(page, '凭据已创建')
      await expect(tableRow(mgr, teamName)).toContainText('团队')
      await expect(tableRow(mgr, teamName)).toContainText(team.name)
      const teamCreds = api.items(await api.get(`/git-credentials?scope=team&team_id=${team.id}`))
      expect(teamCreds.find((c) => c.name === teamName)).toMatchObject({ scope: 'team', team_id: team.id, host: 'git.team.e2e.example' })
      const plat = api.items(await api.get('/git-credentials?scope=platform')).find((c) => c.name === platName)
      expect(plat).toMatchObject({ scope: 'platform', username: 'plat-bot' })
      expect(JSON.stringify(plat)).not.toContain('plat-secret-token')

      // 3. 编辑平台凭据：改用户名与描述，口令留空保持不变
      await tableRow(mgr, platName).getByRole('button', { name: '编辑' }).click()
      dlg = dialog(page, '编辑 Git 凭据')
      await expect(formItem(dlg, '密码/Token').locator('input')).toHaveAttribute('placeholder', '已配置，留空保持不变')
      await formItem(dlg, '用户名').locator('input').fill('plat-bot-2')
      await formItem(dlg, '描述').locator('input').fill('e2e 平台凭据')
      await dlg.getByRole('button', { name: '保存' }).click()
      await expectMessage(page, '凭据已更新')
      await expect(tableRow(mgr, platName)).toContainText('plat-bot-2')
      const plat2 = api.items(await api.get('/git-credentials?scope=platform')).find((c) => c.name === platName)
      expect(plat2).toMatchObject({ username: 'plat-bot-2', description: 'e2e 平台凭据', has_password: true })

      // 4. 停用 → 启用
      await tableRow(mgr, platName).getByRole('button', { name: '停用' }).click()
      await confirmBox(page)
      await expectMessage(page, '已停用')
      await expect(tableRow(mgr, platName).locator('.el-tag', { hasText: '停用' })).toBeVisible()
      await tableRow(mgr, platName).getByRole('button', { name: '启用' }).click()
      await confirmBox(page)
      await expectMessage(page, '已启用')
      await expect(tableRow(mgr, platName).locator('.el-tag', { hasText: '启用' })).toBeVisible()

      // 5. 删除两条
      for (const n of [platName, teamName]) {
        await tableRow(mgr, n).getByRole('button', { name: '删除' }).click()
        await confirmBox(page)
        await expectMessage(page, '删除成功')
        await expect(mgr.locator('.el-table__body tr').filter({ hasText: n })).toHaveCount(0)
      }
    } finally {
      for (const c of api.items(await api.get('/git-credentials').catch(() => []))) {
        if ([platName, teamName].includes(c.name)) await api.del(`/git-credentials/${c.id}`).catch(() => {})
      }
    }
  })

  test('API Token：新建后"复制"按钮把明文写入剪贴板', async ({ page, api, context }) => {
    await context.grantPermissions(['clipboard-read', 'clipboard-write'])
    const username = uniqIdent('cp')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId() })
    const userApi = await Api.login(username, PASSWORD)
    await loginWithToken(page, userApi.token, '/profile')
    const tokens = card(page, 'API Token')
    await tokens.getByRole('button', { name: '新建 Token' }).click()
    const dlg = dialog(page, '新建 API Token')
    await formItem(dlg, '名称').locator('input').fill('e2e-copy')
    await dlg.getByRole('button', { name: '创建' }).click()
    const plain = await dlg.locator('.token-plain input').inputValue()
    expect(plain).toMatch(/^cpt_/)
    await dlg.locator('.token-plain').getByRole('button', { name: '复制' }).click()
    await expectMessage(page, '已复制')
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(plain)
    // 剪贴板里的就是可用的 Token
    expect((await new Api(api.backendUrl, plain).me()).username).toBe(username)
  })
})
