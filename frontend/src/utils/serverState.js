/**
 * 服务器状态与能力的展示辅助（V3 P2）
 * admin_state 由管理员设置；agent_state 由 Agent v1 心跳推导，两者互不覆盖。
 */
import { parseDate } from '@/utils/format'

export const ADMIN_STATES = [
  { value: 'active', label: '正常', type: 'success', desc: '接受新任务' },
  { value: 'draining', label: '排空中', type: 'warning', desc: '不再领取新任务，运行中的继续' },
  { value: 'maintenance', label: '维护', type: 'warning', desc: '不再领取新任务（维护窗口）' },
  { value: 'disabled', label: '停用', type: 'danger', desc: '吊销 Agent 令牌，需重新注册' }
]

const AGENT_STATES = {
  never_enrolled: { label: '未安装', type: 'info' },
  online: { label: '在线', type: 'success' },
  offline: { label: '离线', type: 'danger' },
  incompatible: { label: '版本过低', type: 'warning' },
  upgrading: { label: '升级中', type: 'warning' }
}

export function adminStateMeta(state) {
  return ADMIN_STATES.find((s) => s.value === state) || { value: state, label: state || '-', type: 'info' }
}

export function agentStateMeta(state) {
  return AGENT_STATES[state] || { label: state || '-', type: 'info' }
}

export const JOB_TYPES = { install: '安装', upgrade: '升级', diagnose: '诊断' }
export const JOB_STATUS = {
  pending: { label: '排队', type: 'info' },
  running: { label: '进行中', type: 'warning' },
  succeeded: { label: '成功', type: 'success' },
  failed: { label: '失败', type: 'danger' }
}

/** 能力摘要：venv / docker / 浏览器 / Python 版本 */
export function capabilityTags(server) {
  const caps = server?.agent?.capabilities || {}
  const tags = []
  const runtimes = caps.runtimes || []
  if (runtimes.includes('venv')) tags.push({ label: 'venv', type: 'success' })
  if (runtimes.includes('docker') || caps.docker_version) {
    tags.push({ label: caps.docker_version ? `Docker ${caps.docker_version}` : 'Docker', type: 'primary' })
  } else if (caps.legacy_docker || server?.legacy?.docker_flag) {
    tags.push({ label: '可能有 Docker', type: 'info' })
  }
  const browsers = caps.browsers || []
  if (Array.isArray(browsers) && browsers.length) tags.push({ label: `浏览器 ${browsers.length}`, type: 'warning' })
  const pythons = caps.pythons || []
  if (Array.isArray(pythons) && pythons.length) tags.push({ label: `Py ${pythons.join('/')}`, type: 'info' })
  return tags
}

export function formatBytes(bytes) {
  if (!bytes) return '-'
  const gb = bytes / 1024 ** 3
  return gb >= 1 ? `${gb.toFixed(1)}G` : `${Math.round(bytes / 1024 ** 2)}M`
}

export function relativeTime(value) {
  const t = parseDate(value)
  if (!t || isNaN(t.getTime())) return '-'
  const diff = Math.floor((Date.now() - t.getTime()) / 1000)
  if (diff < 60) return `${Math.max(diff, 0)} 秒前`
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
  return t.toLocaleString('zh-CN')
}

/** 资源快照里的使用率（Agent 上报字段名以协议为准，缺省返回 null） */
export function usage(server) {
  const r = server?.agent?.resources || {}
  const pick = (...keys) => {
    for (const k of keys) if (typeof r[k] === 'number') return Math.round(r[k])
    return null
  }
  return {
    cpu: pick('cpu_percent', 'cpu_usage'),
    mem: pick('memory_percent', 'mem_percent', 'memory_usage'),
    disk: pick('disk_percent', 'disk_usage')
  }
}

/** 标签对象 → 键值行；键值行 → 对象（空键忽略） */
export function toRows(obj) {
  return Object.entries(obj || {}).map(([key, value]) => ({ key, value: value == null ? '' : String(value) }))
}

export function toObject(rows) {
  const out = {}
  for (const r of rows || []) {
    const k = (r.key || '').trim()
    if (k) out[k] = r.value ?? ''
  }
  return out
}
