// 流程 14（服务器排空）：本机服务器上有运行中的任务 → 切换为"排空中" → 运行中的任务继续跑完（成功），
// 新任务（任意服务器）排队不派发 → 恢复为正常后派发成功。会短暂改变共享的本机服务器状态，结束时恢复为 active。
import { test, expect, poll, sleep, uniqName } from '../fixtures/index.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'
import { switchServerState, runHeaderStatus } from '../fixtures/flow-helpers.js'
import { stopIfActive } from '../fixtures/runs-helpers.js'

test('服务器排空：运行中的任务继续完成、新任务不派发 → 恢复后派发', async ({ adminPage: page, api, stack }) => {
  test.setTimeout(240_000)
  const slow = uniqIdent('drs')
  const quick = uniqIdent('drq')
  const seed = await api.seedProject({ name: uniqName('flow-drain'), spiders: [{ name: slow, kind: 'pausable' }, { name: quick, kind: 'ok' }] })
  const running = await api.startRun(seed.spiders[slow].id)
  let queued
  try {
    await api.waitRun(running.id, ['running'], 60_000)

    // 1. 服务器详情 → 排空中；"运行中任务"卡片里能看到这条运行
    await page.goto(`/servers/${stack.serverId}`)
    await switchServerState(page, '排空中')
    expect((await api.get(`/servers/${stack.serverId}`)).admin_state).toBe('draining')
    await expect(page.locator('.el-card').filter({ hasText: '运行中' }).first()).toContainText(String(running.id))

    // 2. 新任务：指定该服务器被拒绝；任意服务器则排队不被领取
    expect((await api.raw('POST', '/runs', { spider_id: seed.spiders[quick].id, target: { server_id: stack.serverId } })).status).toBe(409)
    queued = await api.post('/runs', { spider_id: seed.spiders[quick].id, target: { any: true } })
    await sleep(8000)
    const q = await api.get(`/runs/${queued.id}`)
    expect(q.status).toBe('pending')
    expect(q.claimed_at).toBeNull()

    // 3. 运行中的任务不受影响，继续跑完全部页面
    const done = await api.waitRun(running.id, ['success', 'failed', 'cancelled', 'lost'], 120_000)
    expect(done.status).toBe('success')
    expect(done.items).toBe(12)
    expect((await api.get(`/runs/${queued.id}`)).status).toBe('pending')
    await page.goto(`/tasks/${running.id}`)
    await expect(runHeaderStatus(page)).toHaveText('成功')

    // 4. 恢复为正常 → 排队的新任务被派发并成功
    await page.goto(`/servers/${stack.serverId}`)
    await switchServerState(page, '正常')
    const d2 = await api.waitRun(queued.id)
    expect(d2.status).toBe('success')
    expect(d2.server_id).toBe(stack.serverId)
  } finally {
    await stopIfActive(api, running.id)
    if (queued) await stopIfActive(api, queued.id)
    const s = await api.get(`/servers/${stack.serverId}`)
    if (s.admin_state !== 'active') await api.patch(`/servers/${stack.serverId}/admin`, { admin_state: 'active' })
    await poll(async () => (await api.get(`/servers/${stack.serverId}`)).admin_state === 'active', { what: '恢复 active' })
  }
})
