<template>
  <div class="trend">
    <div class="trend-header">
      <span class="title">最近 {{ items.length }} 次运行趋势</span>
      <span class="legend">
        <i class="dot bar" /> 条目数
        <i class="dot line" /> 时长
        <i class="dot fail" /> 未成功
      </span>
      <el-button size="small" text :loading="loading" @click="load">刷新</el-button>
    </div>
    <div v-if="!items.length && !loading" class="empty">暂无运行记录</div>
    <svg v-else :viewBox="`0 0 ${W} ${H}`" class="chart" role="img" aria-label="运行趋势">
      <!-- 基线 -->
      <line :x1="PAD_L" :x2="W - PAD_R" :y1="H - PAD_B" :y2="H - PAD_B" class="axis" />
      <text :x="PAD_L - 4" :y="PAD_T + 4" class="tick" text-anchor="end">{{ fmtNum(maxItems) }}</text>
      <text :x="PAD_L - 4" :y="H - PAD_B" class="tick" text-anchor="end">0</text>
      <text :x="W - PAD_R + 4" :y="PAD_T + 4" class="tick">{{ fmtSeconds(maxDuration) }}</text>
      <!-- 条目数柱 -->
      <g>
        <rect v-for="(p, i) in points" :key="`b${i}`" :x="p.x - barW / 2" :y="p.yItems" :width="barW"
              :height="Math.max(0, H - PAD_B - p.yItems)" :class="['bar', { fail: p.failed }]"
              @mouseenter="hover = i" @mouseleave="hover = -1" @click="go(p)">
          <title>{{ tip(p) }}</title>
        </rect>
      </g>
      <!-- 时长折线 -->
      <polyline v-if="durationPath" :points="durationPath" class="dline" />
      <circle v-for="(p, i) in points" v-show="p.yDur !== null" :key="`c${i}`" :cx="p.x" :cy="p.yDur ?? 0" r="2.5"
              class="dpt" @click="go(p)">
        <title>{{ tip(p) }}</title>
      </circle>
    </svg>
    <div v-if="hover >= 0 && points[hover]" class="hover-tip">{{ tip(points[hover]) }}</div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import { getSpiderRunTrend } from '@/api/run'
import { formatDateTime, getTaskStatusText as getTaskStatusLabel } from '@/utils/common'
import { fmtNum, fmtSeconds } from '@/utils/run'

const props = defineProps({
  spiderId: { type: [String, Number], required: true },
  limit: { type: Number, default: 30 }
})

const router = useRouter()
const items = ref([])
const loading = ref(false)
const hover = ref(-1)

const W = 640
const H = 140
const PAD_L = 40
const PAD_R = 48
const PAD_T = 10
const PAD_B = 16

const maxItems = computed(() => Math.max(1, ...items.value.map((r) => Number(r.items) || 0)))
const maxDuration = computed(() => Math.max(1, ...items.value.map((r) => Number(r.duration) || 0)))
const step = computed(() => (W - PAD_L - PAD_R) / Math.max(1, items.value.length))
const barW = computed(() => Math.max(2, Math.min(18, step.value * 0.6)))

const points = computed(() => {
  const innerH = H - PAD_T - PAD_B
  return items.value.map((r, i) => {
    const x = PAD_L + step.value * (i + 0.5)
    const it = Number(r.items) || 0
    const d = r.duration === null || r.duration === undefined ? null : Number(r.duration)
    return {
      ...r,
      x,
      yItems: H - PAD_B - (it / maxItems.value) * innerH,
      yDur: d === null || Number.isNaN(d) ? null : H - PAD_B - (d / maxDuration.value) * innerH,
      failed: r.status && r.status !== 'success' && !['running', 'pending', 'paused', 'stopping'].includes(r.status)
    }
  })
})

const durationPath = computed(() => points.value
  .filter((p) => p.yDur !== null)
  .map((p) => `${p.x.toFixed(1)},${p.yDur.toFixed(1)}`)
  .join(' '))

const tip = (p) => `#${p.run_id} · ${getTaskStatusLabel(p.status)} · ${formatDateTime(p.started_at || p.created_at)} · ` +
  `条目 ${fmtNum(p.items ?? 0)} · 时长 ${fmtSeconds(p.duration)}${p.errors ? ` · 错误 ${p.errors}` : ''}`

const go = (p) => {
  if (p.run_id) router.push(`/tasks/${p.run_id}`)
}

const load = async () => {
  loading.value = true
  try {
    const res = await getSpiderRunTrend(props.spiderId, props.limit, { silent: true })
    items.value = res?.items || []
  } catch (error) {
    items.value = []
  } finally {
    loading.value = false
  }
}

watch(() => props.spiderId, load)
onMounted(load)
defineExpose({ load })
</script>

<style scoped>
.trend {
  position: relative;
  background: var(--cp-card-bg);
  border: 1px solid var(--cp-border-light);
  border-radius: var(--cp-radius-md);
  padding: 8px 12px;
  margin-bottom: 12px;
}
.trend-header {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 13px;
}
.title {
  font-weight: 600;
}
.legend {
  flex: 1;
  font-size: 12px;
  color: var(--cp-text-secondary);
}
.dot {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
  margin: 0 2px 0 8px;
  vertical-align: -1px;
}
.dot.bar { background: var(--cp-primary); opacity: 0.7; }
.dot.line { background: var(--cp-warning); height: 3px; vertical-align: 2px; }
.dot.fail { background: var(--cp-danger); opacity: 0.7; }
.chart {
  width: 100%;
  height: auto;
  max-height: 200px;
  display: block;
}
.axis {
  stroke: var(--cp-border-light);
  stroke-width: 1;
}
.tick {
  font-size: 10px;
  fill: var(--cp-text-secondary);
}
.bar {
  fill: var(--cp-primary);
  opacity: 0.65;
  cursor: pointer;
}
.bar.fail {
  fill: var(--cp-danger);
}
.bar:hover {
  opacity: 1;
}
.dline {
  fill: none;
  stroke: var(--cp-warning);
  stroke-width: 1.5;
  vector-effect: non-scaling-stroke;
}
.dpt {
  fill: var(--cp-warning);
  cursor: pointer;
}
.hover-tip {
  font-size: 12px;
  color: var(--cp-text-regular);
  margin-top: 2px;
}
.empty {
  font-size: 12px;
  color: var(--cp-text-secondary);
  padding: 16px 0;
  text-align: center;
}
</style>
