/**
 * 告警规则：类型 / 作用域等元数据与纯函数（views/AlertRules.vue 与 AlertRuleFormDialog.vue 共用）
 */

export const RULE_TYPES = [
  { value: 'run_failed', label: '运行失败' },
  { value: 'run_timeout', label: '运行超时' },
  { value: 'run_lost', label: '运行丢失' },
  { value: 'consecutive_failures', label: '连续失败' },
  { value: 'zero_items', label: '0 条数据' },
  { value: 'items_drop', label: '数据量下降' },
  { value: 'error_rate', label: '错误率过高' },
  { value: 'duration_anomaly', label: '时长异常' },
  { value: 'stale_spider', label: '长时间未成功' },
  { value: 'schedule_missed', label: '调度未触发' },
  { value: 'node_offline', label: '服务器离线' },
  { value: 'queue_backlog', label: '队列积压' },
  // 暂不可用（后端拒绝新建）：Crawlo 1.8 统计里没有死信计数、平台没有运行时告警事件来源；
  // 已存在的此类规则仍在列表中显示并标注"暂不可用"
  { value: 'dead_letter', label: '死信（分布式）', unavailable: true },
  { value: 'runtime_alert', label: '运行时告警', unavailable: true },
]

export const SCOPE_TYPES = [
  { value: 'team', label: '团队' },
  { value: 'project', label: '项目' },
  { value: 'spider', label: '爬虫' },
  { value: 'server_label', label: '服务器标签' },
]

export const CHANNEL_TYPE_LABELS = { dingtalk: '钉钉', feishu: '飞书', wecom: '企业微信', email: '邮件', webhook: 'Webhook' }

export const ruleTypeLabel = (v) => RULE_TYPES.find(t => t.value === v)?.label || v
export const channelTypeLabel = (v) => CHANNEL_TYPE_LABELS[v] || v

export const defaultConfig = (type) => {
  switch (type) {
    case 'consecutive_failures': return { count: 3 }
    case 'zero_items': return { threshold: 0 }
    case 'items_drop': return { window: 5, percent: 50, min_samples: 1 }
    case 'error_rate': return { threshold_percent: 10 }
    case 'duration_anomaly': return { max_seconds: null, multiplier: 3, window: 10, min_samples: 3 }
    case 'stale_spider': return { hours: 24 }
    case 'node_offline': return { minutes: 0 }
    case 'schedule_missed': return {}
    case 'queue_backlog': return { threshold: 100 }
    case 'dead_letter': return { threshold: 0 }
    default: return {}
  }
}

/** 列表"参数"列的摘要文字 */
export const configSummary = (row) => {
  const c = row.config || {}
  switch (row.rule_type) {
    case 'consecutive_failures': return `连续 ${c.count ?? row.threshold ?? 3} 次`
    case 'zero_items': return `条目 ≤ ${c.threshold ?? 0}`
    case 'items_drop': return `近 ${c.window ?? 5} 次成功 < 中位数 ${c.percent ?? 50}%`
    case 'error_rate': return `错误率 > ${c.threshold_percent ?? row.threshold ?? 10}%`
    case 'duration_anomaly': {
      const parts = []
      if (c.max_seconds) parts.push(`> ${c.max_seconds}s`)
      parts.push(`> 中位数 ${c.multiplier ?? 3} 倍（近 ${c.window ?? 10} 次）`)
      return parts.join(' 或 ')
    }
    case 'stale_spider': return `${c.hours ?? 24} 小时未成功`
    case 'node_offline': return `离线 ≥ ${c.minutes ?? 0} 分钟`
    case 'schedule_missed': return c.outcomes?.length ? `关注：${c.outcomes.join(', ')}` : '跳过 / 触发失败'
    case 'queue_backlog': return `> ${c.threshold ?? 100}`
    case 'dead_letter': return `> ${c.threshold ?? 0}`
    default: return `冷却 ${row.cooldown_minutes ?? 0} 分钟`
  }
}

/** 表单 → 请求体：只保留当前规则类型用到的 config 字段；team_id 0 表示平台级（null） */
export const buildRulePayload = (form) => {
  const config = {}
  const c = form.config || {}
  switch (form.rule_type) {
    case 'consecutive_failures': config.count = c.count; break
    case 'zero_items': config.threshold = c.threshold; break
    case 'items_drop':
      config.window = c.window; config.percent = c.percent; config.min_samples = c.min_samples; break
    case 'error_rate': config.threshold_percent = c.threshold_percent; break
    case 'duration_anomaly':
      if (c.max_seconds !== null && c.max_seconds !== undefined && c.max_seconds !== '') config.max_seconds = c.max_seconds
      config.multiplier = c.multiplier; config.window = c.window; config.min_samples = c.min_samples; break
    case 'stale_spider': config.hours = c.hours; break
    case 'node_offline': config.minutes = c.minutes; break
    case 'schedule_missed': {
      const outcomes = (form.outcomesText || '').split(',').map(s => s.trim()).filter(Boolean)
      if (outcomes.length) config.outcomes = outcomes
      break
    }
    case 'queue_backlog':
    case 'dead_letter': config.threshold = c.threshold; break
    default: break
  }
  const payload = {
    name: form.name,
    rule_type: form.rule_type,
    team_id: form.team_id === 0 ? null : form.team_id,
    scope_type: form.scope_type,
    severity: form.severity,
    cooldown_minutes: form.cooldown_minutes,
    window_minutes: form.window_minutes,
    config,
    channel_ids: form.channel_ids,
    notify_on_resolve: form.notify_on_resolve,
    enabled: form.enabled,
  }
  if (form.scope_type === 'project') payload.project_id = form.project_id
  if (form.scope_type === 'spider') payload.spider_id = form.spider_id
  if (form.scope_type === 'server_label') {
    const scopeRef = {}
    for (const row of form.label_rows) {
      if (row.key && row.value !== '' && row.value !== null && row.value !== undefined) scopeRef[row.key] = row.value
    }
    payload.scope_ref = scopeRef
  }
  return payload
}
