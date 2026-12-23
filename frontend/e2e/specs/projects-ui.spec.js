// 项目工作台的界面细节：返回 / 刷新、上传对话框的校验与取消、摘要卡上传、文件树刷新、
// 爬虫页签跳转与登记、Git 凭据下拉、项目级密钥重新启用与刷新
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { expect, uniqName, expectMessage, stackState } from '../fixtures/index.js'
import { test, makeZip, uploadViaDialog, dialogByTitle, confirmMessageBox } from '../fixtures/projects-helpers.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'

const uploadDialog = (page) => dialogByTitle(page, '上传新版本')
const workspace = async (page, projectId, tab) => {
  await page.goto(`/projects/${projectId}${tab ? `?tab=${tab}` : ''}`)
  await expect(page.locator('.workspace-tabs')).toBeVisible()
}

/** 生成一个不含 crawlo.cfg 的 zip（后端应拒绝） */
function zipWithoutCfg() {
  const dir = fs.mkdtempSync(path.join(stackState().tmp, 'nocfg-'))
  fs.writeFileSync(path.join(dir, 'readme.txt'), 'no crawlo.cfg here\n')
  const out = path.join(dir, 'nocfg.zip')
  execFileSync(process.env.CRAWLOPILOT_PYTHON || 'python3', ['-I', '-c', [
    'import sys, zipfile',
    'with zipfile.ZipFile(sys.argv[2], "w") as z: z.write(sys.argv[1], "readme.txt")'
  ].join('\n'), path.join(dir, 'readme.txt'), out])
  return out
}

