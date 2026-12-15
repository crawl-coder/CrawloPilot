<template>
  <div class="runs-trend">
    <div class="legend">
      <span v-for="s in SERIES" :key="s.key" class="legend-item">
        <i class="swatch" :style="{ background: s.color }" />{{ s.label }}
      </span>
      <span class="legend-item"><i class="swatch line" />条目数</span>
    </div>
    <div v-if="!hasData" class="empty">所选范围内没有运行</div>
    <svg v-else :viewBox="`0 0 ${W} ${H}`" class="chart" role="img" aria-label="运行趋势"
         @mouseleave="hover = -1">
      <!-- 网格与刻度 -->
      <g v-for="t in yTicks" :key="`t${t.v}`">
        <line :x1="PAD_L" :x2="W - PAD_R" :y1="t.y" :y2="t.y" class="grid" />
        <text :x="PAD_L - 6" :y="t.y + 4" class="tick" text-anchor="end">{{ t.v }}</text>
      </g>
      <text :x="W - PAD_R + 6" :y="PAD_T + 4" class="tick">{{ compact(maxItems) }}</text>
      <text :x="W - PAD_R + 6" :y="H - PAD_B + 4" class="tick">0</text>
      <!-- 堆叠柱：按状态 -->
      <g v-for="(b, i) in bars" :key="`b${i}`" @mouseenter="hover = i">
        <rect :x="b.x - slot / 2" :y="PAD_T" :width="slot" :height="plotH" class="hit"
              :class="{ active: hover === i }" />
        <rect v-for="seg in b.segs" :key="seg.key" :x="b.x - barW / 2" :y="seg.y" :width="barW"
              :height="seg.h" :fill="seg.color" rx="1.5" />
      </g>
      <!-- 条目数折线（右轴） -->
      <polyline v-if="itemsPath" :points="itemsPath" class="items-line" />
      <!-- X 轴标签：最多约 8 个 -->
      <text v-for="(b, i) in bars" v-show="i % labelEvery === 0 || i === bars.length - 1" :key="`l${i}`"
            :x="b.x" :y="H - PAD_B + 16" class="tick" text-anchor="middle">{{ shortLabel(b.label) }}</text>
    </svg>
    <div v-if="hover >= 0 && bars[hover]" class="hover-tip">
      <b>{{ bars[hover].label }}</b>
      <span>共 {{ bars[hover].total }}</span>
      <span v-for="s in SERIES" v-show="bars[hover].raw[s.key]" :key="s.key">
        {{ s.label }} {{ bars[hover].raw[s.key] }}
      </span>
      <span>条目 {{ bars[hover].raw.items }}</span>
    </div>
  </div>
</template>

<script setup>
/**
 * 仪表盘运行趋势：按状态堆叠的柱（左轴：运行数）+ 条目数折线（右轴）。
 * 轻量 SVG 自绘，不引入图表库。数据为 /monitoring/dashboard 的 trend。
 */
import { computed, ref } from 'vue'

const props = defineProps({
  trend: { type: Array, default: () => [] },
  bucket: { type: String, default: 'hour' }
})

const SERIES = [
  { key: 'success', label: '成功', color: 'var(--cp-success)' },
  { key: 'failed', label: '失败', color: 'var(--cp-danger)' },
  { key: 'timeout', label: '超时', color: 'var(--cp-warning)' },
  { key: 'lost', label: '失联', color: '#a855f7' },
  { key: 'cancelled', label: '取消', color: 'var(--cp-info)' },
  { key: 'other', label: '未结束', color: 'var(--cp-chart-1)' }
]

const W = 760
const H = 240
const PAD_L = 36
const PAD_R = 44
const PAD_T = 12
const PAD_B = 28
const plotW = W - PAD_L - PAD_R
const plotH = H - PAD_T - PAD_B
const hover = ref(-1)

const hasData = computed(() => props.trend.some(b => b.total > 0 || b.items > 0))
const maxTotal = computed(() => niceMax(Math.max(1, ...props.trend.map(b => b.total))))
const maxItems = computed(() => Math.max(1, ...props.trend.map(b => b.items || 0)))
const slot = computed(() => plotW / Math.max(1, props.trend.length))
const barW = computed(() => Math.max(3, Math.min(28, slot.value * 0.62)))
const labelEvery = computed(() => Math.max(1, Math.ceil(props.trend.length / 8)))

function niceMax(v) {
  if (v <= 5) return 5
  const pow = 10 ** Math.floor(Math.log10(v))
  for (const m of [1, 2, 2.5, 5, 10]) {
    if (m * pow >= v) return m * pow
  }
  return v
}

const yTicks = computed(() => {
  const n = 4
  return Array.from({ length: n + 1 }, (_, i) => {
    const v = Math.round((maxTotal.value / n) * i)
    return { v, y: PAD_T + plotH - (v / maxTotal.value) * plotH }
  })
})

const bars = computed(() => props.trend.map((b, i) => {
  const x = PAD_L + slot.value * (i + 0.5)
  let acc = 0
  const segs = []
  for (const s of SERIES) {
    const n = b[s.key] || 0
    if (!n) continue
    const h = (n / maxTotal.value) * plotH
    acc += h
    segs.push({ key: s.key, color: s.color, h, y: PAD_T + plotH - acc })
  }
  return { x, segs, label: b.label, total: b.total, raw: b }
}))

const itemsPath = computed(() => {
  if (!props.trend.some(b => b.items > 0)) return ''
  return bars.value
    .map(b => `${b.x},${PAD_T + plotH - ((b.raw.items || 0) / maxItems.value) * plotH}`)
    .join(' ')
})

function shortLabel(label) {
  if (!label) return ''
  return props.bucket === 'hour' ? label.slice(11, 16) : label.slice(5)
}

function compact(n) {
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`
  if (n >= 1e4) return `${(n / 1e3).toFixed(0)}k`
  return String(n)
}
</script>

<style scoped>
.runs-trend {
  position: relative;
}
.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12px;
  color: var(--cp-text-secondary);
  margin-bottom: 6px;
}
.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.swatch {
  width: 10px;
  height: 10px;
  border-radius: 2px;
  display: inline-block;
}
.swatch.line {
  height: 2px;
  background: var(--cp-text-regular);
}
.chart {
  width: 100%;
  height: auto;
  display: block;
}
.grid {
  stroke: var(--cp-border-light);
  stroke-width: 1;
}
.tick {
  font-size: 10px;
  fill: var(--cp-text-secondary);
}
.hit {
  fill: transparent;
}
.hit.active {
  fill: var(--cp-border-light);
  opacity: 0.6;
}
.items-line {
  fill: none;
  stroke: var(--cp-text-regular);
  stroke-width: 1.5;
  stroke-dasharray: 4 3;
  pointer-events: none;
}
.empty {
  padding: 60px 0;
  text-align: center;
  color: var(--cp-text-secondary);
  font-size: 13px;
}
.hover-tip {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 12px;
  color: var(--cp-text-regular);
  padding-top: 4px;
}
</style>
