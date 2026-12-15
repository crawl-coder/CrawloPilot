// 本次拆分时抽出的纯函数：调度表单（utils/schedule）、告警规则（alertRuleMeta）、
// 项目工作台（projectHelpers）、代码高亮回退转义（codeHighlight）
import { describe, it, expect } from 'vitest'
import { scheduleTargetKind, buildScheduleTarget, buildTriggerPayload, cnNaiveToZone } from '@/utils/schedule'
import { buildRulePayload, configSummary, defaultConfig, ruleTypeLabel } from '@/components/alert/alertRuleMeta'
import { shortDigest, shortCommit, spiderCountOf, sourceLabel, jobStatusMeta, isJobActive } from '@/components/project/projectHelpers'
import { escapeHtml, getLanguage } from '@/utils/codeHighlight'

describe('utils/schedule', () => {
  it('scheduleTargetKind：按 target / node_id 推断，空调度用 fallback', () => {
    expect(scheduleTargetKind({ target: { server_id: 3 } })).toBe('server')
    expect(scheduleTargetKind({ target: { server_id: 0 } })).toBe('server')
    expect(scheduleTargetKind({ target: { labels: { region: 'sh' } } })).toBe('labels')
    expect(scheduleTargetKind({ target: { labels: {} }, node_id: 5 })).toBe('legacy')
    expect(scheduleTargetKind({ target: { any: true } })).toBe('any')
    expect(scheduleTargetKind({ node_id: 2 })).toBe('legacy')
    expect(scheduleTargetKind({}, 'legacy')).toBe('legacy')
    expect(scheduleTargetKind({})).toBe('any')
  })

  it('buildScheduleTarget：生成 target / node_id，缺必填时抛出提示', () => {
    expect(buildScheduleTarget('server', { serverId: 7 })).toEqual({ target: { server_id: 7 } })
    expect(() => buildScheduleTarget('server', {})).toThrow('请选择服务器')
    expect(() => buildScheduleTarget('server', {}, { server: '请选择调度目标服务器' })).toThrow('请选择调度目标服务器')
    expect(buildScheduleTarget('labels', { labels: [{ key: 'region', value: 'sh' }, { key: '', value: 'x' }] }))
      .toEqual({ target: { labels: { region: 'sh' } } })
    expect(() => buildScheduleTarget('labels', { labels: [{ key: '', value: '' }] })).toThrow('请至少填写一个标签')
    expect(buildScheduleTarget('any')).toEqual({ target: { any: true } })
    expect(buildScheduleTarget('legacy', { nodeId: 4 })).toEqual({ target: null, node_id: 4 })
    expect(buildScheduleTarget('legacy', {})).toEqual({ target: null, node_id: null })
  })

  it('buildTriggerPayload', () => {
    expect(buildTriggerPayload('cron', { cronExpr: '0 * * * *' })).toEqual({ cron_expr: '0 * * * *' })
    expect(buildTriggerPayload('interval', { intervalMinutes: 1.5 })).toEqual({ interval_seconds: 90 })
    expect(buildTriggerPayload('once', { runAt: '2026-01-01T00:00:00Z' })).toEqual({ run_at: '2026-01-01T00:00:00.000Z' })
    expect(buildTriggerPayload('once', {})).toEqual({ run_at: null })
    expect(buildTriggerPayload('other')).toEqual({})
  })

  it('cnNaiveToZone：北京时间 naive → 调度时区 naive', () => {
    expect(cnNaiveToZone('2027-01-02T10:00:00', 'Asia/Shanghai')).toBe('2027-01-02T10:00:00')
    expect(cnNaiveToZone('2027-01-02 10:00', 'UTC')).toBe('2027-01-02T02:00:00')
    expect(cnNaiveToZone('2027-01-02T10:00:00.123', 'America/New_York')).toBe('2027-01-01T21:00:00')
    expect(cnNaiveToZone('2027-07-02T10:00:00', 'America/New_York')).toBe('2027-07-01T22:00:00') // 夏令时
    expect(cnNaiveToZone('2027-01-02T10:00:00', 'Not/AZone')).toBe('2027-01-02T10:00:00')
    expect(cnNaiveToZone(null, 'UTC')).toBeNull()
  })
})

