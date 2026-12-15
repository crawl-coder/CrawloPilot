/**
 * 运行（run）相关的展示工具：终态、触发方式、数字 / 字节 / 时长格式化
 */

export const TERMINAL_STATUSES = ['success', 'failed', 'cancelled', 'timeout', 'lost']

export function isTerminal(status) {
  return TERMINAL_STATUSES.includes(status)
}

export const TRIGGER_MAP = {
  manual: '手动',
  schedule: '调度',
  api: 'API',
  retry: '重试',
  resume: '续跑'
}

export function triggerText(trigger) {
  return TRIGGER_MAP[trigger] || trigger || '-'
}

export const LOG_LEVELS = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']

export function levelRank(level) {
  const lv = String(level || '').toUpperCase()
  const idx = LOG_LEVELS.indexOf(lv === 'WARN' ? 'WARNING' : lv)
  return idx
}

export function isNil(v) {
  return v === null || v === undefined || v === ''
}

export function fmtNum(v, digits = 2) {
  if (isNil(v)) return '-'
  const n = Number(v)
  if (Number.isNaN(n)) return String(v)
  if (Number.isInteger(n)) return n.toLocaleString()
  return n.toLocaleString(undefined, { maximumFractionDigits: digits })
}

export function fmtBytes(v) {
  if (isNil(v)) return '-'
  let n = Number(v)
  if (Number.isNaN(n)) return String(v)
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024
    i += 1
  }
  return `${i === 0 ? n : n.toFixed(1)} ${units[i]}`
}

/** 秒数 → 1h 2m 3s / 12.3s */
export function fmtSeconds(v) {
  if (isNil(v)) return '-'
  const s = Number(v)
  if (Number.isNaN(s)) return String(v)
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)}s`
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = Math.round(s % 60)
  return h ? `${h}h ${m}m ${sec}s` : `${m}m ${sec}s`
}

/** 0.1234 → 12.3% */
export function fmtPercent(v, digits = 1) {
  if (isNil(v)) return '-'
  const n = Number(v)
  if (Number.isNaN(n)) return String(v)
  return `${(n * 100).toFixed(digits)}%`
}
