// 登录与改密（补充）：登录页密码显示 / 隐藏；首次改密页的必填与长度校验、"退出登录"按钮
import { test, expect, Api } from '../fixtures/index.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'

test.describe('登录与改密（补充）', () => {
  test('登录页：密码框显示 / 隐藏切换', async ({ page }) => {
    await page.goto('/login')
    const pwd = page.getByPlaceholder('密码')
    await pwd.fill('abc-secret')
    await expect(pwd).toHaveAttribute('type', 'password')
    const item = page.locator('.el-form-item').filter({ has: pwd })
    await item.locator('.el-input__password').click()
    await expect(pwd).toHaveAttribute('type', 'text')
    await item.locator('.el-input__password').click()
    await expect(pwd).toHaveAttribute('type', 'password')
  })

  test('首次改密页：必填 / 至少 8 位校验；"退出登录"回到登录页且 token 失效', async ({ page, api }) => {
    const username = uniqIdent('cpw')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId(), mustChange: true })
    await page.goto('/login')
    await page.getByPlaceholder('用户名或手机号').fill(username)
    await page.getByPlaceholder('密码').fill(PASSWORD)
    await page.getByRole('button', { name: '登录' }).click()
    await expect(page).toHaveURL(/\/change-password/)

    await page.getByRole('button', { name: '保存' }).click()
    await expect(page.getByText('请输入当前密码')).toBeVisible()
    await expect(page.getByText('请输入新密码')).toBeVisible()
    await page.getByPlaceholder('至少 8 位').fill('short')
    await page.getByPlaceholder('至少 8 位').blur()
    await expect(page.getByText('密码长度至少 8 位')).toBeVisible()

    const token = await page.evaluate(() => localStorage.getItem('token'))
    await page.getByRole('button', { name: '退出登录' }).click()
    await expect(page).toHaveURL(/\/login/)
    expect(await page.evaluate(() => localStorage.getItem('token'))).toBeFalsy()
    // 服务端已吊销该 token
    expect((await new Api(api.backendUrl, token).raw('GET', '/auth/me')).status).toBe(401)
  })
})
