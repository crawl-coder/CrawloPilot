import { describe, it, expect } from 'vitest'
import { revisionRefLabel } from '@/components/project/projectHelpers'

describe('projectHelpers.revisionRefLabel', () => {
  const revisions = [{ id: 39, seq: 1 }, { id: 42, seq: 2 }]

  it('版本事件里的版本 ID 显示为版本序号（与版本列表一致）', () => {
    expect(revisionRefLabel(39, revisions)).toBe('#1')
    expect(revisionRefLabel('42', revisions)).toBe('#2')
  })

  it('不在已加载列表里的版本显示 ID，不冒充序号', () => {
    expect(revisionRefLabel(7, revisions)).toBe('ID 7')
    expect(revisionRefLabel(7)).toBe('ID 7')
  })

  it('空值显示 -', () => {
    expect(revisionRefLabel(null, revisions)).toBe('-')
    expect(revisionRefLabel(undefined, revisions)).toBe('-')
  })
})
