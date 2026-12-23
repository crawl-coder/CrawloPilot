// Git 型项目（本地 HTTPS Git 服务器 + 自签证书，后端只通过 GIT_SSL_CAINFO 信任它）：
// 建 Git 项目 → 从 Git 同步（作业对话框）→ 版本（带 commit）→ 发布 → 爬虫出现 → 运行用的是该提交的代码
// → 开启自动同步 → 推送新提交 → 后台自动同步生成新版本 → 同步作业记录
import { expect, expectMessage, uniqName, poll } from '../fixtures/index.js'
import { test } from '../fixtures/admin-helpers.js'
import { createGitRepo } from '../fixtures/git-helpers.js'
import { dialogByTitle, openTab, revisionRow, confirmMessageBox } from '../fixtures/flow-helpers.js'

test('Git 项目：创建 → 同步 → 版本 → 发布 → 运行 → 自动同步检测新提交', async ({ adminPage: page, api, stack }) => {
  test.skip(!stack.git, '本机没有 openssl：未启动 HTTPS Git 服务器')
  test.setTimeout(240_000)
  const repo = createGitRepo('proj')
  const sha1 = repo.commit([{ name: 'gtag', kind: 'tagged' }], 'g1', 'first commit')
  const name = uniqName('gitp')
  let projectId

  try {
    // 1. 界面创建 Git 型项目
    await page.goto('/projects')
    await page.getByRole('button', { name: '创建项目' }).click()
    const dlg = dialogByTitle(page, '创建项目')
    await dlg.locator('.el-form-item', { hasText: '项目名称' }).locator('input').fill(name)
    await expect(dlg.locator('.el-radio-button.is-active')).toHaveText('Git 仓库')
    await dlg.getByPlaceholder('https://github.com/user/repo.git 或 git@github.com:user/repo.git').fill(repo.url)
    await dlg.getByRole('button', { name: '确定' }).click()
    await expectMessage(page, '创建成功')
    const listRow = page.locator('.el-table__body tr').filter({ hasText: name }).first()
    await expect(listRow).toContainText('Git')
    await listRow.getByRole('button', { name: '详情' }).click()
    await expect(page.locator('.page-title')).toHaveText(name)
    projectId = Number(page.url().match(/\/projects\/(\d+)/)[1])

    // 2. 代码页签：还没有版本 → 从 Git 同步 → 作业对话框显示成功
    await openTab(page, '代码')
    await expect(page.getByText('还没有当前版本')).toBeVisible()
    await page.locator('.el-tabs__content').getByRole('button', { name: '从 Git 同步' }).first().click()
    const jobDlg = page.locator('.el-dialog:visible').filter({ hasText: 'Git 同步作业' })
    await expect(jobDlg).toBeVisible()
    await expect(jobDlg.locator('.job-head .el-tag')).toHaveText('成功', { timeout: 60_000 })
    await expect(jobDlg.locator('.job-log')).not.toHaveText('（暂无日志）')
    await jobDlg.locator('.el-dialog__footer').getByRole('button', { name: '关闭' }).click()

    // 3. 版本页签：#1 带提交号 → 发布
    await openTab(page, '版本')
    const row1 = revisionRow(page, 1)
    await expect(row1).toBeVisible()
    await expect(row1).toContainText(sha1.slice(0, 7))
    await row1.getByRole('button', { name: '发布' }).click()
    await confirmMessageBox(page, '发布')
    await expectMessage(page, '发布成功')
    await expect(page.locator('.title-tag', { hasText: '当前版本 #1' })).toBeVisible()

    // 4. 爬虫出现；运行使用的就是该提交的代码
    const spider = await poll(async () => (await api.spiders(projectId)).find((s) => s.name === 'gtag'), { what: 'Git 项目爬虫发现' })
    await openTab(page, '爬虫')
    await expect(page.locator('.project-spiders-tab')).toContainText('gtag')
    const run = await api.startRun(spider.id)
    const done = await api.waitRun(run.id)
    expect(done.status).toBe('success')
    expect(done.revision.git_commit).toBe(sha1)
    expect(done.revision.source).toBe('git')
    const logs = await api.get(`/runs/${run.id}/logs?q=E2E_CODE_TAG&limit=100`)
    expect(logs.lines.map((l) => l.text).join('\n')).toContain('E2E_CODE_TAG=g1')

    // 5. 设置页签开启自动同步 → 推送新提交 → 后台自动生成 #2（commit 为新提交）
    await openTab(page, '设置')
    const autoSync = page.locator('.el-form-item').filter({ hasText: '自动同步' }).locator('.el-switch')
    await autoSync.click()
    await page.getByRole('button', { name: '保存设置' }).click()
    await expectMessage(page, '设置已保存')
    expect((await api.get(`/projects/${projectId}`)).auto_sync).toBe(true)

    const sha2 = repo.commit([{ name: 'gtag', kind: 'tagged' }, { name: 'gnew', kind: 'ok' }], 'g2', 'second commit')
    const rev2 = await poll(async () => {
      const revs = api.items(await api.get(`/projects/${projectId}/revisions`))
      return revs.find((r) => r.git_commit === sha2)
    }, { timeout: 90_000, interval: 2000, what: '自动同步生成新版本' })
    expect(rev2.seq).toBe(2)
    // 没有新提交时不会重复生成版本
    await new Promise((r) => setTimeout(r, 8000))
    expect(api.items(await api.get(`/projects/${projectId}/revisions`)).length).toBe(2)

    await openTab(page, '版本')
    await page.locator('.project-revisions-tab').getByRole('button', { name: '刷新' }).first().click()
    await expect(revisionRow(page, 2)).toContainText(sha2.slice(0, 7))
    // 自动同步只生成版本，不自动发布：当前版本仍是 #1
    await expect(page.locator('.title-tag', { hasText: '当前版本 #1' })).toBeVisible()

    // 6. 同步作业记录：至少有手动同步与自动同步两条成功作业，可查看日志
    await openTab(page, '代码')
    await page.getByRole('button', { name: '查看同步作业记录' }).click()
    const jobs = page.locator('.el-dialog:visible').filter({ hasText: '同步作业记录' })
    await expect(jobs.locator('.el-table__body tr')).not.toHaveCount(0)
    await expect(jobs.locator('.el-table__body tr').filter({ hasText: '成功' }).first()).toBeVisible()
    await jobs.locator('.el-table__body tr').first().getByRole('button', { name: '查看日志' }).click()
    await expect(page.locator('.el-dialog:visible').filter({ hasText: 'Git 同步作业 #' })).toBeVisible()
  } finally {
    if (projectId) await api.put(`/projects/${projectId}`, { auto_sync: false }).catch(() => {})
  }
})
