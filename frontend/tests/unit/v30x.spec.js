// 3.0.x：模板来源的版本标签
import { describe, expect, it } from 'vitest'
import { sourceLabel } from '@/components/project/projectHelpers'

describe('v30x 版本来源标签', () => {
  it('template → 模板，其余不变', () => {
    expect(sourceLabel('template')).toBe('模板')
    expect(sourceLabel('upload')).toBe('上传')
    expect(sourceLabel('git')).toBe('Git')
    expect(sourceLabel(undefined)).toBe('-')
  })
})
