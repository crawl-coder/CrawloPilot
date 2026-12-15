import { describe, it, expect, vi, afterEach } from 'vitest'
import {
  getStatusType, getStatusText, parseDate, formatTime, formatDate, formatRelativeTime, getSpiderTypeColor
} from '@/utils/format'

describe('utils/format', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('getStatusType：已知状态映射，未知回退 info', () => {
    expect(getStatusType('success')).toBe('success')
    expect(getStatusType('failed')).toBe('danger')
    expect(getStatusType('running')).toBe('warning')
    expect(getStatusType('online')).toBe('success')
    expect(getStatusType('whatever')).toBe('info')
    expect(getStatusType(undefined)).toBe('info')
  })

  it('getStatusText：已知状态中文，未知原样，空值为 -', () => {
    expect(getStatusText('pending')).toBe('待执行')
    expect(getStatusText('lost')).toBe('失联')
    expect(getStatusText('custom_state')).toBe('custom_state')
    expect(getStatusText('')).toBe('-')
    expect(getStatusText(null)).toBe('-')
  })

  it('parseDate：无时区按北京时间（+08:00），带时区直接解析', () => {
    expect(parseDate(null)).toBe(null)
    expect(parseDate('')).toBe(null)
    expect(parseDate('2026-08-10T22:01:58').toISOString()).toBe('2026-08-10T14:01:58.000Z')
    // 空格分隔也支持
    expect(parseDate('2026-08-10 22:01:58').toISOString()).toBe('2026-08-10T14:01:58.000Z')
    expect(parseDate('2026-08-10T22:01:58Z').toISOString()).toBe('2026-08-10T22:01:58.000Z')
    expect(parseDate('2026-08-10T22:01:58+00:00').toISOString()).toBe('2026-08-10T22:01:58.000Z')
  })

  it('formatTime / formatDate：非法或空值显示 -，合法值按 zh-CN 本地化', () => {
    expect(formatTime(null)).toBe('-')
    expect(formatTime('not-a-date')).toBe('-')
    expect(formatDate(undefined)).toBe('-')
    const d = parseDate('2026-08-10T22:01:58')
    expect(formatTime('2026-08-10T22:01:58')).toBe(d.toLocaleString('zh-CN'))
    expect(formatDate('2026-08-10T22:01:58')).toBe(d.toLocaleString('zh-CN'))
  })

  it('formatRelativeTime：刚刚 / 分钟 / 小时 / 天，超过 30 天显示完整时间', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-08-10T12:00:00Z'))
    expect(formatRelativeTime('2026-08-10T11:59:30Z')).toBe('刚刚')
    expect(formatRelativeTime('2026-08-10T11:55:00Z')).toBe('5分钟前')
    expect(formatRelativeTime('2026-08-10T09:00:00Z')).toBe('3小时前')
    expect(formatRelativeTime('2026-08-08T12:00:00Z')).toBe('2天前')
    expect(formatRelativeTime('2026-06-01T12:00:00Z')).toBe(formatTime('2026-06-01T12:00:00Z'))
    expect(formatRelativeTime(null)).toBe('-')
  })

  it('getSpiderTypeColor：已知类型对应色值，未知回退灰色', () => {
    expect(getSpiderTypeColor('crawlo')).toBe('#722ED1')
    expect(getSpiderTypeColor('scrapy')).toBe('#FA8C16')
    expect(getSpiderTypeColor('unknown')).toBe('#8C8C8C')
  })
})
