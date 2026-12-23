// 用户管理 / 团队（补充）：按团队、按"启用"状态筛选；创建时填邮箱、设为平台管理员、关闭"首次登录改密"；
// 编辑对话框的"启用"开关；新建团队自定义标识（slug）
import { expect, expectMessage, dialog, formItem, tableRow, Api, uniqName } from '../fixtures/index.js'
import { test, uniqIdent, pickOption } from '../fixtures/admin-helpers.js'

const PASSWORD = 'E2e-Passw0rd-1'
const search = (page) => page.locator('.search-form')

test.describe('用户管理 / 团队（补充）', () => {
  test('创建：邮箱 + 平台管理员 + 关闭首次改密 → 按团队 / 启用状态筛选 → 编辑里关闭"启用"', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('ut') })
    const username = uniqIdent('ux')
    const other = uniqIdent('uo')
    await api.createUser({ username: other, password: PASSWORD, teamId: await api.defaultTeamId() })
    await page.goto('/users')
    await page.getByRole('button', { name: '创建用户' }).click()
    const dlg = dialog(page, '创建用户')
    await formItem(dlg, '用户名').locator('input').fill(username)
    await formItem(dlg, '邮箱').locator('input').fill(`${username}@example.com`)
    await formItem(dlg, '密码').locator('input').fill(PASSWORD)
    await formItem(dlg, '平台管理员').locator('.el-switch').click()
    const mustChange = dlg.locator('.el-form-item').filter({ hasText: '改密' }).locator('.el-switch, .el-checkbox').first()
    await mustChange.click()
    await dlg.getByRole('button', { name: '添加团队' }).click()
    const teamRow = dlg.locator('.team-row').first()
    await pickOption(page, teamRow.locator('.el-select').first(), team.name)
    await pickOption(page, teamRow.locator('.el-select').nth(1), '开发（developer）')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '创建成功')

    // 首次改密关闭：直接登录不要求改密；平台管理员
    const res = await fetch(`${api.backendUrl}/api/v1/auth/login`, {
      method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ username, password: PASSWORD })
    })
    expect((await res.json()).must_change_password).toBeFalsy()
    const me = await (await Api.login(username, PASSWORD)).me()
    expect(me.is_superuser).toBe(true)
    expect(me.email).toBe(`${username}@example.com`)

    // 按团队筛选：只有该团队成员
    await pickOption(page, formItem(search(page), '团队').locator('.el-select'), team.name)
    await search(page).getByRole('button', { name: '搜索' }).click()
    await expect(tableRow(page, username)).toBeVisible()
    // 只有该团队成员：创建者 admin（owner）与新用户；只属于默认团队的用户不出现
    await expect(page.locator('.el-table__body tr').filter({ hasText: other })).toHaveCount(0)
    await expect(page.locator('.el-table__body tr')).toHaveCount(2)
    // 状态"启用"
    await pickOption(page, formItem(search(page), '状态').locator('.el-select'), '启用')
    await search(page).getByRole('button', { name: '搜索' }).click()
    await expect(tableRow(page, username)).toContainText('启用')

    // 编辑：关闭"启用" → 状态变为禁用、不能登录
    await tableRow(page, username).getByRole('button', { name: '编辑' }).click()
    const edlg = dialog(page, '编辑用户')
    await formItem(edlg, '启用').locator('.el-switch').click()
    await edlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '更新成功')
    await expect(Api.login(username, PASSWORD)).rejects.toThrow(/40[13]/)
    await search(page).getByRole('button', { name: '重置' }).click()
    await search(page).getByPlaceholder('请输入用户名').fill(username)
    await search(page).getByRole('button', { name: '搜索' }).click()
    await expect(tableRow(page, username)).toContainText('禁用')
  })

  test('新建团队：自定义标识（slug）显示在团队信息中', async ({ adminPage: page, api }) => {
    const name = uniqName('slug')
    const slug = `e2e-slug-${Date.now().toString(36)}`
    await page.goto('/teams')
    await page.getByRole('button', { name: '新建团队' }).click()
    const dlg = dialog(page, '新建团队')
    await formItem(dlg, '名称').locator('input').fill(name)
    await formItem(dlg, '标识').locator('input').fill(slug)
    await dlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '团队已创建')
    await expect(page.locator('.team-name')).toHaveText(name)
    await expect(page.locator('.team-slug')).toHaveText(slug)
    const teams = api.items(await api.get('/teams'))
    expect(teams.find((t) => t.name === name)?.slug).toBe(slug)
  })
})
