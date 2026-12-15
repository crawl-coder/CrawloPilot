// 团队：新建团队、成员增删改角色、资源概览、密钥、Git 凭据、告警渠道页签
import { expect, expectMessage, uniqName, dialog, formItem, confirmBox, tableRow, Api, loginWithToken } from '../fixtures/index.js'
import { test, uniqIdent, uniqWebhook, pickOption as chooseOption } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'

/** 在左侧团队列表中选中团队，等待右侧详情显示 */
async function selectTeam(page, name) {
  await page.locator('.el-col').first().locator('.el-table__body tr').filter({ hasText: name }).first().click()
  await expect(page.locator('.team-name')).toHaveText(name)
}

/** 详情区当前页签内容 */
const pane = (page) => page.locator('.el-tab-pane:visible')

test.describe('团队', () => {
  test('新建团队 → 添加成员（viewer）→ 改为 developer → 移出', async ({ adminPage: page, api }) => {
    const teamName = uniqName('team')
    const username = uniqIdent('mem')
    const user = await api.createUser({ username, password: PASSWORD })

    await page.goto('/teams')
    await page.getByRole('button', { name: '新建团队' }).click()
    const dlg = dialog(page, '新建团队')
    await formItem(dlg, '名称').locator('input').fill(teamName)
    await formItem(dlg, '描述').locator('textarea').fill('E2E 团队描述')
    await dlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '团队已创建')

    // 回归：新建后自动选中新团队（修复前停留在原来选中的团队）
    await expect(page.locator('.team-name')).toHaveText(teamName)
    await expect(page.locator('.team-desc')).toHaveText('E2E 团队描述')
    // 创建者是 owner
    await expect(tableRow(pane(page), 'admin')).toBeVisible()

    // 添加成员：远程搜索用户名
    const userSelect = pane(page).locator('.members-toolbar .el-select').first()
    await userSelect.click()
    await userSelect.locator('input').fill(username)
    await page.locator('.el-select-dropdown__item:visible').filter({ hasText: `${username}（#${user.id}）` }).first().click()
    await chooseOption(page, pane(page).locator('.members-toolbar .el-select').nth(1), '只读（viewer）')
    await pane(page).getByRole('button', { name: '添加成员' }).click()
    await expectMessage(page, '已添加')
    const row = tableRow(pane(page), username)
    await expect(row.locator('.el-select')).toContainText('只读（viewer）')
    await expect(page.locator('.el-tabs__item').filter({ hasText: '成员 (2)' })).toBeVisible()

    const teams = await api.get('/teams')
    const team = teams.find((t) => t.name === teamName)
    let members = await api.get(`/teams/${team.id}/members`)
    expect(members.find((m) => m.username === username).role).toBe('viewer')

    // 改角色
    await chooseOption(page, row.locator('.el-select'), '开发（developer）')
    await expectMessage(page, '角色已更新')
    await expect(tableRow(pane(page), username).locator('.el-select')).toContainText('开发（developer）')
    members = await api.get(`/teams/${team.id}/members`)
    expect(members.find((m) => m.username === username).role).toBe('developer')

    // 移出
    await tableRow(pane(page), username).getByRole('button', { name: '移出' }).click()
    await confirmBox(page)
    await expectMessage(page, '已移出')
    await expect(tableRow(pane(page), username)).toHaveCount(0)
    members = await api.get(`/teams/${team.id}/members`)
    expect(members.some((m) => m.username === username)).toBe(false)
  })

  test('编辑团队描述 → 归档空团队', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('tarc') })
    await page.goto('/teams')
    await selectTeam(page, team.name)
    await page.locator('.detail-actions').getByRole('button', { name: '编辑' }).click()
    const dlg = dialog(page, '编辑团队')
    await formItem(dlg, '描述').locator('textarea').fill('改过的描述')
    await dlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '已保存')
    await expect(page.locator('.team-desc')).toHaveText('改过的描述')

    await page.locator('.detail-actions').getByRole('button', { name: '归档' }).click()
    await confirmBox(page)
    await expectMessage(page, '团队已归档')
    await expect(page.locator('.el-col').first().locator('.el-table__body tr').filter({ hasText: team.name })).toHaveCount(0)
  })

  test('团队 maintainer：按用户 ID 添加成员，不能任免 owner', async ({ page, api }) => {
    const team = await api.post('/teams', { name: uniqName('tmt') })
    const mName = uniqIdent('mt')
    await api.createUser({ username: mName, password: PASSWORD, teamId: team.id, role: 'maintainer' })
    const target = await api.createUser({ username: uniqIdent('tg'), password: PASSWORD })
    const m = await Api.login(mName, PASSWORD)

    await loginWithToken(page, m.token, '/teams')
    await expect(page.locator('.team-name')).toHaveText(team.name)
    // 新建团队需要平台权限
    await expect(page.getByRole('button', { name: '新建团队' })).toHaveCount(0)
    // 角色下拉没有 owner
    await pane(page).locator('.members-toolbar .el-select').nth(1).click()
    await expect(page.locator('.el-select-dropdown__item:visible').filter({ hasText: '只读（viewer）' })).toBeVisible()
    await expect(page.locator('.el-select-dropdown__item:visible').filter({ hasText: '所有者（owner）' })).toHaveCount(0)
    await page.keyboard.press('Escape')

    // 非管理员不能搜索用户：直接填写用户 ID（allow-create）
    const userSelect = pane(page).locator('.members-toolbar .el-select').first()
    await userSelect.click()
    await userSelect.locator('input').fill(String(target.id))
    await userSelect.locator('input').press('Enter')
    await pane(page).getByRole('button', { name: '添加成员' }).click()
    await expectMessage(page, '已添加')
    await expect(tableRow(pane(page), target.username)).toBeVisible()
    // owner（admin）的行不可编辑
    await expect(tableRow(pane(page), 'admin').getByRole('button', { name: '移出' })).toHaveCount(0)
  })

  test('资源概览：项目 / 爬虫计数并可跳转', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('tres') })
    await api.seedProject({ name: uniqName('tresp'), teamId: team.id, spiders: [{ name: uniqIdent('ts'), kind: 'ok' }] })

    await page.goto('/teams')
    await selectTeam(page, team.name)
    await page.locator('.el-tabs__item').filter({ hasText: '资源概览' }).click()
    const projItem = pane(page).locator('.res-item').filter({ hasText: '项目' }).first()
    await expect(projItem.locator('b')).toHaveText('1')
    await expect(pane(page).locator('.res-item').filter({ hasText: '爬虫' }).first().locator('b')).toHaveText('1')
    await expect(pane(page).locator('.res-item').filter({ hasText: '调度（启用 / 全部）' }).locator('b')).toHaveText('0 / 0')
    await expect(pane(page).getByText('没有归属本团队的服务器')).toBeVisible()
    await projItem.click()
    await expect(page).toHaveURL(/\/projects$/)
  })

  test('密钥页签：新建 → 停用 → 删除（值不回显）', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('tsec') })
    const secretName = `E2E_${uniqIdent('s').toUpperCase()}`

    await page.goto('/teams')
    await selectTeam(page, team.name)
    await page.locator('.el-tabs__item').filter({ hasText: '密钥' }).click()
    await expect(pane(page).getByText('暂无团队级密钥')).toBeVisible()
    await pane(page).getByRole('button', { name: '新建密钥' }).click()
    const dlg = dialog(page, '新建密钥')
    await formItem(dlg, '名称').locator('input').fill(secretName)
    await formItem(dlg, '值').locator('input').fill('e2e-team-secret-value')
    await dlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '密钥已创建')
    const row = tableRow(pane(page), secretName)
    await expect(row).toContainText('团队级')
    await expect(row).toContainText('已设置')
    await expect(row).toContainText('启用')
    await expect(pane(page)).not.toContainText('e2e-team-secret-value')

    const secrets = await api.get(`/secrets?team_id=${team.id}`)
    const s = api.items(secrets).find((x) => x.name === secretName)
    expect(s.team_id).toBe(team.id)
    expect(JSON.stringify(s)).not.toContain('e2e-team-secret-value')

    await row.getByRole('button', { name: '停用' }).click()
    await confirmBox(page)
    await expectMessage(page, '已停用')
    await expect(tableRow(pane(page), secretName)).toContainText('停用')

    await tableRow(pane(page), secretName).getByRole('button', { name: '删除' }).click()
    await confirmBox(page)
    await expectMessage(page, '删除成功')
    await expect(tableRow(pane(page), secretName)).toHaveCount(0)
  })

  test('Git 凭据页签：新建团队凭据（必填校验）→ 删除', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('tgit') })
    const credName = uniqName('cred')

    await page.goto('/teams')
    await selectTeam(page, team.name)
    await page.locator('.el-tabs__item').filter({ hasText: 'Git 凭据' }).click()
    await expect(pane(page).getByText('团队 Git 凭据')).toBeVisible()
    await pane(page).getByRole('button', { name: '新建凭据' }).click()
    const dlg = dialog(page, '新建 Git 凭据')
    // 作用域固定为团队且不可改
    await expect(formItem(dlg, '所属团队').locator('.el-select')).toContainText(team.name)
    await dlg.getByRole('button', { name: '保存' }).click()
    await expect(dlg.getByText('请输入凭据名称')).toBeVisible()
    await expect(dlg.getByText('请输入密码或访问令牌')).toBeVisible()
    await formItem(dlg, '名称').locator('input').fill(credName)
    await formItem(dlg, 'Host').locator('input').fill('git.e2e.example')
    await formItem(dlg, '用户名').locator('input').fill('bot')
    await formItem(dlg, '密码/Token').locator('input').fill('e2e-git-token')
    await dlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '凭据已创建')
    const row = tableRow(pane(page), credName)
    await expect(row).toContainText('团队')
    await expect(row).toContainText('git.e2e.example')
    await expect(row).toContainText('密码/Token')

    const creds = api.items(await api.get(`/git-credentials?scope=team&team_id=${team.id}`))
    expect(creds.find((c) => c.name === credName)?.team_id).toBe(team.id)

    await row.getByRole('button', { name: '删除' }).click()
    await confirmBox(page)
    await expectMessage(page, '删除成功')
    await expect(tableRow(pane(page), credName)).toHaveCount(0)
  })

  test('告警渠道页签：列出团队级渠道并可前往通知渠道', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('tch') })
    const chName = uniqName('tchan')
    await api.post('/alerts/channels', {
      name: chName, channel_type: 'webhook', team_id: team.id, config: { url: uniqWebhook('tch').url }, enabled: false
    })

    await page.goto('/teams')
    await selectTeam(page, team.name)
    await page.locator('.el-tabs__item').filter({ hasText: '告警渠道' }).click()
    const row = tableRow(pane(page), chName)
    await expect(row).toContainText('webhook')
    await expect(row).toContainText('停用')
    await pane(page).getByRole('button', { name: '前往通知渠道' }).click()
    await expect(page).toHaveURL(/\/alerts\/channels/)
    await expect(tableRow(page, chName)).toBeVisible()
  })
})
