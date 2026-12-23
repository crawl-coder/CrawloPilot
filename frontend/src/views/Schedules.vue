<template>
  <div class="schedules-page">
    <!-- 筛选栏 -->
    <div class="page-toolbar">
      <div class="filters">
        <el-select
          v-model="filters.enabled"
          placeholder="全部状态"
          clearable
          style="width: 140px"
          @change="loadSchedules"
        >
          <el-option label="已启用" :value="true" />
          <el-option label="已停用" :value="false" />
        </el-select>
        <el-button type="primary" :loading="loading" @click="loadSchedules">
          <el-icon><Refresh /></el-icon>&nbsp;刷新
        </el-button>
        <el-button v-if="canWriteAny" type="success" @click="openCreate">
          <el-icon><Plus /></el-icon>&nbsp;新建定时任务
        </el-button>
      </div>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="一个爬虫可配置多条定时任务；创建/编辑可在爬虫表单，也可在此新建"
        style="flex: 1; margin-left: 16px"
      />
    </div>

    <!-- 调度列表 -->
    <el-card shadow="never" class="table-card">
      <el-table v-loading="loading" :data="pagedSchedules" empty-text="暂无定时任务">
        <el-table-column label="爬虫 / 项目" min-width="170">
          <template #default="{ row }">
            <el-link type="primary" @click="goSpider(row)">{{ row.spider_name }}</el-link>
            <div class="sub-project">{{ projectName(row.project_id) }}</div>
          </template>
        </el-table-column>

        <el-table-column label="触发方式" width="90">
          <template #default="{ row }">
            <el-tag :type="typeTagType(row.schedule_type)" size="small">
              {{ typeText(row.schedule_type) }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="目标" min-width="110" show-overflow-tooltip>
          <template #default="{ row }">{{ formatTarget(row) }}</template>
        </el-table-column>

        <el-table-column label="触发配置" min-width="130">
          <template #default="{ row }">
            <span v-if="row.schedule_type === 'cron'" class="mono">{{ row.cron_expr }}</span>
            <span v-else-if="row.schedule_type === 'interval'">
              每 {{ formatInterval(row.interval_seconds) }}
            </span>
            <span v-else-if="row.schedule_type === 'once'">
              {{ formatDateTime(row.run_at) }}
            </span>
          </template>
        </el-table-column>


        <!-- 下次 / 上次运行与最近结果合为一列，避免表格超出常见屏宽、被固定的操作列遮住 -->
        <el-table-column label="运行" width="230">
          <template #default="{ row }">
            <div class="time-line">
              <span class="time-label">下次</span>
              <span v-if="row.enabled && (row.next_fire_at || row.next_run_time)">{{ formatDateTime(row.next_fire_at || row.next_run_time) }}</span>
              <span v-else>-</span>
            </div>
            <div class="time-line">
              <span class="time-label">上次</span>
              <span v-if="row.last_run_at">{{ formatDateTime(row.last_run_at) }}</span>
              <span v-else>-</span>
              <el-tag v-if="row.last_run_status" :type="statusTagType(row.last_run_status)" size="small" class="last-status">
                {{ statusText(row.last_run_status) }}
              </el-tag>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="策略" width="110">
          <template #default="{ row }">
            <el-tag size="small" type="info" class="policy-tag">
              {{ overlapText(row.overlap_policy) }}
            </el-tag>
            <el-tag size="small" :type="row.misfire_policy === 'run_once' ? 'warning' : 'info'" class="policy-tag">
              {{ misfireText(row.misfire_policy) }}
            </el-tag>
          </template>
        </el-table-column>


        <el-table-column label="状态" width="70">
          <template #default="{ row }">
            <el-switch
              :model-value="row.enabled"
              :disabled="!canWrite(row)"
              :loading="togglingId === row.id"
              @change="toggle(row)"
            />
          </template>
        </el-table-column>

        <el-table-column label="操作" width="250" fixed="right">
          <template #default="{ row }">
            <div class="row-actions">
              <template v-if="canWrite(row)">
                <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
                <el-button link type="success" @click="runNow(row)">
                  运行
                </el-button>
                <el-button link type="danger" @click="remove(row)">
                  删除
                </el-button>
              </template>
              <el-button link type="primary" @click="showFires(row)">记录</el-button>
              <el-button link type="primary" @click="showHistory(row)">历史</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
      <Pagination
        v-if="schedules.length > pageSize"
        v-model:current-page="currentPage"
        v-model:page-size="pageSize"
        :total="schedules.length"
        :page-sizes="[10, 20, 50, 100]"
        @change="onPageChange"
      />
    </el-card>

    <!-- 新建/编辑定时任务对话框 -->
    <ScheduleFormDialog
      v-model="createVisible"
      :schedule="editingSchedule"
      :projects="projectOptions"
      :spiders="spiderOptions"
      :servers="serverOptions"
      :nodes="nodeOptions"
      @saved="loadSchedules"
    />

    <!-- 触发记录抽屉（运行 / 跳过 / 失败及原因，分页） -->
    <ScheduleFiresDrawer v-model="firesVisible" :schedule="firesSchedule" />

    <!-- 运行历史抽屉 -->
    <el-drawer
      v-model="historyVisible"
      :title="`运行历史 - ${historySchedule?.spider_name || ''}`"
      size="560px"
    >
      <el-table v-loading="historyLoading" :data="history" empty-text="暂无运行记录">
        <el-table-column prop="id" label="任务ID" width="80" />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)" size="small">
              {{ statusText(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="开始时间" width="170">
          <template #default="{ row }">{{ formatDateTime(row.started_at) }}</template>
        </el-table-column>
        <el-table-column label="时长" width="90">
          <template #default="{ row }">
            {{ row.duration != null ? `${Number(row.duration).toFixed(1)}s` : '-' }}
          </template>
        </el-table-column>
      </el-table>
    </el-drawer>
  </div>
</template>

<script setup>
import { fetchAllPages } from '@/utils/pagination'
import { ref, reactive, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { errorDetail, notifyError } from '@/api/request'
import { useUserStore } from '@/stores/user'
import { Refresh, Plus } from '@element-plus/icons-vue'
import {
  getSchedules, enableSchedule, disableSchedule,
  runScheduleNow, deleteSchedule, getScheduleHistory
} from '@/api/schedule'
import { formatDateTime } from '@/utils/common'
import { getSpiders } from '@/api/spider'
import { getNodes } from '@/api/node'
import { getServers } from '@/api/server'
import { getProjects } from '@/api/project'
import Pagination from '@/components/Pagination.vue'
import ScheduleFormDialog from '@/components/schedule/ScheduleFormDialog.vue'
import ScheduleFiresDrawer from '@/components/schedule/ScheduleFiresDrawer.vue'

// 按权限隐藏写操作（界面提示；真正的鉴权在后端）。调度没有返回 team_id 时按当前团队判断
const userStore = useUserStore()
const canWrite = (row) => userStore.can('schedule:write', row?.team_id ?? undefined)
const canWriteAny = computed(() => userStore.can('schedule:write'))

const router = useRouter()
const loading = ref(false)
const schedules = ref([])
const filters = reactive({ enabled: undefined })
const currentPage = ref(1)
const pageSize = ref(20)

const togglingId = ref(null)
const historyVisible = ref(false)
const historyLoading = ref(false)
const history = ref([])
const historySchedule = ref(null)

const firesVisible = ref(false)
const firesSchedule = ref(null)

// 选项（表单下拉 + 列表"目标"列显示服务器 / 旧节点名称）
const spiderOptions = ref([])
const projectOptions = ref([])
// 不同项目可以有同名爬虫：列表里同时显示项目名
const projectNames = computed(() => new Map(projectOptions.value.map((p) => [p.id, p.name])))
const projectName = (id) => (id == null ? '—' : projectNames.value.get(id) || `#${id}`)
const nodeOptions = ref([])
const serverOptions = ref([])

const createVisible = ref(false)
const editingSchedule = ref(null)

const pagedSchedules = computed(() => {
  const start = (currentPage.value - 1) * pageSize.value
  return schedules.value.slice(start, start + pageSize.value)
})

const loadOptions = async () => {
  try {
    const [spiders, nodes, projects, servers] = await Promise.all([
      fetchAllPages(getSpiders),
      getNodes(),
      fetchAllPages(getProjects),
      getServers({ limit: 200 })
    ])
    const items = spiders?.items ?? spiders ?? []
    spiderOptions.value = Array.isArray(items) ? items : []
    nodeOptions.value = Array.isArray(nodes) ? nodes.filter(n => n.status === 'online') : []
    const projItems = projects?.items ?? projects ?? []
    projectOptions.value = Array.isArray(projItems) ? projItems : []
    serverOptions.value = Array.isArray(servers?.items) ? servers.items : []
  } catch (error) {
    ElMessage.warning('加载爬虫/节点/服务器列表失败：' + (error.response?.data?.detail || error.message))
  }
}

const openCreate = () => {
  editingSchedule.value = null
  createVisible.value = true
}

const openEdit = (row) => {
  editingSchedule.value = row
  createVisible.value = true
}

const loadSchedules = async () => {
  loading.value = true
  try {
    const params = { limit: 200 }
    if (filters.enabled !== undefined && filters.enabled !== null) {
      params.enabled = filters.enabled
    }
    const teamId = useUserStore().currentTeamId
    if (teamId) params.team_id = teamId   // 按当前团队过滤
    schedules.value = await getSchedules(params)
    if (currentPage.value > 1 && (currentPage.value - 1) * pageSize.value >= schedules.value.length) {
      currentPage.value = 1
    }
  } catch (error) {
    notifyError(error, '加载定时任务失败')
  } finally {
    loading.value = false
  }
}

const onPageChange = () => {
  // 分页由 pagedSchedules 计算，无需重新请求
}

const toggle = async (row) => {
  togglingId.value = row.id
  try {
    if (row.enabled) {
      await disableSchedule(row.id)
      ElMessage.success('已停用')
    } else {
      await enableSchedule(row.id)
      ElMessage.success('已启用')
    }
    await loadSchedules()
  } catch (error) {
    notifyError(error, '操作失败')
  } finally {
    togglingId.value = null
  }
}

const runNow = async (row) => {
  try {
    const resp = await runScheduleNow(row.id, { silent: true })
    const runId = resp?.run_id || resp?.task_id
    ElMessage.success(runId ? `已触发立即执行（运行 #${runId}）` : '已触发立即执行')
  } catch (error) {
    // 明确展示后端拒绝原因（如重叠策略 / 并发守卫 409、目标不可用 400）
    ElMessage.error(errorDetail(error, '立即执行失败'))
  }
}

const showFires = (row) => {
  firesSchedule.value = row
  firesVisible.value = true
}

const remove = async (row) => {
  try {
    await ElMessageBox.confirm(`确定删除 ${row.spider_name} 的定时任务吗？`, '删除确认', {
      type: 'warning'
    })
  } catch {
    return
  }
  try {
    await deleteSchedule(row.id)
    ElMessage.success('已删除')
    await loadSchedules()
  } catch (error) {
    notifyError(error, '删除失败')
  }
}

const showHistory = async (row) => {
  historySchedule.value = row
  historyVisible.value = true
  historyLoading.value = true
  try {
    history.value = await getScheduleHistory(row.id)
  } catch (error) {
    notifyError(error, '加载历史失败')
    history.value = []
  } finally {
    historyLoading.value = false
  }
}


const goSpider = (row) => {
  if (row.spider_id) router.push(`/spiders/${row.spider_id}`)
}

const typeText = (t) => ({ cron: 'Cron', interval: '间隔', once: '一次' }[t] || t)
const typeTagType = (t) => ({ cron: 'primary', interval: 'success', once: 'warning' }[t] || 'info')
const overlapText = (p) => ({ skip: '重叠跳过', queue: '排队一个', allow: '允许并行' }[p] || p || '重叠跳过')
const misfireText = (p) => ({ skip: '错过跳过', run_once: '补跑一次' }[p] || p || '错过跳过')
const statusText = (s) => ({
  success: '成功', failed: '失败', cancelled: '已取消', timeout: '超时', stopping: '停止中', lost: '失联',
  running: '运行中', pending: '待执行', skipped: '跳过'
}[s] || s || '-')
const statusTagType = (s) => ({
  success: 'success', failed: 'danger', cancelled: 'info', timeout: 'warning', stopping: 'warning', lost: 'danger',
  running: 'warning', pending: 'info', skipped: 'info'
}[s] || 'info')

const formatInterval = (seconds) => {
  if (!seconds) return '-'
  if (seconds % 3600 === 0) return `${seconds / 3600} 小时`
  if (seconds % 60 === 0) return `${seconds / 60} 分钟`
  return `${seconds} 秒`
}

const formatTarget = (row) => {
  const target = row.target
  if (target?.server_id != null) {
    const s = serverOptions.value.find((x) => x.id === target.server_id)
    return s ? `服务器：${s.name}` : `服务器 #${target.server_id}`
  }
  if (target?.labels && Object.keys(target.labels).length) {
    return '标签：' + Object.entries(target.labels).map(([k, v]) => `${k}=${v}`).join(', ')
  }
  if (target?.any) return '任意服务器'
  if (row.node_id != null) {
    const n = nodeOptions.value.find((x) => x.id === row.node_id)
    return n ? `旧节点：${n.name}` : `旧节点 #${row.node_id}`
  }
  return '本地'
}

onMounted(() => {
  loadSchedules()
  loadOptions()
})
</script>

<style scoped>
.schedules-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.page-toolbar {
  display: flex;
  align-items: center;
}
.filters {
  display: flex;
  gap: 8px;
}
.table-card :deep(.el-table) {
  width: 100%;
}
.row-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}
.row-actions .el-button {
  margin-left: 0;
  padding: 4px 8px;
}
.nowrap {
  white-space: nowrap;
}
.mono {
  font-family: var(--cp-mono-font, 'SF Mono', Menlo, Consolas, monospace);
  font-size: 12px;
}
.sub-project {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  line-height: 1.4;
}
.time-line {
  font-size: 12px;
  line-height: 1.7;
  white-space: nowrap;
}
.time-label {
  color: var(--el-text-color-secondary);
  margin-right: 6px;
}
.last-status {
  margin-left: 6px;
}
.policy-tag {
  display: table;
  margin: 2px 0;
}
</style>
