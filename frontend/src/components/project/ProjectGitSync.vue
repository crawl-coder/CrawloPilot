<template>
  <!-- 同步作业对话框（轮询展示日志） -->
  <el-dialog v-model="jobDialogVisible" :title="`Git 同步作业${job ? ' #' + job.id : ''}`" width="640px">
    <template v-if="job">
      <div class="job-head">
        <el-tag :type="jobStatusMeta(job.status).type">{{ jobStatusMeta(job.status).label }}</el-tag>
        <span class="job-msg">{{ job.message || (job.status === 'running' ? '同步中…' : '') }}</span>
      </div>
      <div v-if="job.status === 'failed' || isJobActive(job)" class="job-progress">
        <el-progress v-if="isJobActive(job)" :percentage="syncProgress" :indeterminate="true" :duration="2" />
      </div>
      <pre class="job-log">{{ job.log || '（暂无日志）' }}</pre>
    </template>
    <template #footer>
      <el-button @click="jobDialogVisible = false">{{ isJobActive(job) ? '后台继续（关闭）' : '关闭' }}</el-button>
    </template>
  </el-dialog>

  <!-- 同步作业记录 -->
  <el-dialog v-model="jobsVisible" title="同步作业记录" width="760px">
    <el-table :data="jobs" size="small" border empty-text="暂无作业记录">
      <el-table-column prop="id" label="ID" width="70" />
      <el-table-column prop="type" label="类型" width="90" />
      <el-table-column label="状态" width="100">
        <template #default="{ row }">
          <el-tag size="small" :type="jobStatusMeta(row.status).type">{{ jobStatusMeta(row.status).label }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="message" label="消息" min-width="200" show-overflow-tooltip />
      <el-table-column label="创建时间" width="165">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="90">
        <template #default="{ row }">
          <el-button size="small" @click="showJob(row)">查看日志</el-button>
        </template>
      </el-table-column>
    </el-table>
  </el-dialog>
</template>

<script setup>
// Git 同步：发起同步作业、轮询作业状态（usePolling）、作业日志 / 作业记录对话框。
// 同步状态通过 v-model:syncing / v-model:job 交给父组件（代码 / 版本页签的按钮与摘要要用）；
// 作业结束后触发 finished，父组件刷新项目、版本与爬虫
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { notifyError } from '@/api/request'
import { syncProject, getProjectJob, listProjectJobs } from '@/api/revision'
import { formatDateTime } from '@/utils/common'
import { usePolling } from '@/composables/usePolling'
import { jobStatusMeta, isJobActive } from './projectHelpers'

const props = defineProps({
  projectId: { type: [String, Number], required: true },
  project: { type: Object, default: null }
})
const emit = defineEmits(['finished'])
const syncing = defineModel('syncing', { type: Boolean, default: false })
const job = defineModel('job', { type: Object, default: null })

const jobDialogVisible = ref(false)
const jobsVisible = ref(false)
const jobs = ref([])
const syncProgress = ref(0)
let syncingJobId = null

const stopPolling = () => {
  jobPolling.stop()
  progressPolling.stop()
}

const pollSyncJob = async () => {
  if (!syncingJobId) return
  try {
    const current = await getProjectJob(props.projectId, syncingJobId, { silent: true })
    job.value = current
    if (isJobActive(current)) return
    stopPolling()
    syncing.value = false
    syncingJobId = null
    if (current.status === 'succeeded') {
      ElMessage.success(`${current.message || 'Git 同步完成'}（新版本需在「版本」页发布为当前版本）`)
    } else if (current.status === 'failed') {
      ElMessage.error(current.message || 'Git 同步失败')
    }
    emit('finished')
  } catch (error) {
    stopPolling()
    syncing.value = false
    syncingJobId = null
    notifyError(error, '查询同步作业失败')
  }
}

// 作业状态轮询（1.5 秒）；进度条模拟递增（0.8 秒一步，最多到 95%）。卸载时自动清理
const jobPolling = usePolling(pollSyncJob, 1500, { immediate: false, autoStart: false })
const progressPolling = usePolling(() => {
  if (syncProgress.value < 95) syncProgress.value += 5
}, 800, { immediate: false, autoStart: false })

const sync = async () => {
  const p = props.project
  if (!p || p.source_type !== 'git' || !p.git_url) {
    ElMessage.warning('项目不是 Git 代码源或未配置 Git 仓库地址')
    return
  }
  if (syncing.value && syncingJobId) {
    jobDialogVisible.value = true
    return
  }
  syncing.value = true
  syncProgress.value = 0
  try {
    const started = await syncProject(props.projectId)
    job.value = started
    syncingJobId = started.id
    jobDialogVisible.value = true
    if (isJobActive(started)) {
      progressPolling.start()
      jobPolling.start()
    } else {
      syncing.value = false
    }
  } catch (error) {
    syncing.value = false
    notifyError(error, '发起同步失败')
  }
}

const showJob = (row) => {
  job.value = row
  jobDialogVisible.value = true
}

const openJobs = async () => {
  jobsVisible.value = true
  jobs.value = []
  try {
    const res = await listProjectJobs(props.projectId, { limit: 20 })
    jobs.value = res.items || []
  } catch (error) {
    notifyError(error, '加载作业记录失败')
  }
}

defineExpose({ sync, openJobs })
</script>

<style scoped>
.job-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.job-msg {
  color: var(--cp-text-secondary, #909399);
  font-size: 12px;
}
.job-progress {
  margin-bottom: 8px;
}
.job-log {
  margin: 0;
  padding: 12px;
  max-height: 320px;
  overflow: auto;
  background: #1e1e1e;
  color: #d4d4d4;
  border-radius: 6px;
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
