// 流程 5（版本发布与回滚）：上传 v1 → 运行 → 上传 v2（删掉一个爬虫、新增一个）→ 发布 → 爬虫列表变化 / 旧爬虫 missing
// → 回滚到 v1 → 恢复（旧爬虫可再运行，新爬虫 missing）
import { test, expect, expectMessage } from '../fixtures/index.js'
import { makeZip } from '../fixtures/projects-helpers.js'
import { uniqIdent } from '../fixtures/admin-helpers.js'
import {
  createUploadProjectViaUi, uploadAndPublish, openTab, projectSpiderRow, revisionRow, confirmMessageBox,
  runFromSpiderDetail, runHeaderStatus
} from '../fixtures/flow-helpers.js'

test('版本发布与回滚：v1 → 运行 → v2 发布（missing）→ 回滚 v1 → 恢复', async ({ adminPage: page, api }) => {
  test.setTimeout(180_000)
  const keep = uniqIdent('keep')
  const old = uniqIdent('old')
  const added = uniqIdent('new')
  const projectName = await createUploadProjectViaUi(page)
  const projectId = Number(page.url().match(/\/projects\/(\d+)/)[1])

  // v1：keep + old
  const { pkg, zip: zip1 } = makeZip([{ name: keep, kind: 'ok' }, { name: old, kind: 'ok' }])
  await uploadAndPublish(page, zip1, 1, 'v1')
  const spiders1 = await api.spiders(projectId)
  const oldSpider = spiders1.find((s) => s.name === old)

  // 运行 v1 的 old
  const run1 = await runFromSpiderDetail(page, oldSpider.id)
  await expect(runHeaderStatus(page)).toHaveText('成功', { timeout: 90_000 })
  expect((await api.get(`/runs/${run1}`)).revision.seq).toBe(1)

  // v2：keep + added（old 被删除）
  await page.goto(`/projects/${projectId}`)
  const { zip: zip2 } = makeZip([{ name: keep, kind: 'ok' }, { name: added, kind: 'ok' }], { pkg, tag: 'v2' })
  await uploadAndPublish(page, zip2, 2, 'v2')
  await openTab(page, '爬虫')
  await expect(projectSpiderRow(page, pkg, added)).toBeVisible()
  await expect(projectSpiderRow(page, pkg, old).getByText('版本中已不存在')).toBeVisible()
  await expect(projectSpiderRow(page, pkg, keep).getByText('版本中已不存在')).toHaveCount(0)

  // 爬虫管理列表 / 详情：old 显示 missing，不能运行
  await page.goto(`/spiders/${oldSpider.id}`)
  await expect(page.getByText('该爬虫在当前版本中已不存在（missing），无法运行')).toBeVisible()
  const blocked = await api.raw('POST', '/runs', { spider_id: oldSpider.id, target: { any: true } })
  expect(blocked.status).toBeGreaterThanOrEqual(400)
  // 历史运行仍可查看
  await page.goto(`/tasks/${run1}`)
  await expect(runHeaderStatus(page)).toHaveText('成功')

  // 回滚到 v1
  await page.goto(`/projects/${projectId}?tab=revisions`)
  await revisionRow(page, 1).getByRole('button', { name: '回滚到此版本' }).click()
  await confirmMessageBox(page, '回滚到该版本')
  await expectMessage(page, '回滚成功')
  await expect(page.locator('.title-tag', { hasText: '当前版本 #1' })).toBeVisible()
  await openTab(page, '爬虫')
  await expect(projectSpiderRow(page, pkg, old).getByText('版本中已不存在')).toHaveCount(0)
  await expect(projectSpiderRow(page, pkg, added).getByText('版本中已不存在')).toBeVisible()

  // old 恢复后可以再次运行（使用 v1 代码）
  const run2 = await runFromSpiderDetail(page, oldSpider.id)
  await expect(runHeaderStatus(page)).toHaveText('成功', { timeout: 90_000 })
  expect((await api.get(`/runs/${run2}`)).revision.seq).toBe(1)
  expect((await api.get('/projects?limit=200')).items.find((p) => p.name === projectName).current_revision_id)
    .toBe((await api.get(`/runs/${run2}`)).revision_id)
})