describe('components/alert/alertRuleMeta', () => {
  const baseForm = (over = {}) => ({
    name: 'r', rule_type: 'run_failed', team_id: 1, scope_type: 'team', project_id: null, spider_id: null,
    label_rows: [{ key: '', value: '' }], config: {}, outcomesText: '', severity: 'warning',
    cooldown_minutes: 30, window_minutes: 60, channel_ids: [1], notify_on_resolve: false, enabled: true, ...over
  })

  it('只保留当前类型用到的 config 字段', () => {
    const p = buildRulePayload(baseForm({ rule_type: 'items_drop', config: { window: 5, percent: 50, min_samples: 1, count: 9 } }))
    expect(p.config).toEqual({ window: 5, percent: 50, min_samples: 1 })
  })

  it('duration_anomaly：max_seconds 为空时不提交', () => {
    const p = buildRulePayload(baseForm({ rule_type: 'duration_anomaly', config: defaultConfig('duration_anomaly') }))
    expect(p.config).toEqual({ multiplier: 3, window: 10, min_samples: 3 })
  })

  it('schedule_missed：逗号分隔的关注结果', () => {
    const p = buildRulePayload(baseForm({ rule_type: 'schedule_missed', outcomesText: ' failed, skipped_overlap ,,' }))
    expect(p.config).toEqual({ outcomes: ['failed', 'skipped_overlap'] })
  })

  it('平台级（team_id 0）提交为 null；服务器标签作用域过滤空键空值', () => {
    const p = buildRulePayload(baseForm({
      team_id: 0,
      scope_type: 'server_label',
      label_rows: [{ key: 'env', value: 'prod' }, { key: '', value: 'x' }, { key: 'zone', value: '' }]
    }))
    expect(p.team_id).toBe(null)
    expect(p.scope_ref).toEqual({ env: 'prod' })
  })

  it('项目 / 爬虫作用域带上对应 id', () => {
    expect(buildRulePayload(baseForm({ scope_type: 'project', project_id: 3 })).project_id).toBe(3)
    expect(buildRulePayload(baseForm({ scope_type: 'spider', spider_id: 4 })).spider_id).toBe(4)
  })

  it('configSummary / ruleTypeLabel', () => {
    expect(configSummary({ rule_type: 'consecutive_failures', config: { count: 5 } })).toBe('连续 5 次')
    expect(configSummary({ rule_type: 'duration_anomaly', config: { max_seconds: 60 } })).toBe('> 60s 或 > 中位数 3 倍（近 10 次）')
    expect(configSummary({ rule_type: 'run_failed', cooldown_minutes: 15 })).toBe('冷却 15 分钟')
    expect(ruleTypeLabel('zero_items')).toBe('0 条数据')
    expect(ruleTypeLabel('nope')).toBe('nope')
  })
})

describe('components/project/projectHelpers', () => {
  it('摘要 / 提交 / 来源', () => {
    expect(shortDigest({ digest_short: 'abc' })).toBe('abc')
    expect(shortDigest({ digest: '0123456789abcdef' })).toBe('0123456789ab')
    expect(shortDigest(null)).toBe('-')
    expect(shortCommit('0123456789abcdef')).toBe('0123456789ab')
    expect(shortCommit(null)).toBe('-')
    expect(sourceLabel('git')).toBe('Git')
    expect(sourceLabel(undefined)).toBe('-')
  })

  it('spiderCountOf 兼容多种字段', () => {
    expect(spiderCountOf({ spiders_count: 3 })).toBe(3)
    expect(spiderCountOf({ spiders: 2 })).toBe(2)
    expect(spiderCountOf({ spiders: [{}, {}, {}, {}] })).toBe(4)
    expect(spiderCountOf(null)).toBe(0)
  })

  it('同步作业状态', () => {
    expect(jobStatusMeta('running')).toEqual({ label: '同步中', type: 'warning' })
    expect(jobStatusMeta('weird')).toEqual({ label: 'weird', type: 'info' })
    expect(isJobActive({ status: 'pending' })).toBe(true)
    expect(isJobActive({ status: 'succeeded' })).toBe(false)
    expect(isJobActive(null)).toBe(false)
  })
})

describe('utils/codeHighlight', () => {
  it('escapeHtml 转义 HTML 特殊字符（高亮失败回退时经 v-html 渲染）', () => {
    expect(escapeHtml(`<img src=x onerror="a('b')">&`)).toBe('&lt;img src=x onerror=&quot;a(&#39;b&#39;)&quot;&gt;&amp;')
  })

  it('getLanguage 按扩展名识别', () => {
    expect(getLanguage('spiders/a.py')).toBe('python')
    expect(getLanguage('crawlo.cfg')).toBe('ini')
    expect(getLanguage('README')).toBe('plaintext')
  })
})
