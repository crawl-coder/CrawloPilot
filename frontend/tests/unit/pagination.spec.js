import { describe, it, expect, vi } from 'vitest'
import { fetchAllPages, MAX_PAGE_SIZE } from '@/utils/pagination'

// 生成一个按 skip / limit 切片的分页接口
const pagedFetcher = (all, { withTotal = true } = {}) => vi.fn(async ({ skip, limit }) => {
  const items = all.slice(skip, skip + limit)
  return withTotal ? { items, total: all.length } : { items }
})

const range = (n) => Array.from({ length: n }, (_, i) => ({ id: i + 1 }))

describe('utils/pagination fetchAllPages', () => {
  it('多页拼接，参数透传并按页递增 skip', async () => {
    const all = range(5)
    const fetcher = pagedFetcher(all)
    const res = await fetchAllPages(fetcher, { project_id: 7 }, { pageSize: 2 })
    expect(res.items).toEqual(all)
    expect(res.total).toBe(5)
    expect(fetcher.mock.calls.map(c => c[0])).toEqual([
      { project_id: 7, skip: 0, limit: 2 },
      { project_id: 7, skip: 2, limit: 2 },
      { project_id: 7, skip: 4, limit: 2 }
    ])
  })

  it('取满 total 即停止（最后一页恰好满页时不多请求）', async () => {
    const fetcher = pagedFetcher(range(4))
    const res = await fetchAllPages(fetcher, {}, { pageSize: 2 })
    expect(res.items).toHaveLength(4)
    expect(fetcher).toHaveBeenCalledTimes(2)
  })

  it('total 缺失：按"某页不足一页"停止，total 回退为条数', async () => {
    const fetcher = pagedFetcher(range(5), { withTotal: false })
    const res = await fetchAllPages(fetcher, {}, { pageSize: 2 })
    expect(res.items).toHaveLength(5)
    expect(res.total).toBe(5)
    expect(fetcher).toHaveBeenCalledTimes(3)
  })

  it('maxPages 上限：异常数据不会无限翻页', async () => {
    // 每页都返回满页且没有 total
    const fetcher = vi.fn(async ({ limit }) => ({ items: range(limit) }))
    const res = await fetchAllPages(fetcher, {}, { pageSize: 3, maxPages: 4 })
    expect(fetcher).toHaveBeenCalledTimes(4)
    expect(res.items).toHaveLength(12)
    expect(res.total).toBe(12)
  })

  it('不分页的接口（直接返回数组）只请求一次', async () => {
    const fetcher = vi.fn(async () => range(3))
    const res = await fetchAllPages(fetcher)
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(fetcher.mock.calls[0][0]).toEqual({ skip: 0, limit: MAX_PAGE_SIZE })
    expect(res).toEqual({ items: range(3), total: 3 })
  })

  it('空结果', async () => {
    const res = await fetchAllPages(pagedFetcher([]))
    expect(res).toEqual({ items: [], total: 0 })
  })
})
