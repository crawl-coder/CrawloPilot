// 调度表单对话框（从 Schedules.vue 拆出）：编辑回显与提交载荷
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { h, ref } from 'vue'

vi.mock('@/api/schedule', () => ({ createSchedule: vi.fn(), updateSchedule: vi.fn(), previewSchedule: vi.fn() }))
vi.mock('@/api/revision', () => ({ listRevisions: vi.fn() }))

const scheduleApi = await import('@/api/schedule')
const revisionApi = await import('@/api/revision')
const { default: ScheduleFormDialog } = await import('@/components/schedule/ScheduleFormDialog.vue')

function mountDialog(schedule) {
  const visible = ref(false)
  const onSaved = vi.fn()
  const wrapper = mount({
    setup: () => () => h(ScheduleFormDialog, {
      modelValue: visible.value,
      'onUpdate:modelValue': (v) => { visible.value = v },
      schedule,
      projects: [{ id: 1, name: 'P' }],
      spiders: [{ id: 2, name: 'S', project_id: 1 }],
      servers: [],
      nodes: [],
      onSaved
    })
  }, { attachTo: document.body })
  return { wrapper, visible, onSaved }
}

const clickButton = async (text) => {
  const btn = Array.from(document.body.querySelectorAll('button')).find(b => b.textContent.trim() === text)
  btn.click()
  await flushPromises()
}

describe('components/schedule/ScheduleFormDialog', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    revisionApi.listRevisions.mockResolvedValue({ items: [] })
    scheduleApi.updateSchedule.mockResolvedValue({})
    scheduleApi.createSchedule.mockResolvedValue({})
  })

  it('编辑：按调度回显（标签目标），保存时提交 target.labels 并把清空的参数置 null', async () => {
    const row = {
      id: 8, project_id: 1, spider_id: 2, schedule_type: 'interval', interval_seconds: 7200,
      timezone: 'UTC', target: { labels: { region: 'sh' } }, enabled: true, settings: { LOG_LEVEL: 'INFO' }
    }
    const { wrapper, visible, onSaved } = mountDialog(row)
    visible.value = true
    await flushPromises()
    expect(document.body.textContent).toContain('编辑定时任务')
    expect(revisionApi.listRevisions).toHaveBeenCalledWith(1, { limit: 100 })
    await clickButton('保存')
    expect(scheduleApi.updateSchedule).toHaveBeenCalledTimes(1)
    const [id, payload] = scheduleApi.updateSchedule.mock.calls[0]
    expect(id).toBe(8)
    expect(payload).toMatchObject({
      schedule_type: 'interval',
      interval_seconds: 7200,
      timezone: 'UTC',
      target: { labels: { region: 'sh' } },
      settings: { LOG_LEVEL: 'INFO' },
      spider_args: null,
      env: null
    })
    expect(payload.spider_id).toBeUndefined()
    expect(onSaved).toHaveBeenCalledTimes(1)
    expect(visible.value).toBe(false)
    wrapper.unmount()
  })

  it('新建：未选爬虫时不提交', async () => {
    const { wrapper, visible } = mountDialog(null)
    visible.value = true
    await flushPromises()
    expect(document.body.textContent).toContain('新建定时任务')
    await clickButton('创建')
    expect(scheduleApi.createSchedule).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
