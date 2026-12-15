// 用户管理：新建用户（含团队归属、首次改密）、编辑、重置密码、停用 / 启用、审批待审批账号、全部 API Token
import { expect, expectMessage, dialog, formItem, confirmBox, tableRow, Api } from '../fixtures/index.js'
import { test, uniqIdent, markUserPending, pickOption as chooseOption } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'

async function searchUser(page, username) {
  await page.getByPlaceholder('请输入用户名').fill(username)
  await page.getByRole('button', { name: '搜索' }).click()
  const row = tableRow(page, username)
  await expect(row).toBeVisible()
  return row
}

test.describe('用户管理', () => {
  test('新建用户：必填校验 → 带团队归属创建 → 首次登录须改密', async ({ adminPage: page, api }) => {
    const username = uniqIdent('nu')
    await page.goto('/users')
    await expect(page.getByRole('heading', { name: '用户管理' })).toBeVisible()
    await page.getByRole('button', { name: '创建用户' }).click()
    const dlg = dialog(page, '创建用户')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expect(dlg.getByText('请输入用户名')).toBeVisible()
    await expect(dlg.getByText('密码至少 8 位')).toBeVisible()

    await formItem(dlg, '用户名').locator('input').fill(username)
    await formItem(dlg, '姓名').locator('input').fill('E2E 新用户')
    await formItem(dlg, '密码').locator('input').fill(PASSWORD)
    await dlg.getByRole('button', { name: '添加团队' }).click()
    const teamRow = dlg.locator('.team-row').first()
    await chooseOption(page, teamRow.locator('.el-select').first(), '默认团队')
    await chooseOption(page, teamRow.locator('.el-select').nth(1), '只读（viewer）')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '创建成功')

    const row = await searchUser(page, username)
    await expect(row).toContainText('默认团队 · viewer')
    await expect(row).toContainText('启用')
    await expect(row).toContainText('E2E 新用户')

    // "首次登录改密"默认开启
    const res = await fetch(`${api.backendUrl}/api/v1/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ username, password: PASSWORD })
    })
    expect((await res.json()).must_change_password).toBe(true)
  })

  test('编辑用户：修改姓名与团队角色', async ({ adminPage: page, api }) => {
    const username = uniqIdent('ed')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId(), role: 'viewer' })
    await page.goto('/users')
    const row = await searchUser(page, username)
    await row.getByRole('button', { name: '编辑' }).click()
    const dlg = dialog(page, '编辑用户')
    await expect(formItem(dlg, '用户名').locator('input')).toBeDisabled()
    await formItem(dlg, '姓名').locator('input').fill('改过的姓名')
    await chooseOption(page, dlg.locator('.team-row').first().locator('.el-select').nth(1), '开发（developer）')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '更新成功')
    await expect(tableRow(page, username)).toContainText('改过的姓名')
    await expect(tableRow(page, username)).toContainText('默认团队 · developer')
  })

  test('重置密码：两次不一致校验 → 重置后旧密码失效、新密码须先改密', async ({ adminPage: page, api }) => {
    const username = uniqIdent('rp')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId() })
    const userApi = await Api.login(username, PASSWORD)

    await page.goto('/users')
    const row = await searchUser(page, username)
    await row.getByRole('button', { name: '重置密码' }).click()
    const dlg = dialog(page, '重置密码')
    await formItem(dlg, '新密码').locator('input').fill('E2e-Reset-Passw0rd')
    await formItem(dlg, '确认密码').locator('input').fill('something-else-1')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expect(dlg.getByText('两次输入的密码不一致')).toBeVisible()
    await formItem(dlg, '确认密码').locator('input').fill('E2e-Reset-Passw0rd')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '密码重置成功')

    // 旧会话失效；旧密码不能登录；新密码登录后须改密
    expect((await userApi.raw('GET', '/auth/me')).status).toBe(401)
    await expect(Api.login(username, PASSWORD)).rejects.toThrow(/401/)
    const res = await fetch(`${api.backendUrl}/api/v1/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ username, password: 'E2e-Reset-Passw0rd' })
    })
    expect(res.status).toBe(200)
    expect((await res.json()).must_change_password).toBe(true)
  })

  test('禁用 → 不能登录 → 启用 → 可以登录；状态筛选', async ({ adminPage: page, api }) => {
    const username = uniqIdent('dis')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId() })
    await page.goto('/users')
    const row = await searchUser(page, username)
    await row.getByRole('button', { name: '禁用' }).click()
    await confirmBox(page)
    await expectMessage(page, '禁用成功')
    await expect(row).toContainText('禁用')
    await expect(Api.login(username, PASSWORD)).rejects.toThrow(/403/)

    // 按状态筛选：禁用
    await chooseOption(page, formItem(page.locator('.search-form'), '状态').locator('.el-select'), '禁用')
    await page.getByRole('button', { name: '搜索' }).click()
    await expect(tableRow(page, username)).toBeVisible()
    const statuses = await page.locator('.el-table__body tr .status-pill').allInnerTexts()
    for (const s of statuses) expect(s).toContain('禁用')

    await tableRow(page, username).getByRole('button', { name: '启用' }).click()
    await confirmBox(page)
    await expectMessage(page, '启用成功')
    await Api.login(username, PASSWORD)
  })

  test('审批待审批账号并加入团队', async ({ adminPage: page, api }) => {
    // 开放注册关闭时没有接口能产生 pending 账号：先建用户再直接改库为 pending（见 admin-helpers.markUserPending）
    const username = uniqIdent('pend')
    const u = await api.createUser({ username, password: PASSWORD })
    markUserPending(u.id)
    await expect(Api.login(username, PASSWORD)).rejects.toThrow(/403/)

    await page.goto('/users')
    await chooseOption(page, formItem(page.locator('.search-form'), '状态').locator('.el-select'), '待审批')
    const row = await searchUser(page, username)
    await expect(row).toContainText('待审批')
    await expect(row.getByRole('button', { name: '重置密码' })).toHaveCount(0)
    await row.getByRole('button', { name: '审批' }).click()
    const dlg = dialog(page, '审批注册')
    await expect(dlg).toContainText(username)
    await chooseOption(page, formItem(dlg, '团队').locator('.el-select'), '默认团队')
    await chooseOption(page, formItem(dlg, '角色').locator('.el-select'), '开发（developer）')
    await dlg.getByRole('button', { name: '通过' }).click()
    await expectMessage(page, '已通过审批')

    const me = await (await Api.login(username, PASSWORD)).me()
    expect(me.status).toBe('active')
    expect(me.teams.find((t) => t.slug === 'default')?.role).toBe('developer')
  })

  test('全部 API Token：按用户筛选 → 吊销 → 该 Token 立即失效', async ({ adminPage: page, api }) => {
    const username = uniqIdent('tok')
    await api.createUser({ username, password: PASSWORD, teamId: await api.defaultTeamId() })
    const userApi = await Api.login(username, PASSWORD)
    const created = await userApi.post('/auth/me/tokens', { name: 'e2e-script', expires_in_days: 30 })
    const tokenApi = new Api(api.backendUrl, created.token)
    expect((await tokenApi.raw('GET', '/auth/me')).status).toBe(200)

    await page.goto('/users')
    await page.getByRole('button', { name: '全部 API Token' }).click()
    const dlg = dialog(page, '全部 API Token')
    await dlg.getByPlaceholder('按用户名 / Token 名称 / 前缀筛选').fill(username)
    const row = tableRow(dlg, username)
    await expect(row).toContainText('e2e-script')
    await expect(row).toContainText('有效')
    await expect(dlg.locator('.el-table__body tr')).toHaveCount(1)
    await row.getByRole('button', { name: '吊销' }).click()
    await confirmBox(page)
    await expectMessage(page, '已吊销')
    await expect(tableRow(dlg, username)).toHaveCount(0)
    await dlg.getByText('包含已吊销').click()
    await expect(tableRow(dlg, username)).toContainText('已吊销')

    expect((await tokenApi.raw('GET', '/auth/me')).status).toBe(401)
  })
})
