// 个人中心（补充）：API Token 限定团队 + 权限范围 + 有效期（越权 403、其他团队不可见）；
// 我的 Git 凭据 SSH 方式（私钥默认遮罩、可显示，口令只写不读）
import { expect, expectMessage, dialog, formItem, tableRow, Api, loginWithToken, uniqName } from '../fixtures/index.js'
import { test, uniqIdent, pickOption } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'
const card = (page, title) => page.locator('.profile-card').filter({ has: page.locator('h3', { hasText: title }) })

test.describe('个人中心（补充）', () => {
  test('API Token：限定团队 + 只读权限范围 + 30 天有效期 → 只能读本团队，写操作 403', async ({ page, api }) => {
    const teamA = await api.post('/teams', { name: uniqName('tokA') })
    const username = uniqIdent('tok')
    const u = await api.createUser({ username, password: PASSWORD, teamId: teamA.id, role: 'developer' })
    await api.post(`/teams/${await api.defaultTeamId()}/members`, { user_id: u.id, role: 'developer' }).catch(() => {})
    const projA = await api.createProject({ name: uniqName('tokpa'), teamId: teamA.id })
    const projD = await api.createProject({ name: uniqName('tokpd') })
    const userApi = await Api.login(username, PASSWORD)
    await loginWithToken(page, userApi.token, '/profile')

    const tokens = card(page, 'API Token')
    await tokens.getByRole('button', { name: '新建 Token' }).click()
    const dlg = dialog(page, '新建 API Token')
    await formItem(dlg, '名称').locator('input').fill('e2e-scoped')
    await pickOption(page, formItem(dlg, '限定团队').locator('.el-select'), teamA.name)
    await pickOption(page, formItem(dlg, '权限范围').locator('.el-select'), 'project:read（', 'project:read')
    await formItem(dlg, '名称').locator('input').click() // 收起多选下拉
    await pickOption(page, formItem(dlg, '有效期').locator('.el-select'), '30 天')
    await dlg.getByRole('button', { name: '创建' }).click()
    const plain = await dlg.locator('.token-plain input').inputValue()
    await dlg.getByRole('button', { name: '完成' }).click()

    const row = tableRow(tokens, 'e2e-scoped')
    await expect(row).toContainText(teamA.name)
    await expect(row).toContainText('project:read')
    await expect(row).not.toContainText('永不')
    const info = (await userApi.get('/auth/me/tokens')).find((t) => t.name === 'e2e-scoped')
    const days = (new Date(info.expires_at) - Date.now()) / 86400_000
    expect(days).toBeGreaterThan(29)
    expect(days).toBeLessThan(31)

    const tokenApi = new Api(api.backendUrl, plain)
    // 能读本团队项目
    expect((await tokenApi.raw('GET', `/projects/${projA.id}`)).status).toBe(200)
    // 限定团队：另一个团队（本人是成员）的项目不可见
    expect([403, 404]).toContain((await tokenApi.raw('GET', `/projects/${projD.id}`)).status)
    // 权限范围只读：创建项目被拒绝
    const created = await tokenApi.raw('POST', '/projects', { name: uniqName('tokx'), team_id: teamA.id, source_type: 'upload' })
    expect(created.status).toBe(403)
  })

  test('我的 Git 凭据：SSH 方式（私钥遮罩显示、口令只写）→ 保存 → 摘要显示 SSH → 清除', async ({ page, api }) => {
    const username = uniqIdent('ssh')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId() })
    const userApi = await Api.login(username, PASSWORD)
    await loginWithToken(page, userApi.token, '/profile')
    const cred = card(page, '我的 Git 凭据')
    await cred.locator('.el-radio', { hasText: 'SSH密钥' }).click()
    await expect(formItem(cred, '密码/Token')).toHaveCount(0)
    // 未填私钥时校验
    await cred.getByRole('button', { name: '保存' }).click()
    await expect(cred.locator('.el-form-item__error').first()).toBeVisible()

    const fakeKey = '-----BEGIN OPENSSH PRIVATE KEY-----\ne2e-fake-key-material\n-----END OPENSSH PRIVATE KEY-----'
    const keyItem = formItem(cred, 'SSH私钥')
    await keyItem.getByRole('button', { name: '显示' }).click()
    await keyItem.locator('textarea').fill(fakeKey)
    await formItem(cred, '私钥口令').locator('input').fill('e2e-passphrase')
    await formItem(cred, 'Host').locator('input').fill('git.e2e.example')
    await cred.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '个人 Git 凭据已保存')
    await expect(cred.locator('.cred-summary')).toContainText('SSH密钥')
    await expect(cred.locator('.cred-summary')).toContainText('git.e2e.example')
    await page.reload()
    const cred2 = card(page, '我的 Git 凭据')
    await expect(cred2.locator('.status-pill')).toContainText('已配置')
    await expect(cred2).not.toContainText('e2e-fake-key-material')
    await expect(formItem(cred2, '私钥口令').locator('input')).toHaveAttribute('placeholder', '已配置，留空保持不变')
    const info = await userApi.get('/auth/me/git-credentials')
    expect(info.auth_type).toBe('ssh')
    expect(JSON.stringify(info)).not.toContain('e2e-fake-key-material')
    expect(JSON.stringify(info)).not.toContain('e2e-passphrase')

    await cred2.getByRole('button', { name: '清除' }).click()
    await page.locator('.el-popconfirm:visible').getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '已清除个人 Git 凭据')
  })
})
