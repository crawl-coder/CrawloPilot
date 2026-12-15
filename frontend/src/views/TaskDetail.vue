<template>
  <div class="task-detail">
    <el-page-header @back="$router.back()">
      <template #content>
        <span class="page-title">任务 #{{ taskId }}</span>
        <el-tag :type="statusType" size="small" style="margin-left: 12px">{{ statusText }}</el-tag>
        <el-tag v-if="run?.attempt > 1" size="small" type="warning" effect="plain" style="margin-left: 6px">
          第 {{ run.attempt }} 次尝试
        </el-tag>
        <el-tag v-if="run?.deploy_mode" size="small" type="info" effect="plain" style="margin-left: 6px">{{ modeText }}</el-tag>
        <el-tag v-if="isDistributed" size="small" type="primary" effect="plain" style="margin-left: 6px">
          分布式 · {{ run.worker_count || 1 }} workers
        </el-tag>
        <el-tag v-if="run?.degraded" size="small" type="warning" effect="dark" style="margin-left: 6px">降级</el-tag>
        <el-tag v-if="run?.has_checkpoint" size="small" type="success" effect="plain" style="margin-left: 6px">有断点</el-tag>
      </template>
      <template #extra>
        <div class="header-actions">
          <template v-if="canRun">
            <el-button v-if="isRunning" size="small" type="warning" :loading="actionLoading" @click="handlePause">
              {{ isDistributed ? '集群暂停' : '暂停' }}
            </el-button>
            <el-button v-if="isPaused" size="small" type="success" :loading="actionLoading" @click="handleResume">
              {{ isDistributed ? '集群恢复' : '恢复' }}
            </el-button>
            <el-button v-if="isRunning || isPaused || isPending" size="small" type="danger" :loading="actionLoading" @click="handleStop">
              {{ isDistributed ? '集群停止' : '停止' }}
            </el-button>
            <el-button v-if="(isRunning || isPaused) && run?.checkpoint_enabled && !isDistributed"
                       size="small" type="warning" plain :loading="actionLoading" @click="handleStopCheckpoint">
              停止并保留断点
            </el-button>
            <el-button v-if="isTerminalStatus && run?.has_checkpoint" size="small" type="success"
                       :loading="actionLoading" @click="handleResumeFromCheckpoint">
              从断点继续
            </el-button>
            <el-button v-if="isTerminalStatus && status !== 'success'" size="small" type="primary" :loading="actionLoading" @click="handleRetry">
              重试
            </el-button>
          </template>
          <el-button size="small" :loading="loading" @click="loadDetail">
            <el-icon><Refresh /></el-icon> 刷新
          </el-button>
        </div>
      </template>
    </el-page-header>

    <el-alert
      v-if="run?.degraded"
      type="warning"
      :closable="false"
      show-icon
      title="部分 worker 失败，但集群其余 worker 正常结束：运行标记为成功并降级（degraded）。"
      style="margin-top: 16px"
    />
    <el-alert
      v-if="run?.error_message && ['failed', 'timeout', 'lost'].includes(status)"
      type="error" :title="run.error_message" :closable="false" style="margin-top: 16px"
    />

    <el-tabs v-model="activeTab" class="detail-tabs">
      <!-- ==================== 概览 ==================== -->
      <el-tab-pane label="概览" name="overview">
        <el-card shadow="never" class="block">
          <template #header><span>时间线</span></template>
          <el-steps :active="timelineActive" finish-status="success" align-center>
            <el-step v-for="(t, i) in timeline" :key="t.key" :title="t.label"
                     :status="stepStatus(i)" :description="t.at ? formatTime(t.at) : '—'" />
          </el-steps>
        </el-card>

        <el-card shadow="never" class="block">
          <template #header><span>来源与目标</span></template>
          <el-descriptions :column="3" border size="small">
            <el-descriptions-item label="爬虫">
              <el-link type="primary" @click="goSpider">{{ run?.spider_name || '-' }}</el-link>
            </el-descriptions-item>
            <el-descriptions-item label="项目">{{ run?.project_name || '-' }}</el-descriptions-item>
            <el-descriptions-item label="触发方式">
              {{ triggerText(run?.trigger) }}
              <router-link v-if="run?.retry_of_run_id" :to="`/tasks/${run.retry_of_run_id}`" style="margin-left: 6px">
                （重试自 #{{ run.retry_of_run_id }}）
              </router-link>
            </el-descriptions-item>
            <el-descriptions-item label="调度">
              <span v-if="run?.schedule_id">{{ run.schedule_name || `#${run.schedule_id}` }}</span>
              <span v-else>-</span>
              <span v-if="run?.scheduled_for" class="muted">（计划 {{ formatTime(run.scheduled_for) }}）</span>
            </el-descriptions-item>
            <el-descriptions-item label="目标">{{ targetText }}</el-descriptions-item>
            <el-descriptions-item label="服务器">
              <router-link v-if="run?.server?.id" :to="`/servers/${run.server.id}`">{{ run.server.name || `#${run.server.id}` }}</router-link>
              <span v-else-if="run?.server_name">{{ run.server_name }}（已删除）</span>
              <span v-else-if="run?.node_name">{{ run.node_name }}（旧通道）</span>
              <span v-else>-</span>
              <span v-if="run?.server?.agent_version" class="muted"> · Agent {{ run.server.agent_version }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="代码版本">
              <template v-if="run?.revision">
                r{{ run.revision.seq }}
                <span class="mono muted">{{ (run.revision.digest || '').slice(0, 12) }}</span>
                <span v-if="run.revision.git_commit" class="mono muted"> · {{ run.revision.git_commit.slice(0, 8) }}</span>
                <el-tag v-if="run.revision.source" size="small" type="info" effect="plain" style="margin-left: 4px">{{ run.revision.source }}</el-tag>
              </template>
              <span v-else>-</span>
            </el-descriptions-item>
            <el-descriptions-item label="Crawlo 版本">{{ run?.crawlo_version || '-' }}</el-descriptions-item>
            <el-descriptions-item label="运行时">{{ runtimeText }}</el-descriptions-item>
            <el-descriptions-item label="检查点">
              <el-tag v-if="run?.has_checkpoint" size="small" type="success" effect="plain">有可用断点</el-tag>
              <span v-else class="muted">{{ run?.checkpoint_enabled ? '无可用断点' : '未开启' }}</span>
            </el-descriptions-item>
            <el-descriptions-item v-if="isDistributed" label="集群命名空间">
              <span class="mono">{{ run?.crawlo_project_name || run?.project_name || '-' }}</span>
              <span v-if="run?.cluster_connection" class="muted">
                · {{ run.cluster_connection.name }}（{{ run.cluster_connection.host }}:{{ run.cluster_connection.port }}）
              </span>
            </el-descriptions-item>
            <el-descriptions-item v-if="run?.checkpoint_dir" label="检查点目录"><span class="mono">{{ run.checkpoint_dir }}</span></el-descriptions-item>
            <el-descriptions-item label="超时">{{ timeoutText }}</el-descriptions-item>
            <el-descriptions-item label="结束原因">
              {{ run?.finish_reason || '-' }}
              <el-tag v-if="run?.failure_class" size="small" type="danger" effect="plain" style="margin-left: 4px">{{ run.failure_class }}</el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="退出码">{{ run?.exit_code ?? '-' }}</el-descriptions-item>
            <el-descriptions-item label="时长">{{ fmtSeconds(liveRun.duration ?? run?.duration) }}</el-descriptions-item>
          </el-descriptions>
        </el-card>

        <el-card shadow="never" class="block">
          <template #header><span>参数</span></template>
          <div v-if="!hasParams" class="muted">无自定义参数</div>
          <el-descriptions v-else :column="1" border size="small">
            <el-descriptions-item v-if="hasObj(run?.spider_args)" label="爬虫参数（-a）">
              <div class="param-list"><code v-for="(v, k) in run.spider_args" :key="k">{{ k }}={{ fmtParam(v) }}</code></div>
            </el-descriptions-item>
            <el-descriptions-item v-if="hasObj(run?.settings)" label="设置（-s）">
              <div class="param-list"><code v-for="(v, k) in run.settings" :key="k">{{ k }}={{ fmtParam(v) }}</code></div>
            </el-descriptions-item>
            <el-descriptions-item v-if="run?.args" label="附加命令行"><code>{{ run.args }}</code></el-descriptions-item>
            <el-descriptions-item v-if="hasObj(run?.env)" label="环境变量">
              <div class="param-list"><code v-for="(v, k) in run.env" :key="k">{{ k }}={{ v }}</code></div>
            </el-descriptions-item>
            <el-descriptions-item v-if="run?.memory_limit || run?.cpu_limit" label="资源">
              <span v-if="run.memory_limit">内存 {{ run.memory_limit }}</span>
              <span v-if="run.cpu_limit" style="margin-left: 8px">CPU {{ run.cpu_limit }}</span>
            </el-descriptions-item>
          </el-descriptions>
        </el-card>

        <el-card v-if="run?.workers?.length" shadow="never" class="block">
          <template #header>
            <span>执行进程（{{ run.workers.length }}）</span>
            <el-tag v-if="run?.degraded" size="small" type="warning" style="margin-left: 8px">降级：部分 worker 失败</el-tag>
          </template>
          <el-table :data="run.workers" size="small">
            <el-table-column prop="worker_id" label="Worker" width="100" />
            <el-table-column label="服务器" min-width="150">
              <template #default="{ row }">
                <router-link v-if="row.server_id" :to="`/servers/${row.server_id}`">
                  {{ row.server_name || `#${row.server_id}` }}
                </router-link>
                <span v-else class="muted">未认领</span>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="110">
              <template #default="{ row }">
                <el-tag size="small" :type="getTaskStatusType(row.status)">{{ getTaskStatusText(row.status) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="exit_code" label="退出码" width="90" />
            <el-table-column label="日志大小" width="110">
              <template #default="{ row }">{{ fmtBytes(row.log_bytes) }}</template>
            </el-table-column>
            <el-table-column label="最近心跳" width="180">
              <template #default="{ row }">{{ formatTime(row.last_heartbeat_at) }}</template>
            </el-table-column>
            <el-table-column label="操作" width="110" fixed="right">
              <template #default="{ row }">
                <el-button size="small" type="primary" link @click="openWorkerLog(row.worker_id)">查看日志</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-tab-pane>

      <!-- ==================== 指标 ==================== -->
      <el-tab-pane label="指标" name="metrics">
        <RunMetrics :run="mergedRun" :metrics="run?.metrics" :compare="run?.compare" :live-stats="liveStats" />
      </el-tab-pane>

      <!-- ==================== 日志 ==================== -->
      <el-tab-pane label="日志" name="logs">
        <el-alert v-if="run?.has_checkpoint" type="success" :closable="false" show-icon
                  title="该运行保留有检查点（has_checkpoint），可从断点继续。" style="margin-bottom: 8px" />
        <RunLogViewer
          v-if="run"
          ref="logViewerRef"
          :run-id="taskId"
          :terminal="isTerminalStatus"
          :workers="run.workers || []"
          :has-checkpoint="!!run.has_checkpoint"
          @status="onLiveStatus"
          @stats="onLiveStats"
          @end="onStreamEnd"
          @connected="(v) => (streamConnected = v)"
        />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup>
import { ref, computed, nextTick, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { getRun, stopRun, resumeRun } from '@/api/run'
import { pauseTask, resumeTask, stopTask, retryTask } from '@/api/execution'
import { useUserStore } from '@/stores/user'
import RunMetrics from '@/components/run/RunMetrics.vue'
import RunLogViewer from '@/components/run/RunLogViewer.vue'
import { getTaskStatusType, getTaskStatusText, formatDateTime as formatTime } from '@/utils/common'
import { fmtBytes, fmtSeconds, isTerminal, triggerText } from '@/utils/run'
import { usePolling } from '@/composables/usePolling'

const route = useRoute()
const router = useRouter()
const userStore = useUserStore()
const taskId = route.params.id

const run = ref(null)
const loading = ref(false)
const actionLoading = ref(false)
const activeTab = ref(route.query.tab || 'overview')
const liveRun = ref({}) // SSE status 事件
const liveStats = ref(null) // SSE stats 快照
const streamConnected = ref(false)
const logViewerRef = ref(null)

const status = computed(() => liveRun.value.status || run.value?.status || 'pending')
const statusType = computed(() => getTaskStatusType(status.value))
const statusText = computed(() => getTaskStatusText(status.value))
const isRunning = computed(() => status.value === 'running')
const isPaused = computed(() => status.value === 'paused')
const isPending = computed(() => status.value === 'pending')
const isTerminalStatus = computed(() => isTerminal(status.value))
const canRun = computed(() => userStore.can('task:run', run.value?.team_id ?? undefined))
const mergedRun = computed(() => ({ ...(run.value || {}), ...liveRun.value }))

const isDistributed = computed(() => run.value?.distribution_mode === 'distributed' || (run.value?.worker_count || 1) > 1)
const modeText = computed(() => {
  const map = { local: '本地进程', ssh: 'SSH 节点', docker: 'Docker', agent: 'Agent' }
  if (run.value?.deploy_mode === 'agent' && !run.value?.node_id) return 'Agent v1'
  return map[run.value?.deploy_mode] || run.value?.deploy_mode || '-'
})

const targetText = computed(() => {
  const t = run.value?.target
  if (!t) return run.value?.node_id ? `旧节点 #${run.value.node_id}` : '-'
  if (t.server_id) return `指定服务器 #${t.server_id}`
  if (t.labels) return `标签 ${Object.entries(t.labels).map(([k, v]) => `${k}=${v}`).join(', ')}`
  if (t.any) return '任意服务器'
  if (t.node_id) return `旧节点 #${t.node_id}`
  return JSON.stringify(t)
})

const timeoutText = computed(() => {
  const t = run.value?.timeout_seconds
  if (t === null || t === undefined) return '-'
  return t === 0 ? '不限' : fmtSeconds(t)
})

const runtimeText = computed(() => {
  const rt = run.value?.runtime
  if (!rt) return '-'
  const parts = [rt.kind || 'venv']
  if (rt.python) parts.push(`Python ${rt.python}`)
  if (Array.isArray(rt.extras) && rt.extras.length) parts.push(`extras: ${rt.extras.join(', ')}`)
  if (rt.crawlo_version) parts.push(`crawlo ${rt.crawlo_version}`)
  if (rt.image) parts.push(`image: ${rt.image}`)
  return parts.join(' · ')
})

const hasObj = (o) => o && typeof o === 'object' && Object.keys(o).length > 0
const fmtParam = (v) => (typeof v === 'object' ? JSON.stringify(v) : String(v))
const hasParams = computed(() => {
  const r = run.value || {}
  return hasObj(r.spider_args) || hasObj(r.settings) || !!r.args || hasObj(r.env) || r.memory_limit || r.cpu_limit
})

// 时间线：优先用后端 timeline；没有时按时间字段拼出
const timeline = computed(() => {
  const r = mergedRun.value
  if (Array.isArray(run.value?.timeline) && run.value.timeline.length) {
    return run.value.timeline.map((t) => {
      if (t.key === 'running' && !t.at && r.started_at) return { ...t, at: r.started_at }
      if (t.key === 'finished' && !t.at && r.finished_at) return { ...t, at: r.finished_at }
      return t
    })
  }
  return [
    { key: 'queued', label: '排队', at: r.queued_at || r.created_at },
    { key: 'claimed', label: '领取', at: r.claimed_at },
    { key: 'running', label: '运行', at: r.started_at },
    { key: 'finished', label: '结束', at: r.finished_at }
  ]
})
const timelineActive = computed(() => {
  let idx = 0
  timeline.value.forEach((t, i) => { if (t.at) idx = i + 1 })
  return idx
})
const stepStatus = (i) => {
  const t = timeline.value[i]
  if (t.key === 'finished' && t.at) {
    if (status.value === 'success') return 'success'
    if (['failed', 'timeout', 'lost'].includes(status.value)) return 'error'
    return 'finish'
  }
  if (t.at) return 'success'
  if (i === timelineActive.value && !isTerminalStatus.value) return 'process'
  return 'wait'
}

const loadDetail = async () => {
  loading.value = true
  try {
    run.value = await getRun(taskId)
    // 详情为准：清掉已过期的实时状态（保留更新的 duration 估算由详情接口给出）
    liveRun.value = {}
    if (isTerminal(run.value?.status)) liveStats.value = null
  } catch (error) {
    /* 错误提示由请求拦截器统一给出 */
  } finally {
    loading.value = false
  }
}

const onLiveStatus = (data) => {
  const prev = status.value
  liveRun.value = { ...liveRun.value, ...data }
  if (data.status && data.status !== prev && isTerminal(data.status)) {
    // 终态：稍后会收到 end；这里先刷新一次详情（指标、对比、时间线）
    loadDetail()
  }
}
const onLiveStats = (data) => { liveStats.value = data }
const onStreamEnd = () => { loadDetail() }

const runAction = async (fn, successMsg) => {
  actionLoading.value = true
  try {
    await fn(taskId)
    ElMessage.success(successMsg)
    await loadDetail()
  } catch (error) {
    /* 错误提示由请求拦截器统一给出 */
  } finally {
    actionLoading.value = false
  }
}

const handlePause = () => runAction(pauseTask, isDistributed.value ? '已请求集群暂停' : '任务已暂停')
const handleResume = () => runAction(resumeTask, isDistributed.value ? '已请求集群恢复' : '任务已恢复')
const openWorkerLog = async (workerId) => {
  activeTab.value = 'logs'
  await nextTick()
  logViewerRef.value?.selectWorker?.(workerId)
}
const handleStop = async () => {
  try {
    await ElMessageBox.confirm('确定要停止该任务吗？', '停止任务', { type: 'warning' })
  } catch {
    return
  }
  await runAction(stopTask, '停止请求已发送')
}
const handleStopCheckpoint = async () => {
  try {
    await ElMessageBox.confirm(
      '将向爬虫发送 SIGINT 优雅关闭并保存检查点，运行结束后可“从断点继续”。确定吗？',
      '停止并保留断点', { type: 'warning', confirmButtonText: '停止并保留断点', cancelButtonText: '取消' })
  } catch {
    return
  }
  await runAction((id) => stopRun(id, true), '停止并保留断点请求已发送')
}
const handleResumeFromCheckpoint = async () => {
  actionLoading.value = true
  try {
    const res = await resumeRun(taskId)
    ElMessage.success('已创建续跑任务')
    const newId = res?.id || res?.task_id
    if (newId && String(newId) !== String(taskId)) router.push(`/tasks/${newId}`)
    else await loadDetail()
  } catch (error) {
    /* 错误提示由请求拦截器统一给出 */
  } finally {
    actionLoading.value = false
  }
}
const handleRetry = async () => {
  actionLoading.value = true
  try {
    const res = await retryTask(taskId)
    ElMessage.success('重试已提交')
    const newId = res?.task_id || res?.id
    if (newId && String(newId) !== String(taskId)) router.push(`/tasks/${newId}`)
    else await loadDetail()
  } catch (error) {
    /* 错误提示由请求拦截器统一给出 */
  } finally {
    actionLoading.value = false
  }
}

const goSpider = () => {
  if (run.value?.spider_id) router.push(`/spiders/${run.value.spider_id}`)
}

// 兜底轮询：事件流未连接（关闭了实时跟随 / 代理不支持 / 重连中）且运行未结束时，每 10 秒刷新详情。
// 只刷新详情（getRun），日志始终走 SSE（RunLogViewer），不轮询日志
const fallbackPolling = usePolling(() => {
  if (!isTerminalStatus.value && !streamConnected.value && !loading.value) return loadDetail()
}, 10000, { immediate: false, autoStart: false })

onMounted(async () => {
  await loadDetail()
  fallbackPolling.start()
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
.detail-tabs {
  margin-top: 12px;
}
.block {
  margin-bottom: 12px;
}
.muted {
  color: var(--cp-text-secondary);
  font-size: 12px;
}
.mono {
  font-family: 'SF Mono', Menlo, Consolas, monospace;
}
.param-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.param-list code,
code {
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
  background: var(--cp-fill-light, rgba(0, 0, 0, 0.04));
  padding: 1px 6px;
  border-radius: 4px;
  word-break: break-all;
}
</style>
