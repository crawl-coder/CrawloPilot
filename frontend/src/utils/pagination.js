/**
 * 分页拉全量（下拉框选项用）
 * 后端列表接口 limit 上限为 200（core/pagination.clamp_pagination），传 limit=1000 会被截到 200。
 * 这里按 200 一页翻页，直到取满 total 或某页不足一页；maxPages 防止异常数据无限翻页。
 */
export const MAX_PAGE_SIZE = 200

export async function fetchAllPages(fetcher, params = {}, { pageSize = MAX_PAGE_SIZE, maxPages = 50 } = {}) {
  const items = []
  let total = null
  for (let page = 0; page < maxPages; page++) {
    const res = await fetcher({ ...params, skip: page * pageSize, limit: pageSize })
    const batch = Array.isArray(res) ? res : (res?.items || [])
    items.push(...batch)
    if (Array.isArray(res)) break // 不分页的接口：一次返回全部
    if (typeof res?.total === 'number') total = res.total
    if (batch.length < pageSize || (total !== null && items.length >= total)) break
  }
  return { items, total: total ?? items.length }
}
