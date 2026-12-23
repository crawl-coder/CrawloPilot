// 告警 / 用户 / 团队等栏目用例的辅助函数（数据准备与外部观察；被测功能本身仍走界面）
import { execFileSync } from 'node:child_process'
import crypto from 'node:crypto'
import path from 'node:path'
import { expect, poll, stackState } from './index.js'

export { test } from './index.js'

/** mock webhook 上某个路径收到的请求 */
export async function webhookRequests(urlPath) {
  const { webhookUrl } = stackState()
  const res = await fetch(`${webhookUrl}/_requests?path=${encodeURIComponent(urlPath)}`)
  return res.json()
}

/** 等待 mock webhook 的某个路径收到满足条件的请求 */
export async function waitWebhook(urlPath, predicate = () => true, timeout = 60_000) {
  return poll(async () => (await webhookRequests(urlPath)).find(predicate), {
    timeout, interval: 1000, what: `mock webhook ${urlPath} 收到请求`
  })
}

/** 唯一的 webhook 路径与完整地址 */
export function uniqWebhook(label = 'hook') {
  const p = `/${label}-${crypto.randomBytes(4).toString('hex')}`
  return { path: p, url: `${stackState().webhookUrl}${p}` }
}

/** Python 标识符安全的唯一名称（爬虫名 / 用户名） */
export function uniqIdent(label = 'x') {
  return `e2e_${label}_${crypto.randomBytes(3).toString('hex')}`
}

/**
 * 把用户改成"待审批"（pending）。开放注册关闭时没有接口能产生 pending 账号（匿名注册 403，
 * 管理员调用 /auth/register 直接是 active，PUT /users 不接受 pending），这里直接改 E2E 栈的 SQLite 库。
 */
export function markUserPending(userId) {
  const st = stackState()
  const db = path.join(st.tmp, 'crawlopilot.db')
  const python = process.env.CRAWLOPILOT_PYTHON || 'python3'
  execFileSync(python, ['-I', '-c', [
    'import sqlite3, sys',
    'c = sqlite3.connect(sys.argv[1], timeout=30)',
    'c.execute("update user set status = \'pending\' where id = ?", (int(sys.argv[2]),))',
    'c.commit()'
  ].join('\n'), db, String(userId)])
}

/** 在 el-table 里等到包含文字的行出现 */
export async function expectRow(scope, text) {
  const row = scope.locator('.el-table__body tr').filter({ hasText: text }).first()
  await expect(row).toBeVisible()
  return row
}

/**
 * 选择 el-select 选项（只匹配当前可见的选项：同页多个下拉的隐藏选项仍在 DOM 中，
 * index.js 的 chooseOption 可能先命中正在淡出的旧下拉）；filterText 不为空时先在输入框里过滤
 */
export async function pickOption(page, selectLocator, optionText, filterText) {
  // 列表刷新会重建行内的下拉（已打开的下拉随之消失）：失败时重新打开再选
  await expect(async () => {
    await selectLocator.click({ timeout: 3000 })
    if (filterText) await selectLocator.locator('input').fill(filterText, { timeout: 3000 })
    await page.locator('.el-select-dropdown__item:visible').filter({ hasText: optionText }).first().click({ timeout: 3000 })
  }).toPass({ timeout: 20_000 })
}

/**
 * 直接在 E2E 栈的 SQLite 库上执行一条写语句（仅用于接口无法构造的前置数据，
 * 例如把调度的创建时间回拨到统计窗口之前）。params 为位置参数数组。
 */
export function sqliteExec(sql, params = []) {
  const st = stackState()
  const db = path.join(st.tmp, 'crawlopilot.db')
  const python = process.env.CRAWLOPILOT_PYTHON || st.python || 'python3'
  execFileSync(python, ['-I', '-c', [
    'import json, sqlite3, sys',
    'c = sqlite3.connect(sys.argv[1], timeout=30)',
    'c.execute(sys.argv[2], json.loads(sys.argv[3]))',
    'c.commit()'
  ].join('\n'), db, sql, JSON.stringify(params)])
}

