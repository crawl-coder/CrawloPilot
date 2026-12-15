<template>
  <div class="tasks-container">
    <div class="page-header">
      <h2>任务管理</h2>
      <span class="page-subtitle">执行记录与实时监控</span>
      <div class="header-actions">
        <span class="auto-refresh">
          <el-switch v-model="autoRefresh" size="small" />
          自动刷新
        </span>
        <el-button @click="refreshAll" :loading="loading">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
      </div>
    </div>

    <!-- 统计概览 -->
    <div class="stats-bar cp-animate-in" v-if="stats">
      <div class="stat-pill"><span class="stat-num">{{ stats.total ?? 0 }}</span><span class="stat-label">总任务</span></div>
      <div class="stat-pill"><span class="stat-num running">{{ stats.running ?? 0 }}</span><span class="stat-label">运行中</span></div>
      <div class="stat-pill"><span class="stat-num success">{{ stats.success ?? 0 }}</span><span class="stat-label">成功</span></div>
      <div class="stat-pill"><span class="stat-num failed">{{ stats.failed ?? 0 }}</span><span class="stat-label">失败</span></div>
      <div class="stat-pill"><span class="stat-num">{{ stats.today ?? 0 }}</span><span class="stat-label">今日</span></div>
      <div class="stat-pill"><span class="stat-num rate">{{ stats.success_rate ?? 0 }}%</span><span class="stat-label">成功率</span></div>
    </div>

    <el-card shadow="never" class="cp-animate-in">
      <!-- 筛选 -->
      <el-form :inline="true" class="filter-form">
        <el-form-item label="爬虫">
          <el-select v-model="filters.spider_id" placeholder="选择爬虫" clearable filterable style="width: 180px" @change="onFilterChange">
            <el-option
              v-for="spider in spiders"
              :key="spider.id"
              :label="spider.name"
              :value="spider.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="filters.status" placeholder="全部" clearable multiple collapse-tags collapse-tags-tooltip
                     style="width: 180px" @change="onFilterChange">
            <el-option v-for="(v, k) in TASK_STATUS_MAP" :key="k" :label="v.text" :value="k" />
          </el-select>
        </el-form-item>
        <el-form-item label="触发">
          <el-select v-model="filters.trigger" placeholder="全部" clearable style="width: 110px" @change="onFilterChange">
            <el-option v-for="(v, k) in TRIGGER_MAP" :key="k" :label="v" :value="k" />
          </el-select>
        </el-form-item>
        <el-form-item label="服务器">
          <el-select v-model="filters.server_id" placeholder="全部" clearable filterable style="width: 160px" @change="onFilterChange">
            <el-option v-for="s in servers" :key="s.id" :label="s.name" :value="s.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="创建时间">
          <el-date-picker
            v-model="filters.range"
            type="datetimerange"
            range-separator="至"
            start-placeholder="开始"
            end-placeholder="结束"
            style="width: 340px"
            @change="onFilterChange"
          />
        </el-form-item>
        <el-form-item>
          <el-button @click="handleReset">重置</el-button>
        </el-form-item>
      </el-form>

      <!-- 表格 -->
      <el-table :data="taskList" v-loading="loading" stripe style="width: 100%">
        <el-table-column prop="id" label="ID" width="70">
          <template #default="{ row }">
            <el-text type="primary" class="clickable" @click="handleViewDetail(row)">
              {{ row.id }}
            </el-text>
          </template>
        </el-table-column>
        <el-table-column prop="spider_name" label="爬虫" min-width="130" show-overflow-tooltip />
        <el-table-column label="项目" width="130" show-overflow-tooltip>
          <template #default="{ row }">
            {{ row.project_name || '-' }}
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="getStatusType(row.status)" size="small">
              {{ getStatusText(row.status) }}
            </el-tag>
            <el-tag v-if="row.has_checkpoint" size="small" type="success" effect="plain" style="margin-left: 4px">断点</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="服务器" min-width="150">
          <template #default="{ row }">
            <template v-if="row.server_name || row.server_id">
              <el-tag size="small" type="primary" effect="plain">{{ row.server_name || `#${row.server_id}` }}</el-tag>
            </template>
            <span v-else-if="row.target && row.target.labels" class="cell-sub">
              待领取 · 标签 {{ Object.entries(row.target.labels).map(([k, v]) => `${k}=${v}`).join(', ') }}
            </span>
            <span v-else-if="row.target && row.target.any" class="cell-sub">待领取 · 任意服务器</span>
            <el-tag v-else-if="row.node_name" size="small" type="info">{{ row.node_name }}（旧通道）</el-tag>
            <span v-else class="cell-sub">本机</span>
          </template>
        </el-table-column>
        <el-table-column label="触发" width="70">
          <template #default="{ row }">
            <span class="cell-main">{{ triggerText(row.trigger) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="尝试" width="60" align="center">
          <template #default="{ row }">
            <span class="mono" :class="{ 'retry-attempt': row.attempt > 1 }">{{ row.attempt || 1 }}</span>
          </template>
        </el-table-column>
        <el-table-column label="结束原因" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.finish_reason" class="cell-main">{{ row.finish_reason }}</span>
            <el-tag v-if="row.failure_class" size="small" type="danger" effect="plain" style="margin-left: 4px">{{ row.failure_class }}</el-tag>
            <span v-if="!row.finish_reason && !row.failure_class" class="cell-sub">-</span>
          </template>
        </el-table-column>
        <el-table-column label="条目" width="80" align="right">
          <template #default="{ row }">
            <span class="mono">{{ row.items ?? 0 }}</span>
          </template>
        </el-table-column>
        <el-table-column label="执行时长" width="100" align="right">
          <template #default="{ row }">
            <span class="mono">{{ displayDuration(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="开始时间" width="190">
          <template #default="{ row }">
            <span class="mono nowrap">{{ formatTime(row.started_at || row.created_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="结束时间" width="190">
          <template #default="{ row }">
            <span class="mono nowrap">{{ row.finished_at ? formatTime(row.finished_at) : '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="330" fixed="right">
          <template #default="{ row }">
            <div style="display: flex; gap: 4px; white-space: nowrap">
              <el-button
                v-if="row.status === 'running' && canRun(row)"
                size="small"
                type="warning"
                plain
                :loading="actionLoading === row.id + '-pause'"
                @click="handlePause(row)"
              >
                暂停
              </el-button>
              <el-button
                v-if="row.status === 'paused' && canRun(row)"
                size="small"
                type="success"
                plain
                :loading="actionLoading === row.id + '-resume'"
                @click="handleResume(row)"
              >
                恢复
              </el-button>
              <el-button
                v-if="canRun(row)"
                size="small"
                type="danger"
                :disabled="!['running', 'pending', 'paused'].includes(row.status)"
                :loading="actionLoading === row.id + '-stop'"
                @click="handleStopTask(row)"
              >
                停止
              </el-button>
              <el-button
                v-if="canRun(row) && row.checkpoint_enabled && ['running', 'paused'].includes(row.status)"
                size="small"
                type="warning"
                plain
                :loading="actionLoading === row.id + '-stop-checkpoint'"
                @click="handleStopCheckpointTask(row)"
              >
                保留断点
              </el-button>
              <el-button
                v-if="canRun(row)"
                size="small"
                type="primary"
                plain
                :disabled="!['failed', 'timeout', 'success', 'cancelled', 'lost'].includes(row.status)"
                :loading="actionLoading === row.id + '-retry'"
                @click="handleRetry(row)"
              >
                重试
              </el-button>
              <el-button
                size="small"
                @click="handleViewLogs(row)"
              >
                日志
              </el-button>
              <el-button
                v-if="userStore.can('task:delete', row.team_id ?? undefined)"
                size="small"
                type="danger"
                plain
                :loading="actionLoading === row.id + '-delete'"
                @click="handleDeleteTask(row)"
              >
                删除
              </el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>

      <!-- 分页 -->
      <el-pagination
        v-model:current-page="pagination.page"
        v-model:page-size="pagination.pageSize"
        :total="pagination.total"
        :page-sizes="[20, 50, 100]"
        layout="total, sizes, prev, pager, next, jumper"
        @size-change="loadTasks"
        @current-change="loadTasks"
        style="margin-top: 20px; justify-content: flex-end"
      />
    </el-card>

  </div>
</template>

<script setup>
import { fetchAllPages } from '@/utils/pagination'
import { ref, reactive, watch, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { notifyError } from '@/api/request'
import { Refresh } from '@element-plus/icons-vue'
import { stopTask, pauseTask, resumeTask, deleteTask, retryTask, getTaskStats } from '@/api/execution'
import { listRuns, stopRun } from '@/api/run'
import { getServers } from '@/api/server'
import { useUserStore } from '@/stores/user'
import { TRIGGER_MAP, triggerText } from '@/utils/run'
import { getSpiders } from '@/api/spider'
import { TASK_STATUS_MAP, getTaskStatusType as getStatusType, getTaskStatusText as getStatusText, formatDateTime as formatTime, formatDuration } from '@/utils/common'

const loading = ref(false)
const taskList = ref([])
const spiders = ref([])
const stats = ref(null)
const router = useRouter()
const route = useRoute()

// 执行时长展示：结束后用 duration，运行中按 started_at 实时估算（随自动刷新更新）
const displayDuration = (row) => {
  if (row.duration != null) return `${row.duration.toFixed(1)}s`
  if (row.status === 'running' && row.started_at) {
    const secs = (Date.now() - new Date(row.started_at).getTime()) / 1000
    return secs > 0 ? formatDuration(Math.round(secs)) : '-'
  }
  return '-'
}

const loadStats = async () => {
  try {
    stats.value = await getTaskStats()
  } catch (error) {
    // 统计失败不打扰主流程
  }
}

const filters = reactive({
  spider_id: '',
  status: [],
  trigger: '',
  server_id: '',
  range: null
})

const userStore = useUserStore()
const servers = ref([])
const canRun = (row) => userStore.can('task:run', row.team_id ?? undefined)

// 本地时间 → 不带时区的 ISO（后端按北京时间的 naive 时间比较）
const toLocalIso = (d) => {
  if (!d) return undefined
  const dt = d instanceof Date ? d : new Date(d)
  const pad = (n) => String(n).padStart(2, '0')
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:${pad(dt.getMinutes())}:${pad(dt.getSeconds())}`
}

const onFilterChange = () => {
  pagination.page = 1
  loadTasks()
}

const pagination = reactive({
  page: 1,
  pageSize: 20,
  total: 0
})

const actionLoading = ref('')

const loadTasks = async () => {
  loading.value = true
  try {
    const [from, to] = filters.range || []
    const params = {
      spider_id: filters.spider_id || undefined,
      status: filters.status && filters.status.length ? filters.status.join(',') : undefined,
      trigger: filters.trigger || undefined,
      server_id: filters.server_id || undefined,
      created_from: toLocalIso(from),
      created_to: toLocalIso(to),
      limit: pagination.pageSize,
      skip: (pagination.page - 1) * pagination.pageSize
    }
    const res = await listRuns(params)
    taskList.value = res.items || []
    pagination.total = res.total || 0
  } catch (error) {
    notifyError(error, '加载任务列表失败')
  } finally {
    loading.value = false
  }
}

const loadSpiders = async () => {
  try {
    const res = await fetchAllPages(getSpiders)
    spiders.value = Array.isArray(res) ? res : (res.items || [])
  } catch (error) {
    console.error('加载爬虫列表失败', error)
  }
}

const loadServers = async () => {
  try {
    const res = await getServers({ limit: 200 }, { silent: true })
    servers.value = Array.isArray(res) ? res : (res.items || [])
  } catch (error) {
    // 无权限或加载失败时服务器筛选为空
  }
}

const refreshAll = () => {
  loadTasks()
  loadStats()
}

const handleReset = () => {
  filters.spider_id = ''
  filters.status = []
  filters.trigger = ''
  filters.server_id = ''
  filters.range = null
  pagination.page = 1
  loadTasks()
}

// 暂停
const handlePause = async (row) => {
  actionLoading.value = row.id + '-pause'
  try {
    await ElMessageBox.confirm('确定要暂停该任务吗？', '提示', { type: 'warning' })
    await pauseTask(row.id)
    ElMessage.success('任务已暂停')
    loadTasks()
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '暂停失败')
  } finally {
    actionLoading.value = ''
  }
}

// 恢复
const handleResume = async (row) => {
  actionLoading.value = row.id + '-resume'
  try {
    await ElMessageBox.confirm('确定要恢复该任务吗？', '提示', { type: 'warning' })
    await resumeTask(row.id)
    ElMessage.success('任务已恢复')
    loadTasks()
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '恢复失败')
  } finally {
    actionLoading.value = ''
  }
}

// 停止
const handleStopTask = async (row) => {
  actionLoading.value = row.id + '-stop'
  try {
    await ElMessageBox.confirm('确定要停止此任务吗？', '提示', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning'
    })
    await stopTask(row.id)
    ElMessage.success('任务停止请求已发送')
    loadTasks()
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '停止任务失败')
  } finally {
    actionLoading.value = ''
  }
}

// 停止并保留断点
const handleStopCheckpointTask = async (row) => {
  actionLoading.value = row.id + '-stop-checkpoint'
  try {
    await ElMessageBox.confirm('将发送 SIGINT 优雅关闭并保留检查点，确定吗？', '停止并保留断点', {
      confirmButtonText: '确定', cancelButtonText: '取消', type: 'warning'
    })
    await stopRun(row.id, true)
    ElMessage.success('停止并保留断点请求已发送')
    loadTasks()
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '停止任务失败')
  } finally {
    actionLoading.value = ''
  }
}

// 重试
const handleRetry = async (row) => {
  actionLoading.value = row.id + '-retry'
  try {
    await ElMessageBox.confirm('确定要重试该任务吗？', '提示', { type: 'warning' })
    await retryTask(row.id)
    ElMessage.success('重试请求已提交')
    setTimeout(() => loadTasks(), 1000)
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '重试失败')
  } finally {
    actionLoading.value = ''
  }
}

// 删除
const handleDeleteTask = async (row) => {
  actionLoading.value = row.id + '-delete'
  try {
    await ElMessageBox.confirm('确定要删除此任务吗？', '提示', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning'
    })
    await deleteTask(row.id)
    ElMessage.success('任务删除成功')
    loadTasks()
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '删除任务失败')
  } finally {
    actionLoading.value = ''
  }
}

// 查看日志：进入详情页的日志分区
const handleViewLogs = (row) => {
  router.push({ path: `/tasks/${row.id}`, query: { tab: 'logs' } })
}

const handleViewDetail = (row) => {
  router.push(`/tasks/${row.id}`)
}

let refreshTimer = null
const autoRefresh = ref(true)

const startAutoRefresh = () => {
  stopAutoRefresh()
  refreshTimer = setInterval(refreshAll, 30000)
}

const stopAutoRefresh = () => {
  if (refreshTimer) {
    clearInterval(refreshTimer)
    refreshTimer = null
  }
}

watch(autoRefresh, (enabled) => {
  if (enabled) {
    startAutoRefresh()
  } else {
    stopAutoRefresh()
  }
})

onMounted(() => {
  // 仪表盘跳转带 ?status=failed,timeout 等：作为初始状态筛选
  if (typeof route.query.status === 'string' && route.query.status) {
    filters.status = route.query.status.split(',').filter(Boolean)
  }
  loadTasks()
  loadSpiders()
  loadServers()
  loadStats()
  startAutoRefresh()
})

onUnmounted(() => {
  stopAutoRefresh()
})
</script>

<style scoped>
.tasks-container {
  padding: 0;
}

/* ===== 页头 ===== */
.page-header {
  display: flex;
  align-items: center;
  gap: var(--cp-space-sm);
  margin-bottom: var(--cp-space-md);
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

.header-actions {
  margin-left: auto;
  display: flex;
  gap: 10px;
  align-items: center;
}

.auto-refresh {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--cp-text-secondary);
}

/* ===== 统计概览条 ===== */
.stats-bar {
  display: flex;
  gap: var(--cp-space-xl);
  padding: 14px var(--cp-space-lg);
  margin-bottom: var(--cp-space-md);
  background: var(--cp-card-bg);
  border: 1px solid var(--cp-border-light);
  border-radius: var(--cp-radius-md);
  box-shadow: var(--cp-shadow-1);
}

.stat-pill {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.stat-num {
  font-size: 20px;
  font-weight: 700;
  color: var(--cp-text-primary);
  font-variant-numeric: tabular-nums;
}

.stat-num.running { color: var(--cp-warning); }
.stat-num.success { color: var(--cp-success); }
.stat-num.failed { color: var(--cp-danger); }
.stat-num.rate { color: var(--cp-primary); }

.stat-label {
  font-size: 12px;
  color: var(--cp-text-secondary);
}

.filter-form {
  margin-bottom: var(--cp-space-sm);
}

/* ===== 单元格层级 ===== */
.cell-main {
  font-size: 13px;
  color: var(--cp-text-regular);
}

.cell-sub {
  font-size: 12px;
  color: var(--cp-text-secondary);
  margin-top: 2px;
}

.mono {
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-variant-numeric: tabular-nums;
}

.nowrap {
  white-space: nowrap;
}

.clickable {
  cursor: pointer;
}

.clickable:hover {
  text-decoration: underline;
}

.retry-attempt {
  color: var(--cp-warning);
  font-weight: 600;
}
</style>
