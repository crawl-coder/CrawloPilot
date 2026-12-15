// 个人中心：编辑资料、改密（专用账号，不动 admin）、我的 Git 凭据、API Token（明文只显示一次 / 吊销）
import { expect, expectMessage, dialog, formItem, confirmBox, tableRow, Api, loginWithToken } from '../fixtures/index.js'
import { test, uniqIdent } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'

/** 建一个普通成员并在浏览器里以其身份打开个人中心 */
async function openAsNewUser(page, api, label) {
  const username = uniqIdent(label)
  await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId() })
  const userApi = await Api.login(username, PASSWORD)
  await loginWithToken(page, userApi.token, '/profile')
  await expect(page.getByRole('heading', { name: '个人中心' })).toBeVisible()
  return { username, userApi }
}

const card = (page, title) => page.locator('.profile-card').filter({ has: page.locator('h3', { hasText: title }) })

test.describe('个人中心', () => {
  test('编辑资料 → 修改密码（校验、旧密码错误、成功后会话延续）', async ({ page, api }) => {
    const { username, userApi } = await openAsNewUser(page, api, 'pf')
    const account = card(page, '资料与密码')

    await formItem(account, '姓名').locator('input').fill('E2E 个人')
    await formItem(account, '邮箱').locator('input').fill(`${username}@e2e.example.com`)
    await account.getByRole('button', { name: '保存资料' }).click()
    await expectMessage(page, '资料已保存')
    const me = await userApi.me()
    expect(me.full_name).toBe('E2E 个人')
    expect(me.email).toBe(`${username}@e2e.example.com`)

    // 校验：确认不一致
    await formItem(account, '当前密码').locator('input').fill(PASSWORD)
    await formItem(account, '新密码').locator('input').fill('E2e-Profile-Passw0rd')
    await formItem(account, '确认新密码').locator('input').fill('not-the-same-1')
    await account.getByRole('button', { name: '修改密码' }).click()
    await expect(account.getByText('两次输入的密码不一致')).toBeVisible()

    // 当前密码错误：接口拒绝，给出错误提示
    await formItem(account, '当前密码').locator('input').fill('wrong-old-password')
    await formItem(account, '确认新密码').locator('input').fill('E2e-Profile-Passw0rd')
    await account.getByRole('button', { name: '修改密码' }).click()
    await expect(page.locator('.el-message--error').filter({ hasText: '旧密码不正确' })).toBeVisible()
    await expect(page).toHaveURL(/\/profile/)

    await formItem(account, '当前密码').locator('input').fill(PASSWORD)
    await account.getByRole('button', { name: '修改密码' }).click()
    await expectMessage(page, '密码已修改')
    await expect(formItem(account, '当前密码').locator('input')).toHaveValue('')

    // 旧 token 失效，但页面换成了新 token：继续操作不会被踢回登录页
    expect((await userApi.raw('GET', '/auth/me')).status).toBe(401)
    await page.goto('/projects')
    await expect(page).toHaveURL(/\/projects/)
    await expect(page.locator('.user-name')).toContainText(username)
    await expect(Api.login(username, PASSWORD)).rejects.toThrow(/401/)
    await Api.login(username, 'E2e-Profile-Passw0rd')
  })

  test('我的 Git 凭据：保存 → 已配置（密文不回显）→ 清除', async ({ page, api }) => {
    const { userApi } = await openAsNewUser(page, api, 'git')
    const cred = card(page, '我的 Git 凭据')
    await expect(cred.locator('.status-pill')).toContainText('未配置')

    await formItem(cred, 'Host').locator('input').fill('git.e2e.example')
    await formItem(cred, '用户名').locator('input').fill('e2e-git-user')
    await formItem(cred, '密码/Token').locator('input').fill('e2e-personal-token')
    await formItem(cred, '默认分支').locator('input').fill('develop')
    await cred.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '个人 Git 凭据已保存')
    await expect(cred.locator('.status-pill')).toContainText('已配置')
    await expect(cred.locator('.cred-summary')).toContainText('git.e2e.example')
    await expect(cred.locator('.cred-summary')).toContainText('e2e-git-user')
    await expect(cred.locator('.cred-summary')).toContainText('develop')
    await expect(formItem(cred, '密码/Token').locator('input')).toHaveAttribute('placeholder', '已配置，留空保持不变')

    const info = await userApi.get('/auth/me/git-credentials')
    expect(info.configured).toBe(true)
    expect(JSON.stringify(info)).not.toContain('e2e-personal-token')

    // 刷新后仍为已配置
    await page.reload()
    await expect(card(page, '我的 Git 凭据').locator('.status-pill')).toContainText('已配置')

    await card(page, '我的 Git 凭据').getByRole('button', { name: '清除' }).click()
    await page.locator('.el-popconfirm:visible').getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '已清除个人 Git 凭据')
    await expect(card(page, '我的 Git 凭据').locator('.status-pill')).toContainText('未配置')
    expect((await userApi.get('/auth/me/git-credentials')).configured).toBe(false)
  })

  test('API Token：新建（明文只显示一次）→ 可调接口 → 吊销后 401', async ({ page, api }) => {
    const { username } = await openAsNewUser(page, api, 'pt')
    const tokens = card(page, 'API Token')
    await expect(tokens.getByText('还没有 API Token')).toBeVisible()

    await tokens.getByRole('button', { name: '新建 Token' }).click()
    let dlg = dialog(page, '新建 API Token')
    await expect(dlg.getByRole('button', { name: '创建' })).toBeDisabled()
    await formItem(dlg, '名称').locator('input').fill('e2e-ci')
    await dlg.getByRole('button', { name: '创建' }).click()
    await expect(dlg.getByText('请立即复制保存，关闭后无法再次查看明文')).toBeVisible()
    const plain = await dlg.locator('.token-plain input').inputValue()
    expect(plain).toMatch(/^cpt_/)

    // 用明文 Token 调接口
    const tokenApi = new Api(api.backendUrl, plain)
    expect((await tokenApi.me()).username).toBe(username)

    await dlg.getByRole('button', { name: '完成' }).click()
    const row = tableRow(tokens, 'e2e-ci')
    await expect(row).toContainText('有效')
    await expect(row).toContainText('不限')
    await expect(row).toContainText('与本人权限相同')
    // 列表只显示前缀，不含明文
    await expect(tokens).not.toContainText(plain)
    const prefix = plain.split('_')[1]
    await expect(row).toContainText(`cpt_${prefix}_`)

    // 再次打开对话框是空表单，不再显示明文
    await tokens.getByRole('button', { name: '新建 Token' }).click()
    dlg = dialog(page, '新建 API Token')
    await expect(dlg.locator('.token-plain')).toHaveCount(0)
    await dlg.getByRole('button', { name: '取消' }).click()

    await row.getByRole('button', { name: '吊销' }).click()
    await confirmBox(page)
    await expectMessage(page, '已吊销')
    await expect(tableRow(tokens, 'e2e-ci')).toContainText('已吊销')
    expect((await tokenApi.raw('GET', '/auth/me')).status).toBe(401)
  })
})
