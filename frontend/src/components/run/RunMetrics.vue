<template>
  <div class="run-metrics">
    <!-- 关键数字（运行中由 SSE stats 快照实时更新） -->
    <div class="kpi-row">
      <div v-for="k in kpis" :key="k.key" class="kpi">
        <div class="kpi-value">{{ k.value }}</div>
        <div class="kpi-label">{{ k.label }}</div>
      </div>
    </div>

    <!-- 与上次成功运行对比 -->
    <el-card v-if="compare" shadow="never" class="block">
      <template #header>
        <div class="block-header">
          <span>与上次成功运行对比</span>
          <span class="sub">
            <router-link v-if="compare.previous_run_id" :to="`/tasks/${compare.previous_run_id}`">#{{ compare.previous_run_id }}</router-link>
            <template v-if="compare.previous_finished_at"> · {{ formatTime(compare.previous_finished_at) }}</template>
          </span>
        </div>
      </template>
      <div v-if="!compare.previous_run_id" class="empty-tip">没有更早的成功运行可对比</div>
      <div v-else class="compare-row">
        <div v-for="c in compareItems" :key="c.key" class="compare-item">
          <div class="compare-label">{{ c.label }}</div>
          <div class="compare-current">{{ c.fmt(c.data?.current) }}</div>
          <div class="compare-prev">上次 {{ c.fmt(c.data?.previous) }}</div>
          <div class="compare-delta" :class="deltaClass(c)">{{ deltaText(c) }}</div>
        </div>
      </div>
    </el-card>

    <el-alert v-if="!metrics" type="info" :closable="false" show-icon class="block"
              title="暂无结构化指标（运行未结束，或执行方式未上报 Crawlo 统计记录），上面为汇总列的值" />

    <template v-else>
      <div class="source-tip">
        数据来源：{{ sourceText }}
      </div>
      <el-row :gutter="12">
        <el-col v-for="g in groups" :key="g.key" :xs="24" :sm="12" :lg="8" class="group-col">
          <el-card shadow="never" class="group-card">
            <template #header><span>{{ g.label }}</span></template>
            <div v-if="!g.rows.length && !g.maps.length" class="empty-tip">无数据</div>
            <table v-if="g.rows.length" class="kv">
              <tr v-for="r in g.rows" :key="r.label">
                <td class="k">{{ r.label }}</td>
                <td class="v">{{ r.value }}</td>
              </tr>
            </table>
            <div v-for="m in g.maps" :key="m.label" class="map-block">
              <div class="map-title">{{ m.label }}</div>
              <table class="kv">
                <tr v-for="[k, v] in m.entries" :key="k">
                  <td class="k mono" :title="k">{{ k }}</td>
                  <td class="v">{{ m.fmt ? m.fmt(v) : fmtValue(v) }}</td>
                </tr>
              </table>
            </div>
          </el-card>
        </el-col>
      </el-row>
    </template>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { formatDateTime as formatTime } from '@/utils/common'
import { fmtBytes, fmtNum, fmtPercent, fmtSeconds, isNil } from '@/utils/run'

const props = defineProps({
  run: { type: Object, default: null },
  metrics: { type: Object, default: null },
  compare: { type: Object, default: null },
  liveStats: { type: Object, default: null }
})

const fmtValue = (v) => {
  if (isNil(v)) return '-'
  if (typeof v === 'object') return JSON.stringify(v)
  return typeof v === 'number' ? fmtNum(v) : String(v)
}

// 错误率：后端可能给小数（0.12）、百分数（12.3）或 Crawlo 原样字符串（"54.55%"）
const fmtRate = (v) => {
  if (isNil(v)) return '-'
  if (typeof v === 'string') return v
  const n = Number(v)
  if (Number.isNaN(n)) return String(v)
  return n <= 1 ? `${(n * 100).toFixed(2)}%` : `${n.toFixed(2)}%`
}
const fmtMs = (v) => (isNil(v) ? '-' : `${fmtNum(v)} ms`)

