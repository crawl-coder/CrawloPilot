// 关联流程用例（e2e/flows）共用的界面操作
import { expect, expectMessage, chooseOption, uniqName } from './index.js'
import { dialogByTitle, confirmMessageBox, uploadViaDialog } from './projects-helpers.js'

export { dialogByTitle, confirmMessageBox, uploadViaDialog }

/** 任务列表中某运行的行（按 ID 列精确匹配） */
export function taskRow(page, runId) {
  return page.locator('.el-table__body-wrapper .el-table__body tr')
    .filter({ has: page.locator('td').first().filter({ hasText: new RegExp(`^\\s*${runId}\\s*$`) }) })
}

/** 运行详情页头的状态标签 */
export const runHeaderStatus = (page) => page.locator('.el-page-header .el-tag').first()

/** 项目工作台中的版本行（按 #seq） */
export function revisionRow(page, seq) {
  return page.locator('.project-revisions-tab > .el-card .el-table__body tr')
    .filter({ has: page.locator('.rev-seq', { hasText: new RegExp(`^#${seq}$`) }) })
}

/** 项目工作台"爬虫"页签里的爬虫行（按模块路径匹配，避免同名） */
export function projectSpiderRow(page, pkg, spider) {
  return page.locator('.project-spiders-tab > .el-card .el-table__body tr').filter({ hasText: `${pkg}.spiders.${spider}` })
}

export async function openTab(page, name) {
  await page.locator('.el-tabs__item', { hasText: name }).first().click()
  await expect(page.locator('.el-tabs__item.is-active').first()).toHaveText(name)
}

/** 界面创建上传型项目并进入工作台，返回项目名 */
export async function createUploadProjectViaUi(page, name = uniqName('proj')) {
  await page.goto('/projects')
  await page.getByRole('button', { name: '创建项目' }).click()
  const dlg = dialogByTitle(page, '创建项目')
  await dlg.locator('.el-form-item', { hasText: '项目名称' }).locator('input').fill(name)
  await dlg.locator('.el-radio-button', { hasText: '上传代码包' }).click()
  await dlg.getByRole('button', { name: '确定' }).click()
  await expectMessage(page, '创建成功')
  await page.locator('.el-table__body tr').filter({ hasText: name }).first().getByRole('button', { name: '详情' }).click()
  await expect(page.locator('.page-title')).toHaveText(name)
  return name
}

/** 工作台版本页签：上传新版本（对话框）并发布，返回 seq 对应的行 */
export async function uploadAndPublish(page, zip, seq, message) {
  await openTab(page, '版本')
  await page.locator('.project-revisions-tab').getByRole('button', { name: '上传新版本' }).click()
  await uploadViaDialog(page, zip, message)
  const row = revisionRow(page, seq)
  await expect(row).toBeVisible()
  await row.getByRole('button', { name: '发布' }).click()
  await confirmMessageBox(page, '发布')
  await expectMessage(page, '发布成功')
  await expect(page.locator('.title-tag', { hasText: `当前版本 #${seq}` })).toBeVisible()
  return row
}

/** 爬虫详情页点"运行"→ 运行对话框（默认目标）→ 确认，返回新运行 ID（跳转到运行详情） */
export async function runFromSpiderDetail(page, spiderId, { serverName } = {}) {
  await page.goto(`/spiders/${spiderId}`)
  await page.getByRole('button', { name: '运行', exact: true }).click()
  const dlg = page.locator('.el-dialog:visible').filter({ hasText: '运行爬虫 -' })
  await expect(dlg).toBeVisible()
  if (serverName) {
    await expect(dlg.locator('.el-form-item', { hasText: '服务器' }).locator('.el-select').first()).toContainText(serverName)
  }
  await dlg.getByRole('button', { name: '确认运行' }).click()
  await expect(page).toHaveURL(/\/tasks\/\d+/)
  return Number(page.url().match(/\/tasks\/(\d+)/)[1])
}

/** 定时任务页：打开"新建定时任务"并选好项目 / 爬虫 */
export async function openScheduleCreate(page, projectName, spiderName) {
  await page.goto('/schedules')
  await page.getByRole('button', { name: '新建定时任务' }).click()
  const dlg = page.locator('.el-dialog').filter({ hasText: '新建定时任务' })
  await expect(dlg).toBeVisible()
  await chooseOption(page, dlg.locator('.el-form-item').filter({ hasText: '项目' }).first().locator('.el-select'), projectName)
  await chooseOption(page, dlg.locator('.el-form-item')
    .filter({ has: page.locator('.el-form-item__label', { hasText: /^爬虫$/ }) }).locator('.el-select'), spiderName)
  return dlg
}

/** 定时任务列表中某爬虫的行 */
export const scheduleRow = (page, spiderName) =>
  page.locator('.el-table__body-wrapper .el-table__body tr').filter({ hasText: spiderName })

/** 服务器详情页"切换状态" */
export async function switchServerState(page, label) {
  await page.getByRole('button', { name: '切换状态' }).click()
  await page.locator('.el-dropdown-menu__item:visible').filter({ hasText: label }).click()
  await confirmMessageBox(page, '确定')
  await expectMessage(page, `已切换为 ${label}`)
  await expect(page.locator('.el-page-header .el-tag').first()).toHaveText(label)
}
