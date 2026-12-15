/**
 * 调度表单共用逻辑（views/Schedules.vue 的调度对话框与 components/SpiderFormDialog.vue 的调度区）
 */
import { toObject } from '@/utils/serverState'

export const SCHEDULE_TIMEZONES = [
  'Asia/Shanghai', 'UTC', 'Asia/Tokyo', 'Asia/Singapore',
  'Europe/London', 'Europe/Berlin', 'America/New_York', 'America/Los_Angeles'
]

/**
 * 从已有调度推断"运行目标"类型：server / labels / any / legacy
 * 既没有 target 也没有 node_id 的旧调度按 fallback 处理（两个表单历史上取值不同，调用方显式传入）
 */
export function scheduleTargetKind(sched, fallback = 'any') {
  const target = sched?.target || null
  if (target?.server_id != null) return 'server'
  if (target?.labels && Object.keys(target.labels).length) return 'labels'
  if (target?.any) return 'any'
  if (sched?.node_id != null) return 'legacy'
  return fallback
}

/**
 * 按运行目标类型生成请求字段：target 优先（服务器 / 标签 / 任意），旧节点走 node_id。
 * 校验失败时抛出 Error（message 为提示文案）
 */
export function buildScheduleTarget(kind, { serverId, labels, nodeId } = {}, messages = {}) {
  if (kind === 'server') {
    if (!serverId) throw new Error(messages.server || '请选择服务器')
    return { target: { server_id: serverId } }
  }
  if (kind === 'labels') {
    const obj = toObject(labels || [])
    if (!Object.keys(obj).length) throw new Error(messages.labels || '请至少填写一个标签')
    return { target: { labels: obj } }
  }
  if (kind === 'any') return { target: { any: true } }
  return { target: null, node_id: nodeId || null }
}

/** 触发器字段：cron_expr / interval_seconds / run_at（ISO，UTC） */
export function buildTriggerPayload(type, { cronExpr, intervalMinutes, runAt } = {}) {
  if (type === 'cron') return { cron_expr: cronExpr }
  if (type === 'interval') return { interval_seconds: Math.round(intervalMinutes * 60) }
  if (type === 'once') return { run_at: runAt ? new Date(runAt).toISOString() : null }
  return {}
}
