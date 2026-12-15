<template>
  <div class="dashboard-container">
    <div class="page-header">
      <h2>仪表盘</h2>
      <span class="page-subtitle">{{ subtitle }}</span>
      <div class="header-tools">
        <el-select v-model="teamId" size="small" class="team-select" :placeholder="allTeamsLabel"
                   clearable @change="load()">
          <el-option v-for="t in teamOptions" :key="t.id" :label="t.name" :value="t.id" />
        </el-select>
        <el-radio-group v-model="range" size="small" @change="load()">
          <el-radio-button value="24h">24 小时</el-radio-button>
          <el-radio-button value="7d">7 天</el-radio-button>
          <el-radio-button value="30d">30 天</el-radio-button>
        </el-radio-group>
        <el-tooltip :content="updatedText" placement="bottom">
          <el-button :icon="Refresh" circle size="small" :loading="loading" @click="load()" />
        </el-tooltip>
      </div>
    </div>

    <el-alert v-if="error" type="error" :title="error" show-icon :closable="false" class="block" />

    <!-- 汇总 -->
    <el-row :gutter="16" class="block">
      <el-col :xs="12" :sm="8" :lg="4" v-for="c in summaryCards" :key="c.label">
        <el-card shadow="never" class="kpi cp-animate-in" :class="{ clickable: !!c.to }" @click="c.to && go(c.to)">
          <div class="kpi-label">{{ c.label }}</div>
          <div class="kpi-value" :style="{ color: c.color }">{{ c.value }}</div>
          <div class="kpi-sub">{{ c.sub }}</div>
        </el-card>
      </el-col>
    </el-row>

    <!-- 趋势 + 状态卡 -->
    <el-row :gutter="16" class="block">
      <el-col :xs="24" :lg="16">
        <el-card shadow="never" class="panel-card">
          <template #header>
            <div class="panel-header">
              <h3>运行趋势（{{ data?.bucket === 'day' ? '按天' : '按小时' }}）</h3>
              <span class="muted">{{ rangeText }}</span>
            </div>
          </template>
          <RunsTrendChart :trend="data?.trend || []" :bucket="data?.bucket || 'hour'" />
        </el-card>
      </el-col>
      <el-col :xs="24" :lg="8">
        <el-card shadow="never" class="panel-card side-card">
          <template #header>
            <div class="panel-header">
              <h3>服务器</h3>
              <el-link v-if="userStore.canAny('platform:nodes')" type="primary" :underline="'never'"
                       @click="go('/nodes')">管理</el-link>
            </div>
          </template>
          <template v-if="data?.servers">
            <div class="mini-stats">
              <div><b class="ok">{{ data.servers.online }}</b><span>在线</span></div>
              <div><b class="bad">{{ data.servers.offline }}</b><span>离线</span></div>
              <div><b class="warn">{{ data.servers.maintenance }}</b><span>维护 / 排空</span></div>
              <div><b :class="data.servers.incompatible ? 'warn' : ''">{{ data.servers.incompatible }}</b><span>Agent 版本过低</span></div>
            </div>
            <div class="slots">
              <span class="muted">槽位占用 {{ data.servers.slots_used }} / {{ data.servers.slots_total }}</span>
              <el-progress :percentage="slotPercent" :stroke-width="8" :show-text="false"
                           :status="slotPercent >= 90 ? 'exception' : slotPercent >= 70 ? 'warning' : ''" />
            </div>
          </template>
          <el-empty v-else description="无权查看" :image-size="48" />
        </el-card>

        <el-card shadow="never" class="panel-card side-card">
          <template #header>
            <div class="panel-header">
              <h3>调度</h3>
              <el-link type="primary" :underline="'never'" @click="go('/schedules')">查看</el-link>
            </div>
          </template>
          <div v-if="data?.schedules" class="mini-stats">
            <div><b>{{ data.schedules.enabled }}</b><span>启用 / 共 {{ data.schedules.total }}</span></div>
            <div><b>{{ data.schedules.fires }}</b><span>触发</span></div>
            <div><b :class="data.schedules.fires_skipped ? 'warn' : ''">{{ data.schedules.fires_skipped }}</b><span>跳过</span></div>
            <div><b :class="data.schedules.fires_failed ? 'bad' : ''">{{ data.schedules.fires_failed }}</b><span>触发失败</span></div>
          </div>
          <el-empty v-else description="无权查看" :image-size="48" />
        </el-card>

        <el-card shadow="never" class="panel-card side-card">
          <template #header>
            <div class="panel-header">
              <h3>告警 <el-tag v-if="data?.alerts?.firing" type="danger" size="small">{{ data.alerts.firing }} 触发中</el-tag></h3>
              <el-link v-if="userStore.canAny('alert:read')" type="primary" :underline="'never'"
                       @click="go('/alerts/records')">全部</el-link>
            </div>
          </template>
          <template v-if="data?.alerts">
            <div class="sev-row">
              <el-tag v-for="s in SEVERITIES" :key="s.value" :type="s.type" effect="plain" size="small">
                {{ s.label }} {{ data.alerts.firing_by_severity?.[s.value] || 0 }}
              </el-tag>
            </div>
            <div v-if="!data.alerts.recent.length" class="muted small">暂无告警</div>
            <div v-for="a in data.alerts.recent" :key="a.id" class="alert-item" @click="go('/alerts/records')">
              <el-tag :type="sevMeta(a.severity).type" size="small">{{ sevMeta(a.severity).label }}</el-tag>
              <span class="alert-msg" :title="a.message">{{ a.rule_name || a.event_type }} · {{ a.target_name || a.message }}</span>
              <span class="muted small">{{ a.status === 'firing' ? '触发中' : '已恢复' }} · {{ relTime(a.created_at) }}</span>
            </div>
          </template>
          <el-empty v-else description="无权查看" :image-size="48" />
        </el-card>
      </el-col>
    </el-row>

    <!-- Top 失败 + 长时间未成功 -->
    <el-row :gutter="16" class="block">
      <el-col :xs="24" :lg="14">
        <el-card shadow="never" class="panel-card">
          <template #header>
            <div class="panel-header"><h3>失败最多的爬虫</h3><span class="muted">失败 / 超时 / 失联，{{ rangeText }}</span></div>
          </template>
          <el-table :data="data?.top_failed_spiders || []" size="small" class="click-rows"
                    @row-click="row => go(`/spiders/${row.spider_id}`)">
            <el-table-column label="爬虫" min-width="140" show-overflow-tooltip>
              <template #default="{ row }">{{ row.spider_name || `#${row.spider_id}` }}</template>
            </el-table-column>
            <el-table-column label="项目" min-width="110" show-overflow-tooltip>
              <template #default="{ row }">
                <el-link v-if="row.project_id" :underline="'never'" @click.stop="go(`/projects/${row.project_id}`)">
                  {{ row.project_name || `#${row.project_id}` }}
                </el-link>
                <span v-else>-</span>
              </template>
            </el-table-column>
            <el-table-column prop="failures" label="次数" width="70" align="right" />
            <el-table-column label="最近失败" width="190">
              <template #default="{ row }">
                <el-link v-if="row.last_run_id" :underline="'never'" @click.stop="go(`/tasks/${row.last_run_id}`)">
                  {{ relTime(row.last_failed_at) }}
                </el-link>
                <el-tag v-if="row.last_failure_class" size="small" type="danger" effect="plain" class="fc-tag">
                  {{ row.last_failure_class }}
                </el-tag>
              </template>
            </el-table-column>
            <template #empty><el-empty description="没有失败的运行" :image-size="60" /></template>
          </el-table>
        </el-card>
      </el-col>
      <el-col :xs="24" :lg="10">
        <el-card shadow="never" class="panel-card">
          <template #header>
            <div class="panel-header"><h3>长时间未成功</h3><span class="muted">有启用调度，{{ rangeText }}内没有成功</span></div>
          </template>
          <el-table :data="data?.stale_spiders || []" size="small" class="click-rows"
                    @row-click="row => go(`/spiders/${row.spider_id}`)">
            <el-table-column label="爬虫" min-width="130" show-overflow-tooltip>
              <template #default="{ row }">{{ row.spider_name || `#${row.spider_id}` }}</template>
            </el-table-column>
            <el-table-column prop="project_name" label="项目" min-width="100" show-overflow-tooltip />
            <el-table-column label="最近成功" width="120">
              <template #default="{ row }">{{ row.last_success_at ? relTime(row.last_success_at) : '从未' }}</template>
            </el-table-column>
            <template #empty><el-empty description="全部正常" :image-size="60" /></template>
          </el-table>
        </el-card>
      </el-col>
    </el-row>

    <!-- 最近运行 -->
    <el-card shadow="never" class="panel-card block">
      <template #header>
        <div class="panel-header">
          <h3>最近运行</h3>
          <el-link type="primary" :underline="'never'" @click="go('/tasks')">
            查看全部<el-icon><ArrowRight /></el-icon>
          </el-link>
        </div>
      </template>
      <el-table :data="data?.recent_runs || []" size="small" class="click-rows" @row-click="row => go(`/tasks/${row.id}`)">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column label="爬虫" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">{{ row.spider_name || '-' }}</template>
        </el-table-column>
        <el-table-column prop="project_name" label="项目" min-width="110" show-overflow-tooltip />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="statusType(row.status)" size="small">{{ statusText(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="来源" width="70">
          <template #default="{ row }">{{ triggerText(row.trigger) }}</template>
        </el-table-column>
        <el-table-column label="服务器" width="120" show-overflow-tooltip>
          <template #default="{ row }">{{ row.server_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="创建时间" width="160">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="90" align="right">
          <template #default="{ row }">{{ fmtSeconds(row.duration) }}</template>
        </el-table-column>
        <el-table-column label="条目" width="80" align="right">
          <template #default="{ row }">{{ row.items }}</template>
        </el-table-column>
        <template #empty><el-empty description="暂无运行记录" :image-size="60" /></template>
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Refresh, ArrowRight } from '@element-plus/icons-vue'
import { getDashboardData } from '@/api/monitoring'
import { getTeams } from '@/api/team'
import { useUserStore } from '@/stores/user'
import RunsTrendChart from '@/components/dashboard/RunsTrendChart.vue'
import { getTaskStatusType as statusType, getTaskStatusText as statusText, formatDateTime } from '@/utils/common'
import { formatRelativeTime as relTime } from '@/utils/format'
import { fmtSeconds, triggerText } from '@/utils/run'

const REFRESH_MS = 60 * 1000
const SEVERITIES = [
  { value: 'critical', label: '严重', type: 'danger' },
  { value: 'warning', label: '警告', type: 'warning' },
  { value: 'info', label: '提示', type: 'info' }
]
const RANGE_TEXT = { '24h': '最近 24 小时', '7d': '最近 7 天', '30d': '最近 30 天' }

const router = useRouter()
const userStore = useUserStore()
const data = ref(null)
const loading = ref(false)
const error = ref('')
const range = ref('24h')
const teamId = ref(userStore.currentTeamId || null)
const allTeams = ref([])
const updatedAt = ref(null)
let timer = null

const teamOptions = computed(() => (userStore.isAdmin ? allTeams.value : userStore.teamsWith('task:read')))
const allTeamsLabel = computed(() => (userStore.isAdmin ? '全部团队（平台）' : '我的全部团队'))
const rangeText = computed(() => RANGE_TEXT[range.value])
const subtitle = computed(() => {
  const t = teamOptions.value.find(x => x.id === teamId.value)
  return `${t ? t.name : allTeamsLabel.value} · ${rangeText.value}`
})
const updatedText = computed(() => (updatedAt.value
  ? `更新于 ${updatedAt.value.toLocaleTimeString('zh-CN')}，每 60 秒自动刷新（页面不可见时暂停）`
  : '刷新'))

const sevMeta = (v) => SEVERITIES.find(s => s.value === v) || { label: v || '-', type: 'info' }
const slotPercent = computed(() => {
  const s = data.value?.servers
  if (!s?.slots_total) return 0
  return Math.min(100, Math.round((s.slots_used / s.slots_total) * 100))
})

const summaryCards = computed(() => {
  const s = data.value?.summary || {}
  const n = (v) => (v ?? 0).toLocaleString('zh-CN')
  const failedTotal = (s.failed || 0) + (s.timeout || 0) + (s.lost || 0)
  return [
    { label: '运行总数', value: n(s.total), sub: `取消 ${n(s.cancelled)}`, to: '/tasks' },
    {
      label: '成功率',
      value: s.success_rate == null ? '-' : `${s.success_rate}%`,
      sub: `成功 ${n(s.success)}${s.degraded ? ` · 降级 ${s.degraded}` : ''}`,
      color: s.success_rate == null ? '' : s.success_rate >= 95 ? 'var(--cp-success)' : s.success_rate >= 80 ? 'var(--cp-warning)' : 'var(--cp-danger)'
    },
    {
      label: '失败',
      value: n(failedTotal),
      sub: `失败 ${n(s.failed)} · 超时 ${n(s.timeout)} · 失联 ${n(s.lost)}`,
      color: failedTotal ? 'var(--cp-danger)' : '',
      to: '/tasks?status=failed,timeout,lost'
    },
    { label: '运行中 / 排队', value: `${n(s.running)} / ${n(s.queued)}`, sub: '当前', to: '/tasks?status=running,pending' },
    { label: '采集条目', value: n(s.items), sub: rangeText.value },
    { label: '平均 / P95 时长', value: fmtSeconds(s.avg_duration), sub: `P95 ${fmtSeconds(s.p95_duration)}` }
  ]
})

function go(path) {
  router.push(path)
}

async function load({ silent = false } = {}) {
  if (!silent) loading.value = true
  try {
    const params = { range: range.value }
    if (teamId.value) params.team_id = teamId.value
    data.value = await getDashboardData(params)
    updatedAt.value = new Date()
    error.value = ''
  } catch (e) {
    // 选中的团队已不可见（被移出等）：回退到全部
    if (e?.response?.status === 404 && teamId.value) {
      teamId.value = null
      return load({ silent })
    }
    error.value = e?.response?.data?.detail || e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

function startTimer() {
  stopTimer()
  timer = setInterval(() => load({ silent: true }), REFRESH_MS)
}

function stopTimer() {
  if (timer) clearInterval(timer)
  timer = null
}

function onVisibility() {
  if (document.hidden) {
    stopTimer()
  } else {
    load({ silent: true })
    startTimer()
  }
}

onMounted(async () => {
  if (userStore.isAdmin) {
    try { allTeams.value = await getTeams() } catch (e) { /* 拦截器已提示 */ }
  }
  if (teamId.value && !teamOptions.value.some(t => t.id === teamId.value)) teamId.value = null
  load()
  startTimer()
  document.addEventListener('visibilitychange', onVisibility)
})

onBeforeUnmount(() => {
  stopTimer()
  document.removeEventListener('visibilitychange', onVisibility)
})
</script>

<style scoped>
.page-header {
  display: flex;
  align-items: center;
  gap: var(--cp-space-sm);
  margin-bottom: var(--cp-space-lg);
  flex-wrap: wrap;
}
.page-header h2 {
  font-size: 20px;
  font-weight: 600;
  color: var(--cp-text-primary);
}
.page-subtitle {
  font-size: 13px;
  color: var(--cp-text-secondary);
}
.header-tools {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: var(--cp-space-sm);
}
.team-select {
  width: 180px;
}
.block {
  margin-bottom: var(--cp-space-md);
}
.kpi {
  margin-bottom: var(--cp-space-sm);
}
.kpi.clickable {
  cursor: pointer;
}
.kpi-label {
  font-size: 13px;
  color: var(--cp-text-secondary);
}
.kpi-value {
  font-size: 24px;
  font-weight: 600;
  margin: 4px 0;
  font-variant-numeric: tabular-nums;
  color: var(--cp-text-primary);
}
.kpi-sub {
  font-size: 12px;
  color: var(--cp-text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.panel-card {
  margin-bottom: var(--cp-space-md);
}
.side-card :deep(.el-card__body) {
  padding-top: 12px;
  padding-bottom: 12px;
}
.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.panel-header h3 {
  font-size: 15px;
  font-weight: 600;
  color: var(--cp-text-primary);
}
.muted {
  font-size: 12px;
  color: var(--cp-text-secondary);
}
.small {
  font-size: 12px;
}
.mini-stats {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 8px;
  text-align: center;
}
.mini-stats b {
  display: block;
  font-size: 20px;
  font-variant-numeric: tabular-nums;
}
.mini-stats span {
  font-size: 12px;
  color: var(--cp-text-secondary);
}
.ok { color: var(--cp-success); }
.bad { color: var(--cp-danger); }
.warn { color: var(--cp-warning); }
.slots {
  margin-top: 12px;
}
.sev-row {
  display: flex;
  gap: 6px;
  margin-bottom: 8px;
}
.alert-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 0;
  cursor: pointer;
  border-top: 1px dashed var(--cp-border-light);
}
.alert-msg {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.click-rows :deep(.el-table__row) {
  cursor: pointer;
}
.fc-tag {
  margin-left: 6px;
}
</style>