const live = computed(() => props.liveStats || {})
const kpis = computed(() => {
  const r = props.run || {}
  const pick = (k) => live.value[k] ?? r[k] ?? 0
  return [
    { key: 'items', label: '条目', value: fmtNum(pick('items')) },
    { key: 'requests', label: '请求', value: fmtNum(pick('requests')) },
    { key: 'responses', label: '响应', value: fmtNum(pick('responses')) },
    { key: 'errors', label: '错误', value: fmtNum(pick('errors')) },
    { key: 'bytes', label: '下载量', value: fmtBytes(pick('bytes')) },
    { key: 'duration', label: '时长', value: fmtSeconds(r.duration) }
  ]
})

const sourceText = computed(() => ({
  crawlo_stats: 'Crawlo 统计记录（STATS_RECORD_DIR）',
  log_parse: '日志解析（旧执行器）',
  columns: '汇总列'
}[props.metrics?.source] || props.metrics?.source || '-'))

const compareItems = computed(() => {
  const c = props.compare || {}
  return [
    { key: 'items', label: '条目数', data: c.items, fmt: fmtNum, goodUp: true },
    { key: 'duration', label: '时长', data: c.duration, fmt: fmtSeconds, goodUp: false },
    { key: 'error_rate', label: '错误率', data: c.error_rate, fmt: (v) => fmtPercent(v, 2), goodUp: false, rate: true }
  ]
})

const deltaText = (c) => {
  const d = c.data
  if (!d || isNil(d.delta)) return '—'
  const delta = Number(d.delta)
  const sign = delta > 0 ? '+' : delta < 0 ? '-' : ''
  const abs = Math.abs(delta)
  let main
  if (c.rate) main = `${sign}${(abs * 100).toFixed(2)} 个百分点`
  else if (c.key === 'duration') main = `${sign}${fmtSeconds(abs)}`
  else main = `${sign}${fmtNum(abs)}`
  const ratio = isNil(d.ratio) ? '' : `（${d.ratio > 0 ? '+' : ''}${(d.ratio * 100).toFixed(1)}%）`
  return main + ratio
}

const deltaClass = (c) => {
  const d = c.data
  if (!d || isNil(d.delta) || Number(d.delta) === 0) return ''
  const up = Number(d.delta) > 0
  return up === c.goodUp ? 'good' : 'bad'
}

const entries = (obj) => (obj && typeof obj === 'object'
  ? Object.entries(obj).filter(([, v]) => !isNil(v)).sort((a, b) => String(a[0]).localeCompare(String(b[0]), undefined, { numeric: true }))
  : [])

// 分组定义：键名与后端 metrics 分组一致；字段缺失则不显示该行
const GROUPS = [
  {
    key: 'result', label: '结果',
    rows: [['reason', '结束原因'], ['items', '条目数', fmtNum], ['items_dropped', '丢弃条目', fmtNum],
      ['items_error', '条目错误', fmtNum], ['elapsed_seconds', '耗时', fmtSeconds],
      ['items_per_minute', '条目 / 分钟', fmtNum], ['pages_per_minute', '页面 / 分钟', fmtNum],
      ['start_time', '开始'], ['end_time', '结束']]
  },
  {
    key: 'requests', label: '请求',
    rows: [['scheduled', '调度请求', fmtNum], ['responses', '收到响应', fmtNum], ['bytes', '响应字节', fmtBytes],
      ['retries', '重试次数', fmtNum], ['max_concurrency', '峰值并发', fmtNum],
      ['concurrency_limit', '并发上限', fmtNum], ['concurrency_utilization', '并发利用率', (v) => (isNil(v) ? '-' : `${fmtNum(v)}%`)]]
  },
  {
    key: 'status_codes', label: '状态码分布',
    rows: [['success', '成功响应', fmtNum], ['error', '错误响应', fmtNum]],
    maps: [['classes', '按类别'], ['codes', '按状态码']]
  },
  {
    key: 'download_errors', label: '下载异常',
    rows: [['total', '异常总数', fmtNum], ['failed_urls', '失败 URL', fmtNum]],
    maps: [['by_type', '按异常类型'], ['retries_by_error', '重试按错误']]
  },
  {
    key: 'dedup_filter', label: '去重与过滤',
    rows: [['new', '新指纹', fmtNum], ['filtered', '去重过滤', fmtNum], ['dropped', '丢弃', fmtNum],
      ['ignored', '忽略请求', fmtNum], ['offsite', '站外请求', fmtNum]],
    maps: [['ignored_by_status', '忽略按状态码'], ['ignored_by_reason', '忽略按原因']]
  },
  {
    key: 'queue', label: '队列',
    rows: [['size', '队列长度', fmtNum], ['backlog', '积压', fmtNum], ['pending', '待处理', fmtNum],
      ['enqueue_dropped', '入队丢弃', fmtNum], ['ack_failures', 'ACK 失败', fmtNum]]
  },
  {
    key: 'spider_exceptions', label: '爬虫异常',
    rows: [['total', '异常总数', fmtNum]],
    maps: [['by_type', '按异常类型']]
  },
  {
    key: 'health', label: '健康度',
    rows: [['eventloop_lag_ms.p50', '事件循环延迟 p50', fmtMs], ['eventloop_lag_ms.p95', '事件循环延迟 p95', fmtMs],
      ['eventloop_lag_ms.p99', '事件循环延迟 p99', fmtMs], ['downloader_p99_ms', '下载 p99', fmtMs],
      ['pipeline_p99_ms', '管道 p99', fmtMs], ['error_rate', '错误率', fmtRate]]
  },
  {
    key: 'storage', label: '入库',
    rows: [['total_written', '写入合计', fmtNum], ['total_failed', '失败合计', fmtNum]]
  }
]

