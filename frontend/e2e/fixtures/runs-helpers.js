// 任务 / 定时任务 / 服务器 / 死信 spec 共用的辅助函数

export { test } from './index.js'

const FINAL = ['success', 'failed', 'cancelled', 'lost', 'timeout']

/** 测试结束时停止仍在运行的任务，避免占用 Agent 槽位 */
export async function stopIfActive(api, runId) {
  try {
    const r = await api.get(`/runs/${runId}`)
    if (!FINAL.includes(r.status)) await api.post(`/runs/${runId}/stop`, {})
  } catch { /* 已删除或已结束 */ }
}

/** 当前可见的 el-select 下拉里按文字点选项 */
export async function pickOption(page, text) {
  const opt = page.locator('.el-select-dropdown__item:visible').filter({ hasText: text }).first()
  await opt.click()
}
