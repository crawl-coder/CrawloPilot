// 项目 / 爬虫 / 仪表盘 spec 共用的辅助函数
import crypto from 'node:crypto'
import { expect, stackState } from './index.js'
import { buildCrawloProject } from './crawlo-project.js'

export { test } from './index.js'

/** 生成项目压缩包（包名随机，或沿用 pkg 以生成同一项目的新版本） */
export function makeZip(spiders, { pkg, tag } = {}) {
  const name = pkg || `e2e_${crypto.randomBytes(3).toString('hex')}`
  return { pkg: name, zip: buildCrawloProject({ pkg: name, spiders, demoUrl: stackState().demoUrl, tag }) }
}

/** 在打开的"上传新版本"对话框里选择文件、填说明并上传 */
export async function uploadViaDialog(page, zipPath, message) {
  const dlg = page.locator('.el-dialog').filter({ has: page.locator('.el-dialog__title', { hasText: '上传新版本' }) })
  await expect(dlg).toBeVisible()
  await dlg.locator('input[type=file]').setInputFiles(zipPath)
  if (message) await dlg.getByPlaceholder('可选，如：修复价格解析').fill(message)
  await dlg.getByRole('button', { name: '上传', exact: true }).click()
  await expect(page.locator('.el-message').filter({ hasText: '上传成功' }).first()).toBeVisible()
  await expect(dlg).toBeHidden()
}

/** 可见对话框（按标题） */
export function dialogByTitle(page, title) {
  return page.locator('.el-dialog:visible').filter({ has: page.locator('.el-dialog__title', { hasText: title }) })
}

/** 当前可见的确认框点确认按钮 */
export async function confirmMessageBox(page, buttonName) {
  const box = page.locator('.el-message-box:visible')
  await expect(box).toBeVisible()
  await box.getByRole('button', { name: buttonName }).click()
}
