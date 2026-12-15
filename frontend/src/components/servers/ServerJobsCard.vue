<template>
  <el-card shadow="hover">
    <template #header>
      <div class="head">
        <span>安装 / 升级 / 诊断作业</span>
        <el-button size="small" text @click="load">刷新</el-button>
      </div>
    </template>
    <el-empty v-if="!jobs.length" description="暂无作业" :image-size="60" />
    <el-table v-else :data="jobs" size="small" highlight-current-row @current-change="select">
      <el-table-column prop="id" label="#" width="60" />
      <el-table-column label="类型" width="70">
        <template #default="{ row }">{{ JOB_TYPES[row.type] || row.type }}</template>
      </el-table-column>
      <el-table-column label="状态" width="90">
        <template #default="{ row }">
          <el-tag size="small" :type="(JOB_STATUS[row.status] || {}).type">{{ (JOB_STATUS[row.status] || {}).label || row.status }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="message" label="结果" min-width="200" show-overflow-tooltip />
      <el-table-column label="开始" width="160">
        <template #default="{ row }">{{ formatDateTime(row.started_at || row.created_at) }}</template>
      </el-table-column>
    </el-table>
    <div v-if="current" class="log-box">
      <div class="log-head">作业 #{{ current.id }} 日志 <span v-if="isActive(current)" class="sub">（自动刷新中）</span></div>
      <pre class="log">{{ current.log || '（暂无日志）' }}</pre>
    </div>
  </el-card>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { notifyError } from '@/api/request'
import { getServerJob, getServerJobs } from '@/api/server'
import { formatDateTime } from '@/utils/common'
import { JOB_STATUS, JOB_TYPES } from '@/utils/serverState'

const props = defineProps({ serverId: { type: [String, Number], required: true } })
const emit = defineEmits(['finished'])

const jobs = ref([])
const current = ref(null)
let timer = null
const isActive = (j) => j && ['pending', 'running'].includes(j.status)

const load = async (focusId) => {
  try {
    const res = await getServerJobs(props.serverId, { limit: 20 })
    jobs.value = res.items || []
    const id = focusId || current.value?.id || jobs.value[0]?.id
    if (id) await loadJob(id)
  } catch (error) {
    notifyError(error, '加载作业失败')
  }
  schedule()
}

const loadJob = async (id) => {
  const prev = current.value
  current.value = await getServerJob(props.serverId, id)
  if (prev && prev.id === id && isActive(prev) && !isActive(current.value)) emit('finished', current.value)
}

const select = (row) => {
  if (row) loadJob(row.id)
}

const schedule = () => {
  clearTimeout(timer)
  if (jobs.value.some(isActive) || isActive(current.value)) timer = setTimeout(() => load(), 2000)
}

onMounted(() => load())
onBeforeUnmount(() => clearTimeout(timer))
defineExpose({ load })
</script>

<style scoped>
.head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.sub {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.log-box {
  margin-top: 12px;
}
.log-head {
  font-size: 13px;
  margin-bottom: 6px;
}
.log {
  background: #1e1e1e;
  color: #d4d4d4;
  padding: 10px;
  border-radius: 6px;
  max-height: 320px;
  overflow: auto;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