const getPath = (obj, path) => path.split('.').reduce((o, k) => (o == null ? undefined : o[k]), obj)

const groups = computed(() => {
  const m = props.metrics || {}
  return GROUPS.map((g) => {
    const data = m[g.key]
    if (!data || typeof data !== 'object') return { key: g.key, label: g.label, rows: [], maps: [] }
    const rows = (g.rows || [])
      .map(([path, label, fmt]) => {
        const v = getPath(data, path)
        return isNil(v) ? null : { label, value: fmt ? fmt(v) : fmtValue(v) }
      })
      .filter(Boolean)
    const maps = (g.maps || [])
      .map(([k, label]) => ({ label, entries: entries(data[k]) }))
      .filter((x) => x.entries.length)
    if (g.key === 'storage' && data.pipelines && typeof data.pipelines === 'object') {
      for (const [name, stats] of entries(data.pipelines)) {
        maps.push({ label: `管道 ${name}`, entries: entries(stats) })
      }
    }
    return { key: g.key, label: g.label, rows, maps }
  })
})
</script>

<style scoped>
.kpi-row {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 12px;
}
.kpi {
  background: var(--cp-card-bg);
  border: 1px solid var(--cp-border-light);
  border-radius: var(--cp-radius-md);
  padding: 12px 16px;
}
.kpi-value {
  font-size: 20px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--cp-text-primary);
}
.kpi-label {
  font-size: 12px;
  color: var(--cp-text-secondary);
}
.block {
  margin-bottom: 12px;
}
.block-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.sub {
  font-size: 12px;
  color: var(--cp-text-secondary);
}
.compare-row {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
.compare-label {
  font-size: 12px;
  color: var(--cp-text-secondary);
}
.compare-current {
  font-size: 18px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.compare-prev {
  font-size: 12px;
  color: var(--cp-text-secondary);
}
.compare-delta {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  color: var(--cp-text-secondary);
}
.compare-delta.good { color: var(--cp-success); }
.compare-delta.bad { color: var(--cp-danger); }
.source-tip {
  font-size: 12px;
  color: var(--cp-text-secondary);
  margin-bottom: 8px;
}
.group-col {
  margin-bottom: 12px;
}
.group-card {
  height: 100%;
}
.kv {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.kv td {
  padding: 3px 0;
  border-bottom: 1px dashed var(--cp-border-light);
  vertical-align: top;
}
.kv .k {
  color: var(--cp-text-secondary);
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.kv .v {
  text-align: right;
  font-variant-numeric: tabular-nums;
  word-break: break-all;
}
.map-block {
  margin-top: 8px;
}
.map-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--cp-text-regular);
  margin-bottom: 2px;
}
.mono {
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
}
.empty-tip {
  font-size: 12px;
  color: var(--cp-text-secondary);
}
@media (max-width: 900px) {
  .kpi-row { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
</style>
