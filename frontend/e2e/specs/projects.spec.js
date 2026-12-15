// 项目：列表、新建（上传型 / 空项目 / Git 表单校验）、编辑、删除；项目工作台四个页签（代码 / 版本 / 爬虫 / 设置）
import { expect, uniqName, expectMessage, chooseOption, poll } from '../fixtures/index.js'
import { test, makeZip, uploadViaDialog, dialogByTitle, confirmMessageBox } from '../fixtures/projects-helpers.js'

// 版本"当前"标签（排除切换时正在离场动画中的旧标签）
const CURRENT_TAG = '.el-tag:not([class*="leave"])'
const projectRow = (page, name) => page.locator('.el-table__body tr').filter({ hasText: name }).first()

/** 打开项目工作台某个页签 */
async function openWorkspace(page, projectId, tab) {
  await page.goto(`/projects/${projectId}${tab ? `?tab=${tab}` : ''}`)
  await expect(page.locator('.workspace-tabs')).toBeVisible()
}

test.describe('项目管理', () => {
  test('列表与新建：先建空项目 → 编辑 → 删除', async ({ api, adminPage: page }) => {
    const name = uniqName('empty')
    await page.goto('/projects')
    await expect(page.getByRole('heading', { name: '项目管理' })).toBeVisible()

    await page.getByRole('button', { name: '创建项目' }).click()
    const dlg = dialogByTitle(page, '创建项目')
    // 必填校验
    await dlg.locator('.el-radio-button', { hasText: '先建空项目' }).click()
    await dlg.getByRole('button', { name: '确定' }).click()
    await expect(dlg.getByText('请输入项目名称')).toBeVisible()

    await dlg.locator('.el-form-item', { hasText: '项目名称' }).locator('input').fill(name)
    await expect(dlg.getByText('先建空项目，之后可在项目里上传代码包或配置 Git')).toBeVisible()
    await dlg.locator('.el-form-item', { hasText: '描述' }).locator('textarea').fill('e2e 空项目')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '创建成功')
    await expect(dlg).toBeHidden()

    const row = projectRow(page, name)
    await expect(row).toBeVisible()
    await expect(row).toContainText('上传')
    await expect(row).toContainText('e2e 空项目')
    await expect(row).toContainText('active')
    await expect(row).toContainText('—') // 还没有当前版本

    // 编辑：改描述（团队、代码源不可在此修改）
    await row.getByRole('button', { name: '编辑' }).click()
    const edit = dialogByTitle(page, '编辑项目')
    await expect(edit.locator('.el-form-item', { hasText: '所属团队' }).locator('.el-select__wrapper')).toHaveClass(/is-disabled/)
    await expect(edit.getByText('代码源')).toHaveCount(0)
    await edit.locator('.el-form-item', { hasText: '描述' }).locator('textarea').fill('已修改描述')
    await edit.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '更新成功')
    await expect(projectRow(page, name)).toContainText('已修改描述')

    // 详情按钮进入工作台：空项目引导
    await projectRow(page, name).getByRole('button', { name: '详情' }).click()
    await expect(page).toHaveURL(/\/projects\/\d+$/)
    await expect(page.locator('.page-title')).toHaveText(name)
    await expect(page.getByText('还没有当前版本')).toBeVisible()
    await page.getByRole('button', { name: '前往设置' }).click()
    await expect(page.locator('.el-tabs__item.is-active')).toHaveText('设置')

    // 删除
    await page.goto('/projects')
    await projectRow(page, name).getByRole('button', { name: '删除' }).click()
    await confirmMessageBox(page, '确定')
    await expectMessage(page, '删除成功')
    await expect(page.locator('.el-table__body tr').filter({ hasText: name })).toHaveCount(0)
    const list = await api.get('/projects?limit=100')
    expect(list.items.some((p) => p.name === name)).toBe(false)
  })

  test('新建 Git 型：只验证表单校验（不连外网）', async ({ adminPage: page }) => {
    await page.goto('/projects')
    await page.getByRole('button', { name: '创建项目' }).click()
    const dlg = dialogByTitle(page, '创建项目')
    await dlg.locator('.el-form-item', { hasText: '项目名称' }).locator('input').fill(uniqName('git'))
    // 默认就是 Git 仓库
    await expect(dlg.locator('.el-radio-button.is-active')).toHaveText('Git 仓库')
    await dlg.getByRole('button', { name: '确定' }).click()
    await expect(dlg.getByText('请输入 Git 仓库地址')).toBeVisible()

    const urlInput = dlg.getByPlaceholder('https://github.com/user/repo.git 或 git@github.com:user/repo.git')
    await urlInput.fill('ftp://example.invalid/repo.git')
    await urlInput.blur()
    await expect(dlg.getByText('请输入 HTTP(S) 或 SSH（git@host:path）格式的 Git 地址')).toBeVisible()

    await urlInput.fill('git@example.invalid:team/repo.git')
    await urlInput.blur()
    await expect(dlg.getByText('请输入 HTTP(S) 或 SSH（git@host:path）格式的 Git 地址')).toHaveCount(0)
    await expect(dlg.getByPlaceholder('默认 main（可填分支 / tag / commit）')).toHaveValue('main')
    // 切到上传型，Git 字段消失
    await dlg.locator('.el-radio-button', { hasText: '上传代码包' }).click()
    await expect(urlInput).toHaveCount(0)
    await expect(dlg.getByText('创建后可在项目工作台「代码」页上传代码包')).toBeVisible()
    await dlg.getByRole('button', { name: '取消' }).click()
    await expect(dlg).toBeHidden()
  })

  test('上传型：上传 → 发布 → 爬虫出现 → 代码只读浏览', async ({ api, adminPage: page }) => {
    const name = uniqName('upl')
    await page.goto('/projects')
    await page.getByRole('button', { name: '创建项目' }).click()
    const dlg = dialogByTitle(page, '创建项目')
    await dlg.locator('.el-form-item', { hasText: '项目名称' }).locator('input').fill(name)
    await dlg.locator('.el-radio-button', { hasText: '上传代码包' }).click()
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '创建成功')
    await projectRow(page, name).getByRole('button', { name: '详情' }).click()
    await expect(page.locator('.page-title')).toHaveText(name)

    // 代码页引导 → 上传新版本
    const { pkg, zip } = makeZip([{ name: 'alpha', kind: 'ok' }, { name: 'beta', kind: 'ok' }])
    await page.locator('.project-code-tab').getByRole('button', { name: '上传新版本' }).click()
    // 非法扩展名被拒绝
    const upDlg = dialogByTitle(page, '上传新版本')
    await expect(upDlg.getByRole('button', { name: '上传', exact: true })).toBeDisabled()
    await uploadViaDialog(page, zip, 'e2e 第一版')

    // 自动切到版本页：#1 未发布
    await expect(page.locator('.el-tabs__item.is-active')).toHaveText('版本')
    const revRow = page.locator('.project-revisions-tab > .el-card .el-table__body tr')
      .filter({ has: page.locator('.rev-seq', { hasText: /^#1$/ }) })
    await expect(revRow).toContainText('e2e 第一版')
    await expect(revRow).toContainText('上传')
    await expect(revRow.locator('td').nth(5)).toHaveText('2') // 爬虫数
    await expect(revRow.locator(CURRENT_TAG, { hasText: /^当前$/ })).toHaveCount(0)

    // 发布
    await revRow.getByRole('button', { name: '发布' }).click()
    await confirmMessageBox(page, '发布')
    await expectMessage(page, '发布成功')
    await expect(revRow.locator(CURRENT_TAG, { hasText: /^当前$/ })).toBeVisible()
    await expect(page.locator('.title-tag', { hasText: '当前版本 #1' })).toBeVisible()

    // 爬虫页签：两个爬虫自动出现
    await page.locator('.el-tabs__item', { hasText: '爬虫' }).click()
    const spidersTab = page.locator('.project-spiders-tab')
    for (const s of ['alpha', 'beta']) {
      const r = spidersTab.locator('> .el-card .el-table__body tr').filter({ hasText: `${pkg}.spiders.${s}` })
      await expect(r).toBeVisible()
      await expect(r).toContainText('启用')
      await expect(r).toContainText('未运行')
    }

    // 代码页签：当前版本摘要 + 只读文件树
    await page.locator('.el-tabs__item', { hasText: '代码' }).click()
    const codeTab = page.locator('.project-code-tab')
    await expect(codeTab.getByText('当前版本摘要')).toBeVisible()
    await expect(codeTab.locator('.el-descriptions')).toContainText('e2e 第一版')
    await expect(codeTab.getByText('版本文件（只读）')).toBeVisible()
    await codeTab.locator('.el-tree-node__content', { hasText: 'crawlo.cfg' }).click()
    await expect(codeTab.locator('.file-name')).toHaveText('crawlo.cfg')
    await expect(codeTab.locator('.code-content')).toContainText(`default = ${pkg}.settings`)
    // 目录展开 → 爬虫源码
    await codeTab.locator('.el-tree-node__content', { hasText: pkg }).locator('.el-tree-node__expand-icon').click()
    await codeTab.locator('.el-tree-node__content', { hasText: /^\s*spiders/ }).locator('.el-tree-node__expand-icon').click()
    await codeTab.locator('.el-tree-node__content', { hasText: 'alpha.py' }).click()
    await expect(codeTab.locator('.code-content')).toContainText("name = 'alpha'")
    // 只读：页面上没有可编辑的代码区域
    await expect(codeTab.locator('textarea, [contenteditable=true]')).toHaveCount(0)

    // 列表显示当前版本摘要
    await page.goto('/projects')
    await expect(projectRow(page, name)).toContainText('#1 ·')

    const project = (await api.get('/projects?limit=100')).items.find((p) => p.name === name)
    expect(project.current_revision_id).toBeTruthy()
  })

  test('版本页签：上传 v2 → 发布 → 回滚到 v1、事件、发现结果、查看文件', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({ name: uniqName('rev'), spiders: [{ name: 'one', kind: 'ok' }] })
    await openWorkspace(page, seed.project.id, 'revisions')

    // 上传 v2：多一个爬虫 two
    const { zip } = makeZip([{ name: 'one', kind: 'ok' }, { name: 'two', kind: 'ok' }], { pkg: seed.pkg, tag: 'v2' })
    await page.locator('.project-revisions-tab').getByRole('button', { name: '上传新版本' }).click()
    await uploadViaDialog(page, zip, 'v2 多一个爬虫')
    // 只取版本列表（页签内还有事件 / 发现结果等对话框里的表格）
    const rows = page.locator('.project-revisions-tab > .el-card .el-table__body tr')
    // 按"版本"列定位（"创建者"列也会显示 #<用户 ID>）
    const v1 = rows.filter({ has: page.locator('.rev-seq', { hasText: /^#1$/ }) })
    const v2 = rows.filter({ has: page.locator('.rev-seq', { hasText: /^#2$/ }) })
    await expect(v2).toContainText('v2 多一个爬虫')
    await expect(v1.locator(CURRENT_TAG, { hasText: /^当前$/ })).toBeVisible()

    // 发现结果（未发布的 v2）
    await v2.getByRole('button', { name: '发现结果' }).click()
    const disc = dialogByTitle(page, '版本 #2 发现结果')
    await expect(disc.getByText('非当前版本')).toBeVisible()
    await expect(disc.getByText('爬虫 2 个')).toBeVisible()
    await expect(disc.locator('.el-table__body')).toContainText('two')
    await disc.locator('.el-dialog__headerbtn').click()

    // 查看文件（只读对话框）
    await v2.getByRole('button', { name: '查看文件' }).click()
    const files = dialogByTitle(page, '版本 #2 文件（只读）')
    await expect(files.locator('.el-tree-node__content', { hasText: 'crawlo.cfg' })).toBeVisible()
    await files.locator('.el-dialog__headerbtn').click()

    // 发布 v2 → 爬虫 two 出现
    await v2.getByRole('button', { name: '发布' }).click()
    await confirmMessageBox(page, '发布')
    await expectMessage(page, '发布成功')
    await expect(v2.locator(CURRENT_TAG, { hasText: /^当前$/ })).toBeVisible()
    await poll(async () => (await api.spiders(seed.project.id)).some((s) => s.name === 'two'), { what: '爬虫 two 同步' })

    // 回滚到 v1：按钮文字为"回滚到此版本"；two 变为 missing
    await v1.getByRole('button', { name: '回滚到此版本' }).click()
    await confirmMessageBox(page, '回滚到该版本')
    await expectMessage(page, '回滚成功')
    await expect(v1.locator(CURRENT_TAG, { hasText: /^当前$/ })).toBeVisible()
    await expect(page.locator('.title-tag', { hasText: '当前版本 #1' })).toBeVisible()
    await page.locator('.el-tabs__item', { hasText: '爬虫' }).click()
    await expect(page.locator('.project-spiders-tab > .el-card .el-table__body tr').filter({ hasText: `${seed.pkg}.spiders.two` })
      .getByText('版本中已不存在')).toBeVisible()

    // 事件记录：v1 有 上传 / 发布 / 回滚 三条，v2 有 上传 / 发布 两条
    await page.locator('.el-tabs__item', { hasText: '版本' }).click()
    await v1.getByRole('button', { name: '事件' }).click()
    const ev = dialogByTitle(page, '版本 #1 事件记录')
    await expect(ev.locator('.el-table__body tr')).toHaveCount(3)
    for (const action of ['上传', '发布', '回滚']) await expect(ev.locator('.el-table__body')).toContainText(action)
    await expect(ev.locator('.el-table__body')).toContainText('admin')
    // 回归：从版本 / 到版本显示版本序号 #seq（与版本列表一致），此前显示的是版本 ID
    const rollbackRow = ev.locator('.el-table__body tr').filter({ hasText: '回滚' })
    await expect(rollbackRow.locator('td').nth(3)).toHaveText('#2')
    await expect(rollbackRow.locator('td').nth(4)).toHaveText('#1')
    await ev.locator('.el-dialog__headerbtn').click()
    await v2.getByRole('button', { name: '事件' }).click()
    await expect(dialogByTitle(page, '版本 #2 事件记录').locator('.el-table__body tr')).toHaveCount(2)
  })

  test('爬虫页签：立即发现、启用开关、运行', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({ name: uniqName('psp'), spiders: [{ name: 'runme', kind: 'ok' }] })
    await openWorkspace(page, seed.project.id, 'spiders')
    const tab = page.locator('.project-spiders-tab')
    // 只取爬虫列表（发现结果对话框里也有表格）
    const row = tab.locator('> .el-card .el-table__body tr').filter({ hasText: 'runme' })
    await expect(row).toContainText('启用')

    // 立即发现：弹出发现结果（已同步爬虫表，更新 runme）
    await tab.getByRole('button', { name: '立即发现' }).click()
    const disc = dialogByTitle(page, '发现结果')
    await expect(disc.getByText('发现爬虫 1 个')).toBeVisible()
    await expect(disc.getByText('已同步爬虫表')).toBeVisible()
    await expect(disc.locator('.sync-stats')).toContainText('缺失：无')
    await disc.locator('.el-dialog__headerbtn').click()

    // 禁用 → 运行按钮不可用；再启用
    await row.locator('.el-switch').click()
    await expectMessage(page, '已禁用')
    await expect(row).toContainText('已禁用')
    await expect(row.getByRole('button', { name: '运行' })).toBeDisabled()
    expect((await api.get(`/spiders/${seed.spiders.runme.id}`)).enabled).toBe(false)
    await row.locator('.el-switch').click()
    await expectMessage(page, '已启用')
    await expect(row.getByRole('button', { name: '运行' })).toBeEnabled()

    // 运行：对话框默认选中在线服务器 e2e-local
    await row.getByRole('button', { name: '运行' }).click()
    const runDlg = dialogByTitle(page, '运行爬虫 - runme')
    await expect(runDlg.locator('.el-form-item', { hasText: '服务器' }).locator('.el-select')).toContainText('e2e-local')
    await runDlg.getByRole('button', { name: '确认运行' }).click()
    await expect(page.locator('.el-message--success').first()).toBeVisible()
    await expect(runDlg).toBeHidden()
    const run = await poll(async () => (await api.get(`/runs?spider_id=${seed.spiders.runme.id}`)).items?.[0], { what: '运行创建' })
    const done = await api.waitRun(run.id)
    expect(done.status).toBe('success')
    await tab.getByRole('button', { name: '刷新' }).click()
    await expect(row).toContainText('success')
  })

  test('设置页签：默认参数键值表格、代码源设置保存、密钥管理', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({ name: uniqName('set'), spiders: [{ name: 'cfg', kind: 'ok' }] })
    await openWorkspace(page, seed.project.id, 'settings')
    const tab = page.locator('.project-settings-tab')

    // 默认设置（-s）：填一行，再添加一行
    const settingsItem = tab.locator('.el-form-item').filter({ has: page.locator('.el-form-item__label', { hasText: '默认设置（-s）' }) })
    await settingsItem.getByPlaceholder('如 LOG_LEVEL').first().fill('LOG_LEVEL')
    await settingsItem.getByPlaceholder('如 DEBUG').first().fill('DEBUG')
    await settingsItem.getByRole('button', { name: '+ 添加默认设置' }).click()
    await settingsItem.getByPlaceholder('如 LOG_LEVEL').nth(1).fill('CONCURRENCY')
    await settingsItem.getByPlaceholder('如 DEBUG').nth(1).fill('4')
    const envItem = tab.locator('.el-form-item').filter({ has: page.locator('.el-form-item__label', { hasText: '默认环境变量' }) })
    await envItem.getByPlaceholder('如 API_REGION').first().fill('API_REGION')
    await envItem.getByPlaceholder('值，或 secret:<名称>').first().fill('sh')
    // 删除一行再加回来：删除第二行 CONCURRENCY
    await settingsItem.locator('.kv-row').nth(1).getByRole('button', { name: '删除' }).click()
    await expect(settingsItem.locator('.kv-row')).toHaveCount(1)
    // 描述
    await tab.locator('.el-form-item', { hasText: '描述' }).locator('textarea').first().fill('设置页修改的描述')
    await tab.getByRole('button', { name: '保存设置' }).click()
    await expectMessage(page, '设置已保存')
    let p = await api.get(`/projects/${seed.project.id}`)
    expect(p.default_settings).toEqual({ LOG_LEVEL: 'DEBUG' })
    expect(p.default_env).toEqual({ API_REGION: 'sh' })
    expect(p.description).toBe('设置页修改的描述')

    // 刷新后表单回填
    await page.reload()
    await expect(settingsItem.getByPlaceholder('如 LOG_LEVEL').first()).toHaveValue('LOG_LEVEL')
    await expect(envItem.getByPlaceholder('值，或 secret:<名称>').first()).toHaveValue('sh')

    // 代码源：切到 Git 且地址为空 → 提示；填地址保存 → 项目变为 Git 型（不触发同步，不连外网）
    await tab.getByText('Git 仓库', { exact: true }).click()
    await tab.getByRole('button', { name: '保存设置' }).click()
    await expectMessage(page, 'Git 代码源必须配置 git_url')
    await tab.getByPlaceholder('https://github.com/user/repo.git 或 git@github.com:user/repo.git').fill('https://git.example.invalid/team/repo.git')
    await tab.getByPlaceholder('默认 main').fill('release')
    await tab.getByPlaceholder('留空 = 仓库根目录；如 src/project').fill('src')
    const saved = page.waitForResponse((r) => r.url().endsWith(`/projects/${seed.project.id}`) && ['PUT', 'PATCH'].includes(r.request().method()))
    await tab.getByRole('button', { name: '保存设置' }).click()
    expect((await saved).status()).toBe(200)
    p = await api.get(`/projects/${seed.project.id}`)
    expect(p.source_type).toBe('git')
    expect(p.git_url).toBe('https://git.example.invalid/team/repo.git')
    expect(p.git_ref).toBe('release')
    expect(p.subdir).toBe('src')
    await expect(page.locator('.page-header, .el-page-header').locator('.title-tag', { hasText: 'Git' })).toBeVisible()
    // 切回上传型
    await tab.getByText('上传代码包', { exact: true }).click()
    await expect(tab.locator('.el-radio.is-checked')).toHaveText('上传代码包')
    await tab.getByRole('button', { name: '保存设置' }).click()
    await expect.poll(async () => (await api.get(`/projects/${seed.project.id}`)).source_type).toBe('upload')

    // 密钥管理：新建项目级密钥（校验）→ 停用 → 编辑 → 删除
    const sm = page.locator('.secret-manager')
    await sm.getByRole('button', { name: '新建密钥' }).click()
    const sdlg = dialogByTitle(page, '新建密钥')
    await sdlg.getByPlaceholder('如 WEBSITE_PASSWORD（不含空白与冒号）').fill('bad:name')
    await sdlg.getByRole('button', { name: '保存' }).click()
    await expect(sdlg.getByText('密钥名称不能包含空白或冒号')).toBeVisible()
    await expect(sdlg.getByText('请输入密钥值')).toBeVisible()
    const secretName = `E2E_${Date.now()}`
    await sdlg.getByPlaceholder('如 WEBSITE_PASSWORD（不含空白与冒号）').fill(secretName)
    await sdlg.getByPlaceholder('请输入密钥值（只写不读）').fill('s3cr3t-value')
    await sdlg.getByRole('button', { name: '保存' }).click()
    await expect(sdlg).toBeHidden()
    const srow = sm.locator('.el-table__body tr').filter({ hasText: secretName })
    await expect(srow).toContainText('项目级')
    await expect(srow).toContainText('已设置')
    await expect(srow).toContainText('启用')
    // 值不回显
    await expect(sm).not.toContainText('s3cr3t-value')
    await srow.getByRole('button', { name: '停用' }).click()
    await confirmMessageBox(page, '确定')
    await expectMessage(page, '已停用')
    await expect(srow.locator('td').nth(3)).toHaveText('停用')
    // 团队级视图里看不到项目级密钥
    await sm.locator('.el-radio-button', { hasText: '团队级' }).click()
    await expect(sm.locator('.el-table__body tr').filter({ hasText: secretName })).toHaveCount(0)
    await sm.locator('.el-radio-button', { hasText: '项目级' }).click()
    // 编辑：值留空保持原值
    await srow.getByRole('button', { name: '编辑/改值' }).click()
    const edlg = dialogByTitle(page, '编辑密钥')
    await expect(edlg.getByPlaceholder('留空保持原值（只写不读，不会回显）')).toHaveValue('')
    await edlg.locator('.el-form-item', { hasText: '描述' }).locator('textarea').fill('e2e 密钥')
    await edlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '密钥已更新')
    await expect(srow).toContainText('e2e 密钥')
    await srow.getByRole('button', { name: '删除' }).click()
    await confirmMessageBox(page, '确定')
    await expect(sm.locator('.el-table__body tr').filter({ hasText: secretName })).toHaveCount(0)
  })

  test('删除项目：确认后从列表消失，详情不可访问', async ({ api, adminPage: page }) => {
    const seed = await api.seedProject({ name: uniqName('del'), spiders: [{ name: 'gone', kind: 'ok' }] })
    await page.goto('/projects')
    const row = projectRow(page, seed.project.name)
    await expect(row).toBeVisible()
    // 取消不删除
    await row.getByRole('button', { name: '删除' }).click()
    await confirmMessageBox(page, '取消')
    await expect(row).toBeVisible()
    await row.getByRole('button', { name: '删除' }).click()
    await confirmMessageBox(page, '确定')
    await expectMessage(page, '删除成功')
    await expect(page.locator('.el-table__body tr').filter({ hasText: seed.project.name })).toHaveCount(0)
    const res = await api.raw('GET', `/projects/${seed.project.id}`)
    expect(res.status).toBe(404)
  })

  test('团队切换器：按当前团队过滤项目列表', async ({ api, adminPage: page }) => {
    const teamName = uniqName('pteam')
    const team = await api.post('/teams', { name: teamName })
    const inTeam = await api.createProject({ name: uniqName('inteam'), teamId: team.id })
    await page.goto('/projects')
    await chooseOption(page, page.locator('.team-switcher'), teamName)
    await expect(projectRow(page, inTeam.name)).toBeVisible()
    await expect(page.locator('.el-table__body tr')).toHaveCount(1)
    // 恢复全部团队，避免影响后续页面
    await page.locator('.team-switcher').hover()
    await page.locator('.team-switcher .el-select__clear').click()
    await expect(page.locator('.el-table__body tr').filter({ hasText: inTeam.name })).toBeVisible()
  })
})
