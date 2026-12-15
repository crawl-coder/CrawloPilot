<template>
  <div class="task-detail">
    <el-page-header @back="$router.back()">
      <template #content>
        <span class="page-title">任务 #{{ taskId }}</span>
        <el-tag :type="statusType" size="small" style="margin-left: 12px">
          {{ statusText }}
        </el-tag>
        <el-tag v-if="task?.deploy_mode" size="small" type="info" effect="plain" style="margin-left: 6px">
          {{ modeText }}
        </el-tag>
        <el-tag v-if="task?.distribution_mode && task.distribution_mode !== 'standalone'"
                size="small" type="warning" effect="plain" style="margin-left: 4px">
          {{ distModeText }}
        </el-tag>
      </template>
      <template #extra>
        <div class="header-actions">
          <el-button v-if="isRunning" size="small" type="warning" :loading="actionLoading" @click="handlePause">
            暂停
          </el-button>
          <el-button v-if="isPaused" size="small" type="success" :loading="actionLoading" @click="handleResume">
            恢复
          </el-button>
          <el-button
            v-if="isRunning || isPaused || isPending"
            size="small"
            type="danger"
            :loading="actionLoading"
            @click="handleStop"
          >
            停止
          </el-button>
          <el-button v-if="isFailed || isTimeout" size="small" type="primary" :loading="actionLoading" @click="handleRetry">
            重试
          </el-button>
          <el-button size="small" :loading="loading" @click="loadDetail">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
        </div>
      </template>
    </el-page-header>

    <el-alert
      v-if="task?.error_message && (isFailed || isTimeout)"
      type="error"
      :title="task.error_message"
      :closable="false"
      style="margin-top: 16px"
    />

    <!-- 状态信息 -->
    <el-row :gutter="20" style="margin-top: 16px">
      <el-col :span="24">
        <el-card shadow="hover">
          <template #header>
            <span>任务信息</span>
          </template>
          <el-descriptions :column="4" border>
            <el-descriptions-item label="任务 ID">{{ taskId }}</el-descriptions-item>
            <el-descriptions-item label="爬虫">
              <el-link type="primary" @click="goSpider">{{ task?.spider_name || '-' }}</el-link>
            </el-descriptions-item>
            <el-descriptions-item label="所属项目">{{ task?.project_name || '-' }}</el-descriptions-item>
            <el-descriptions-item label="部署模式">{{ modeText }}</el-descriptions-item>
            <el-descriptions-item v-if="task?.distribution_mode && task.distribution_mode !== 'standalone'" label="分布式模式">
              {{ distModeText }}
              <span v-if="task?.worker_count > 1">（{{ task.worker_count }} Worker）</span>
              <span v-if="task?.redis_namespace" style="color:#999; margin-left:8px">ns: {{ task.redis_namespace }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="服务器">
              <router-link v-if="task?.server_id" :to="`/servers/${task.server_id}`">{{ task.server_name || `#${task.server_id}` }}</router-link>
              <span v-else-if="task?.server_name">{{ task.server_name }}（已删除）</span>
              <span v-else-if="task?.target?.labels">待领取：标签 {{ Object.entries(task.target.labels).map(([k, v]) => `${k}=${v}`).join(', ') }}</span>
              <span v-else-if="task?.target?.any">待领取：任意服务器</span>
              <span v-else>-</span>
            </el-descriptions-item>
            <el-descriptions-item label="执行节点（旧）">{{ task?.node_name || (task?.deploy_mode === 'agent' ? '-' : '本机 (local)') }}</el-descriptions-item>
            <el-descriptions-item label="进程 PID">{{ task?.process_id || '-' }}</el-descriptions-item>
            <el-descriptions-item label="开始时间">{{ formatTime(task?.started_at || task?.created_at) }}</el-descriptions-item>
            <el-descriptions-item label="结束时间">{{ formatTime(task?.finished_at) }}</el-descriptions-item>
            <el-descriptions-item label="执行时长">{{ durationText }}</el-descriptions-item>
            <el-descriptions-item label="日志文件" :span="3">
              <el-text size="small" type="info">{{ task?.log_url || '-' }}</el-text>
            </el-descriptions-item>
          </el-descriptions>
        </el-card>
      </el-col>
    </el-row>

    <!-- 指标 -->
    <el-row :gutter="20" style="margin-top: 16px">
      <el-col :span="8">
        <el-card shadow="hover" class="stat-card">
          <el-statistic title="爬取页面" :value="metrics.pages" />
        </el-card>
      </el-col>
      <el-col :span="8">
        <el-card shadow="hover" class="stat-card">
          <el-statistic title="采集条目" :value="metrics.items" />
        </el-card>
      </el-col>
      <el-col :span="8">
        <el-card shadow="hover" class="stat-card">
          <el-statistic title="错误数" :value="metrics.errors" />
        </el-card>
      </el-col>
    </el-row>

    <!-- 实时日志 -->
    <el-card shadow="hover" style="margin-top: 16px">
      <template #header>
        <div class="card-header">
          <span>实时日志
            <el-tag v-if="wsConnected && wsLogsLive" type="success" size="small" effect="plain" style="margin-left: 8px">实时推送</el-tag>
            <el-tag v-else-if="wsConnected" type="success" size="small" effect="plain" style="margin-left: 8px">WebSocket 已连接 · 日志轮询</el-tag>
            <el-tag v-else type="info" size="small" effect="plain" style="margin-left: 8px">轮询模式</el-tag>
          </span>
          <div>
            <el-switch v-model="autoScroll" active-text="自动滚动" style="margin-right: 12px" />
            <el-button size="small" @click="refreshLogs" :loading="logLoading">
              <el-icon><Refresh /></el-icon>
              刷新日志
            </el-button>
          </div>
        </div>
      </template>
      <div class="log-container" ref="logContainerRef">
        <pre class="log-content">{{ logs || '暂无日志' }}</pre>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import {
  getTaskDetail,
  getTaskStatus,
  getTaskLogs,
  pauseTask,
  resumeTask,
  stopTask,
  retryTask
} from '@/api/execution'
import TaskWebSocket from '@/utils/websocket'
import { getTaskStatusType as getStatusType, getTaskStatusText as getStatusText, formatDateTime as formatTime } from '@/utils/common'

const route = useRoute()
const router = useRouter()
const taskId = route.params.id

const task = ref(null)
const loading = ref(false)
const actionLoading = ref(false)
const logs = ref('')
const logLoading = ref(false)
const autoScroll = ref(true)
const logContainerRef = ref(null)
// 连接状态以 onopen / onclose 为准
const wsConnected = ref(false)
// WS 是否真的在推日志：目前只有本地执行器推送日志，SSH / Docker / Agent 任务连上 WS 也收不到日志，
// 因此只有收到过 WS 日志后才停止日志轮询
const wsLogsLive = ref(false)

const liveStatus = ref(null)
let ws = null
let pollTimer = null
let scrollTimer = null
let finalLogsFetched = false

const TERMINAL = ['success', 'failed', 'cancelled', 'timeout', 'lost']

const status = computed(() => liveStatus.value?.status || task.value?.status || 'pending')
const statusType = computed(() => getStatusType(status.value))
const statusText = computed(() => getStatusText(status.value))
const isRunning = computed(() => status.value === 'running')
const isPaused = computed(() => status.value === 'paused')
const isPending = computed(() => status.value === 'pending')
const isFailed = computed(() => status.value === 'failed')
const isTimeout = computed(() => status.value === 'timeout')
const modeText = computed(() => {
  const map = { local: '本地进程', ssh: 'SSH 节点', docker: 'Docker', agent: 'Agent' }
  if (task.value?.deploy_mode === 'agent' && !task.value?.node_id) return 'Agent v1'
  return map[task.value?.deploy_mode] || task.value?.deploy_mode || '-'
})
const distModeText = computed(() => {
  const map = {
    standalone: '单机',
    single_node_distributed: '单机分布式',
    multi_node_distributed: '多机分布式',
  }
  return map[task.value?.distribution_mode] || task.value?.distribution_mode || '-'
})
const isTerminal = computed(() => TERMINAL.includes(status.value))
const durationText = computed(() => {
  const d = liveStatus.value?.duration ?? task.value?.duration
  if (d === null || d === undefined) return '-'
  return `${Number(d).toFixed(1)}s`
})
// 指标优先取实时状态（WS 推送 / 状态轮询），没有时再用详情接口的值
const metrics = computed(() => ({
  pages: liveStatus.value?.pages_crawled ?? task.value?.pages_crawled ?? 0,
  items: liveStatus.value?.items_scraped ?? task.value?.items_scraped ?? 0,
  errors: liveStatus.value?.errors_count ?? task.value?.errors_count ?? 0
}))

const loadDetail = async () => {
  loading.value = true
  try {
    task.value = await getTaskDetail(taskId)
  } catch (error) {
    /* 错误提示由请求拦截器统一给出 */
  } finally {
    loading.value = false
  }
}

const refreshStatus = async () => {
  try {
    const res = await getTaskStatus(taskId, { silent: true })
    liveStatus.value = {
      status: res.db_status,
      pages_crawled: res.pages_crawled,
      items_scraped: res.items_scraped,
      errors_count: res.errors_count,
      duration: res.duration
    }
  } catch (error) {
    /* ignore */
  }
}

const refreshLogs = async () => {
  logLoading.value = true
  try {
    const res = await getTaskLogs(taskId, 500, { silent: true })
    logs.value = res.logs || '暂无日志'
    scrollToBottom()
  } catch (error) {
    logs.value = '加载日志失败'
  } finally {
    logLoading.value = false
  }
}

const scrollToBottom = () => {
  if (!autoScroll.value) return
  nextTick(() => {
    const el = logContainerRef.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

const appendLog = (line) => {
  logs.value += (logs.value && !logs.value.endsWith('\n') ? '\n' : '') + line
  // 限制日志长度，避免内存膨胀
  if (logs.value.length > 200000) {
    logs.value = logs.value.slice(-150000)
  }
  clearTimeout(scrollTimer)
  scrollTimer = setTimeout(scrollToBottom, 50)
}

const connectWs = () => {
  ws = new TaskWebSocket(taskId, {
    onOpen: () => { wsConnected.value = true },
    onClose: () => {
      wsConnected.value = false
      wsLogsLive.value = false
    },
    onLog: (line) => {
      wsLogsLive.value = true
      appendLog(line)
    },
    onStatus: (data) => {
      liveStatus.value = { ...(liveStatus.value || {}), ...data }
      if (data.status) {
        task.value = { ...(task.value || {}), status: data.status, duration: data.duration }
      }
    }
  })
  ws.connect()
}

const runAction = async (fn, successMsg) => {
  actionLoading.value = true
  try {
    await fn(taskId)
    ElMessage.success(successMsg)
    await Promise.all([loadDetail(), refreshStatus(), refreshLogs()])
  } catch (error) {
    /* 错误提示由请求拦截器统一给出 */
  } finally {
    actionLoading.value = false
  }
}

const handlePause = () => runAction(pauseTask, '任务已暂停')
const handleResume = () => runAction(resumeTask, '任务已恢复')
const handleStop = async () => {
  await ElMessageBox.confirm('确定要停止该任务吗？', '停止任务', { type: 'warning' })
  await runAction(stopTask, '任务已停止')
}
const handleRetry = () => runAction(retryTask, '重试已提交')

const goSpider = () => {
  if (task.value?.spider_id) {
    router.push(`/spiders/${task.value.spider_id}`)
  }
}

onMounted(async () => {
  await loadDetail()
  await Promise.all([refreshStatus(), refreshLogs()])
  connectWs()

  // 轮询兜底：
  // - 状态：WS 未连接或任务未结束时轮询；
  // - 日志：WS 没有在推日志（未连接，或远程任务）时轮询；任务结束后再取一次完整日志即停止。
  pollTimer = setInterval(async () => {
    if (isTerminal.value) {
      if (!finalLogsFetched) {
        finalLogsFetched = true
        await Promise.all([refreshStatus(), refreshLogs(), loadDetail()])
      }
      return
    }
    await refreshStatus()
    if (!wsLogsLive.value) {
      await refreshLogs()
    }
  }, 3000)
})

onUnmounted(() => {
  if (ws) ws.disconnect()
  if (pollTimer) clearInterval(pollTimer)
  if (scrollTimer) clearTimeout(scrollTimer)
})
</script>

<style scoped>
.task-detail {
  padding: 20px;
}

.page-title {
  font-size: 18px;
  font-weight: bold;
}

.header-actions {
  display: flex;
  gap: 8px;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.log-container {
  height: 420px;
  overflow-y: auto;
  background: var(--cp-terminal-bg);
  border-radius: var(--cp-radius-sm);
  padding: var(--cp-space-sm);
}

.log-content {
  margin: 0;
  color: var(--cp-terminal-text);
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