test.describe('项目工作台 · 界面细节', () => {
  test('页头：返回按钮回到列表；刷新按钮重新加载（接口发布新版本后页头版本号更新）', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('pref') })
    await page.goto('/projects')
    await page.locator('.el-table__body tr').filter({ hasText: seed.project.name }).first().getByRole('button', { name: '详情' }).click()
    await expect(page.locator('.page-title')).toHaveText(seed.project.name)
    await expect(page.locator('.title-tag', { hasText: '当前版本 #1' })).toBeVisible()

    // 接口上传并发布 #2，界面不会自动知道；点"刷新"后页头与版本页签更新
    const { zip } = makeZip([{ name: 'ok', kind: 'ok' }], { pkg: seed.pkg, tag: 'v2' })
    const rev2 = await api.uploadRevision(seed.project.id, zip, 'v2')
    await api.publish(seed.project.id, rev2.id)
    await expect(page.locator('.title-tag', { hasText: '当前版本 #1' })).toBeVisible()
    await page.locator('.el-page-header').getByRole('button', { name: '刷新' }).click()
    await expect(page.locator('.title-tag', { hasText: '当前版本 #2' })).toBeVisible()
    await page.locator('.el-tabs__item', { hasText: '版本' }).click()
    await expect(page.locator('.rev-seq', { hasText: /^#2$/ })).toBeVisible()

    // 返回：回到项目列表
    await page.locator('.el-page-header__back').click()
    await expect(page).toHaveURL(/\/projects$/)
    await expect(page.getByRole('heading', { name: '项目管理' })).toBeVisible()
  })

  test('上传对话框：非法扩展名 / 超过 100MB 被拒、移除已选文件、取消；缺 crawlo.cfg 的包上传失败', async ({ adminPage: page, api }) => {
    const project = await api.createProject({ name: uniqName('pupl') })
    await workspace(page, project.id, 'revisions')
    await page.locator('.project-revisions-tab').getByRole('button', { name: '上传新版本' }).click()
    const dlg = uploadDialog(page)
    const input = dlg.locator('input[type=file]')
    const submit = dlg.getByRole('button', { name: '上传', exact: true })

    // 非法扩展名：提示并且不进入文件列表
    await input.setInputFiles({ name: 'code.rar', mimeType: 'application/octet-stream', buffer: Buffer.from('x') })
    await expectMessage(page, '仅支持 .zip / .tar / .tar.gz / .tgz / .tar.bz2 格式')
    await expect(dlg.locator('.el-upload-list__item')).toHaveCount(0)
    await expect(submit).toBeDisabled()

    // 超过 100MB：提示并且不进入文件列表
    // 稀疏文件：不实际占用 100MB 磁盘
    const big = path.join(fs.mkdtempSync(path.join(stackState().tmp, 'big-')), 'big.zip')
    fs.closeSync(fs.openSync(big, 'w'))
    fs.truncateSync(big, 100 * 1024 * 1024 + 1)
    await input.setInputFiles(big)
    await expectMessage(page, '文件大小不能超过 100MB')
    await expect(dlg.locator('.el-upload-list__item')).toHaveCount(0)
    await expect(submit).toBeDisabled()

    // 选择合法文件 → 列表出现 → 移除 → 上传按钮重新禁用
    const { zip } = makeZip([{ name: 'ok', kind: 'ok' }])
    await input.setInputFiles(zip)
    const item = dlg.locator('.el-upload-list__item').filter({ hasText: path.basename(zip) })
    await expect(item).toBeVisible()
    await expect(submit).toBeEnabled()
    await item.hover()
    await item.locator('.el-icon--close').click()
    await expect(dlg.locator('.el-upload-list__item')).toHaveCount(0)
    await expect(submit).toBeDisabled()

    // 再选一次后点"取消"：对话框关闭，没有生成版本；重新打开时已清空
    await input.setInputFiles(zip)
    await dlg.getByPlaceholder('可选，如：修复价格解析').fill('取消的上传')
    await dlg.getByRole('button', { name: '取消' }).click()
    await expect(dlg).toBeHidden()
    expect(api.items(await api.get(`/projects/${project.id}/revisions`))).toHaveLength(0)
    await page.locator('.project-revisions-tab').getByRole('button', { name: '上传新版本' }).click()
    await expect(dlg.locator('.el-upload-list__item')).toHaveCount(0)
    await expect(dlg.getByPlaceholder('可选，如：修复价格解析')).toHaveValue('')

    // 缺 crawlo.cfg：前端放行（扩展名合法），后端拒绝并提示；对话框保持打开
    await input.setInputFiles(zipWithoutCfg())
    await submit.click()
    await expect(page.locator('.el-message--error, .el-notification').filter({ hasText: /crawlo\.cfg/ }).first()).toBeVisible()
    await expect(dlg).toBeVisible()
    expect(api.items(await api.get(`/projects/${project.id}/revisions`))).toHaveLength(0)
  })

  test('代码页签：有当前版本时摘要卡"上传新版本"可用；文件树"刷新"重新加载', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('pcode') })
    await workspace(page, seed.project.id, 'code')
    const tab = page.locator('.project-code-tab')
    await expect(tab.getByText('当前版本摘要')).toBeVisible()

    // 文件树刷新：发出树接口请求，树仍然显示
    await expect(tab.locator('.el-tree-node__content', { hasText: 'crawlo.cfg' })).toBeVisible()
    const treeReq = page.waitForResponse((r) => r.url().includes(`/revisions/${seed.revision.id}/`) && r.request().method() === 'GET' && r.status() === 200)
    await tab.locator('.tree-header').getByRole('button', { name: '刷新' }).click()
    await treeReq
    await expect(tab.locator('.el-tree-node__content', { hasText: 'crawlo.cfg' })).toBeVisible()

    // 摘要卡上传新版本
    await tab.locator('.card-actions').getByRole('button', { name: '上传新版本' }).click()
    const { zip } = makeZip([{ name: 'ok', kind: 'ok' }], { pkg: seed.pkg, tag: 'v2' })
    await uploadViaDialog(page, zip, '摘要卡上传')
    const revs = api.items(await api.get(`/projects/${seed.project.id}/revisions`))
    expect(revs.map((r) => r.message)).toContain('摘要卡上传')
  })

  test('爬虫页签：名称链接与"详情"跳转爬虫详情；"登记爬虫"预填当前项目', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('pspd') })
    const spider = seed.spiders.ok
    await workspace(page, seed.project.id, 'spiders')
    const row = page.locator('.project-spiders-tab > .el-card .el-table__body tr').filter({ hasText: `${seed.pkg}.spiders.ok` })
    await row.locator('.el-link', { hasText: 'ok' }).click()
    await expect(page).toHaveURL(new RegExp(`/spiders/${spider.id}$`))
    await expect(page.locator('.spider-title')).toHaveText('ok')
    await page.goBack()
    await row.getByRole('button', { name: '详情' }).click()
    await expect(page).toHaveURL(new RegExp(`/spiders/${spider.id}$`))

    // 登记爬虫：所属项目已预填为当前项目
    await workspace(page, seed.project.id, 'spiders')
    await expect(row).toBeVisible()
    await page.locator('.project-spiders-tab').getByRole('button', { name: '登记爬虫' }).click()
    const dlg = dialogByTitle(page, '登记爬虫')
    await expect(dlg).toBeVisible()
    await expect(dlg.locator('.el-form-item', { hasText: '所属项目' }).locator('.el-select')).toContainText(seed.project.name)
    const name = uniqIdent('manual')
    await dlg.getByPlaceholder('请输入爬虫名称（与代码中 Spider.name 一致）').fill(name)
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '爬虫登记成功')
    await expect(page.locator('.project-spiders-tab > .el-card .el-table__body tr').filter({ hasText: name })).toBeVisible()
    const created = (await api.spiders(seed.project.id)).find((s) => s.name === name)
    expect(created.project_id).toBe(seed.project.id)
  })

  test('设置页签：Git 凭据下拉只列出同团队且 host 匹配的凭据，选择后保存并回显', async ({ adminPage: page, api }) => {
    const teamId = await api.defaultTeamId()
    const project = await api.post('/projects', {
      name: uniqName('pcred'), team_id: teamId, source_type: 'git', git_url: 'https://git.example.invalid/team/repo.git'
    })
    const match = await api.post('/git-credentials', {
      name: uniqName('credok'), scope: 'team', team_id: teamId, host: 'git.example.invalid', auth_type: 'password', username: 'bot', password: 'x'
    })
    const other = await api.post('/git-credentials', {
      name: uniqName('credother'), scope: 'team', team_id: teamId, host: 'other.example.invalid', auth_type: 'password', username: 'bot', password: 'x'
    })
    try {
      await workspace(page, project.id, 'settings')
      const credSelect = page.locator('.el-form-item').filter({ has: page.locator('.el-form-item__label', { hasText: 'Git 凭据' }) }).locator('.el-select')
      await credSelect.click()
      await expect(page.locator('.el-select-dropdown__item:visible', { hasText: match.name })).toBeVisible()
      await expect(page.locator('.el-select-dropdown__item:visible', { hasText: other.name })).toHaveCount(0)
      await page.locator('.el-select-dropdown__item:visible', { hasText: match.name }).click()
      await page.getByRole('button', { name: '保存设置' }).click()
      await expectMessage(page, '设置已保存')
      expect((await api.get(`/projects/${project.id}`)).git_credential_id).toBe(match.id)
      await page.reload()
      await expect(credSelect).toContainText(match.name)
    } finally {
      await api.del(`/projects/${project.id}`).catch(() => {})
      await api.del(`/git-credentials/${match.id}`).catch(() => {})
      await api.del(`/git-credentials/${other.id}`).catch(() => {})
    }
  })

  test('设置页签 · 密钥管理：停用后重新启用；"刷新"显示接口新建的密钥', async ({ adminPage: page, api }) => {
    const seed = await api.seedProject({ name: uniqName('psec'), publish: false })
    const name = `E2E_${uniqIdent('ena').toUpperCase()}`
    await api.post('/secrets', { name, value: 'v1', project_id: seed.project.id, is_active: false })
    await workspace(page, seed.project.id, 'settings')
    const sm = page.locator('.secret-manager')
    const row = sm.locator('.el-table__body tr').filter({ hasText: name })
    await expect(row.locator('td').nth(3)).toHaveText('停用')
    await row.getByRole('button', { name: '启用' }).click()
    await confirmMessageBox(page, '确定')
    await expectMessage(page, '已启用')
    await expect(row.locator('td').nth(3)).toHaveText('启用')
    const list = api.items(await api.get(`/secrets?project_id=${seed.project.id}`))
    expect(list.find((s) => s.name === name).is_active).toBe(true)

    // 刷新：接口新建的密钥在点"刷新"后出现
    const later = `E2E_${uniqIdent('late').toUpperCase()}`
    await api.post('/secrets', { name: later, value: 'v2', project_id: seed.project.id })
    await expect(sm.locator('.el-table__body tr').filter({ hasText: later })).toHaveCount(0)
    await sm.getByRole('button', { name: '刷新' }).click()
    await expect(sm.locator('.el-table__body tr').filter({ hasText: later })).toBeVisible()
  })
})

