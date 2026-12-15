<template>
  <div class="dead-letters">
    <div class="page-header">
      <h3>死信管理</h3>
      <div class="filters">
        <el-select v-model="filters.cluster_connection_id" placeholder="集群连接" size="small" style="width: 230px"
                   :loading="loadingConnections" @change="onConnectionChange">
          <el-option v-for="c in connections" :key="c.id" :value="c.id"
                     :label="`${c.name}（${c.host || '?'}:${c.port || '?'}）`" />
        </el-select>
        <el-input v-model="filters.project" size="small" clearable placeholder="项目名（PROJECT_NAME）" style="width: 170px"
                  @keyup.enter="query" />
        <el-input v-model="filters.spider" size="small" clearable placeholder="爬虫名" style="width: 150px"
                  @keyup.enter="query" />
        <el-button type="primary" size="small" :loading="loadingStats" @click="query">查询</el-button>
        <el-button size="small" :loading="loadingMessages" @click="loadMessages">刷新</el-button>
        <el-button v-if="canManageConnections" size="small" @click="openConnDialog()">管理连接</el-button>
      </div>
    </div>

    <el-alert v-if="!connections.length && !loadingConnections" type="info" :closable="false" show-icon
              style="margin-bottom: 12px"
              title="还没有可用的集群连接：请由团队 maintainer 或平台管理员先创建集群连接（Redis 地址加密保存，界面只显示主机与端口）。" />

    <el-card shadow="never" class="block">
      <template #header>
        <div class="card-head">
          <span>统计</span>
          <span class="muted">{{ filters.project ? `项目 ${filters.project}${filters.spider ? ' / ' + filters.spider : ''}` : '全部项目' }}</span>
        </div>
      </template>
      <el-descriptions :column="4" border size="small">
        <el-descriptions-item label="死信总数">{{ stats.total_dead }}</el-descriptions-item>
        <el-descriptions-item label="任务流消息数">{{ stats.total_tasks }}</el-descriptions-item>
        <el-descriptions-item label="Pending">{{ stats.total_pending }}</el-descriptions-item>
        <el-descriptions-item label="群组数">{{ streams.length }}</el-descriptions-item>
      </el-descriptions>
      <el-table v-loading="loadingStats" :data="streams" size="small" style="margin-top: 12px" empty-text="暂无死信流">
        <el-table-column prop="project" label="项目（PROJECT_NAME）" min-width="150" />
        <el-table-column label="爬虫" min-width="140">
          <template #default="{ row }">{{ row.spider || '-' }}</template>
        </el-table-column>
        <el-table-column prop="dead_count" label="死信数" width="100">
          <template #default="{ row }">
            <el-tag :type="row.dead_count > 0 ? 'danger' : 'info'" size="small">{{ row.dead_count }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="task_count" label="任务流" width="100" />
        <el-table-column prop="pending" label="Pending" width="100" />
        <el-table-column label="操作" width="110">
          <template #default="{ row }">
            <el-button size="small" type="primary" link @click="selectStream(row)">查看死信</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>
        <div class="card-head">
          <span>死信消息{{ filters.spider ? ` - ${filters.project} / ${filters.spider}` : '' }}（共 {{ total }} 条）</span>
          <div class="actions">
            <el-button v-if="canRetry" size="small" type="warning" :loading="acting"
                       :disabled="!selectedIds.length" @click="handleRetrySelected">重试选中</el-button>
            <el-button v-if="canRetry" size="small" type="warning" plain :loading="acting"
                       :disabled="!filters.project || !filters.spider" @click="handleRetryAll">重试全部（最近 100）</el-button>
            <el-button v-if="canDiscard" size="small" type="danger" plain :loading="acting"
                       :disabled="!selectedIds.length" @click="handleDiscardSelected">丢弃选中</el-button>
          </div>
        </div>
      </template>
      <el-table v-loading="loadingMessages" :data="messages" size="small" stripe
                empty-text="暂无死信消息（请选择集群连接、项目名与爬虫名）" @selection-change="onSelectionChange">
        <el-table-column v-if="canRetry || canDiscard" type="selection" width="44" />
        <el-table-column prop="id" label="消息 ID" width="150" />
        <el-table-column label="URL" min-width="260" show-overflow-tooltip>
          <template #default="{ row }">
            <el-link v-if="row.url" type="primary" :href="row.url" target="_blank" rel="noopener noreferrer">{{ row.url }}</el-link>
            <span v-else class="muted">-</span>
          </template>
        </el-table-column>
        <el-table-column prop="retry_count" label="重试次数" width="90" />
        <el-table-column label="错误" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ row.error || '-' }}</template>
        </el-table-column>
        <el-table-column label="时间" width="190">
          <template #default="{ row }">{{ formatTime(row.time || row.dead_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="170" fixed="right">
          <template #default="{ row }">
            <el-button v-if="canRetry" size="small" type="primary" link :loading="acting" @click="handleRetryOne(row)">重试</el-button>
            <el-button v-if="canDiscard" size="small" type="danger" link :loading="acting" @click="handleDiscardOne(row)">丢弃</el-button>
          </template>
        </el-table-column>
      </el-table>
      <Pagination v-model:current-page="page" v-model:page-size="pageSize" :total="total"
                  :page-sizes="[10, 20, 50, 100]" @change="loadMessages" />
    </el-card>

    <!-- 集群连接管理 -->
    <el-dialog v-model="connDialogVisible" :title="editingConnId ? '编辑集群连接' : '新建集群连接'" width="600px">
      <el-form :model="connForm" label-width="110px">
        <el-form-item label="名称" required>
          <el-input v-model="connForm.name" maxlength="128" />
        </el-form-item>
        <el-form-item label="归属" required>
          <el-select v-model="connForm.team_id" style="width: 100%">
            <el-option v-for="t in teamOptions" :key="t.id" :label="t.name" :value="t.id" />
            <el-option v-if="userStore.isAdmin" label="平台级（仅管理员）" :value="0" />
          </el-select>
        </el-form-item>
        <el-form-item label="Redis 地址" :required="!editingConnId">
          <el-input v-model="connForm.redis_url" placeholder="redis://[:password@]host:6379/0 或 rediss://..." clearable />
          <div class="hint">只写不读：加密落库；列表只显示主机与端口，不回显密码。{{ editingConnId ? '留空保持不变' : '' }}</div>
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="connForm.description" type="textarea" :rows="2" maxlength="512" />
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="connForm.is_active" />
        </el-form-item>
      </el-form>
      <el-table :data="connections" size="small" style="margin-top: 8px" empty-text="暂无连接">
        <el-table-column prop="name" label="名称" min-width="120" />
        <el-table-column label="归属" width="100">
          <template #default="{ row }">{{ row.team_id ? teamName(row.team_id) : '平台级' }}</template>
        </el-table-column>
        <el-table-column label="主机:端口" min-width="150">
          <template #default="{ row }">{{ row.host || '?' }}:{{ row.port || '?' }}</template>
        </el-table-column>
        <el-table-column label="启用" width="70">
          <template #default="{ row }">
            <el-tag size="small" :type="row.is_active ? 'success' : 'info'">{{ row.is_active ? '是' : '否' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="130">
          <template #default="{ row }">
            <template v-if="canEditConn(row)">
              <el-button size="small" link type="primary" @click="openConnDialog(row)">编辑</el-button>
              <el-button size="small" link type="danger" @click="handleDeleteConn(row)">删除</el-button>
            </template>
          </template>
        </el-table-column>
      </el-table>
      <template #footer>
        <el-button @click="connDialogVisible = false">关闭</el-button>
        <el-button type="primary" :loading="savingConn" @click="submitConn">{{ editingConnId ? '保存' : '创建' }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useUserStore } from '@/stores/user'
import Pagination from '@/components/Pagination.vue'
import { notifyError } from '@/api/request'
import { formatDateTime } from '@/utils/common'
import {
  listClusterConnections, createClusterConnection, updateClusterConnection, deleteClusterConnection,
} from '@/api/cluster-connection'
import {
  listDeadLetterStreams, listDeadLetterMessages, retryDeadLetters, discardDeadLetters,
} from '@/api/dead-letter'

const userStore = useUserStore()
const teamOptions = computed(() => userStore.teams || [])
const canManageConnections = computed(() => userStore.isAdmin || userStore.canAny('credential:write'))
const canEditConn = (row) => (row?.team_id ? userStore.can('credential:write', row.team_id)
  : userStore.can('platform:credentials'))
const canRetry = computed(() => userStore.canAny('task:run'))
const canDiscard = computed(() => userStore.canAny('task:delete'))

const connections = ref([])
const loadingConnections = ref(false)
const streams = ref([])
const loadingStats = ref(false)
const messages = ref([])
const loadingMessages = ref(false)
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const selectedIds = ref([])
const acting = ref(false)
const filters = reactive({ cluster_connection_id: null, project: '', spider: '' })
const stats = reactive({ total_dead: 0, total_tasks: 0, total_pending: 0 })

const teamName = (id) => teamOptions.value.find((t) => Number(t.id) === Number(id))?.name || `团队#${id}`
const formatTime = (v) => {
  if (!v) return '-'
  const num = Number(v)
  if (!Number.isNaN(num) && String(v).trim() !== '' && /^\d+(\.\d+)?$/.test(String(v))) {
    return formatDateTime(new Date(num * 1000))
  }
  return formatDateTime(v)
}

const loadConnections = async () => {
  loadingConnections.value = true
  try {
    const res = await listClusterConnections()
    connections.value = Array.isArray(res) ? res : []
    if (filters.cluster_connection_id && !connections.value.some((c) => c.id === filters.cluster_connection_id)) {
      filters.cluster_connection_id = null
    }
    if (!filters.cluster_connection_id && connections.value.length) {
      const active = connections.value.find((c) => c.is_active) || connections.value[0]
      filters.cluster_connection_id = active.id
    }
  } catch (e) {
    connections.value = []
  } finally {
    loadingConnections.value = false
  }
}

const onConnectionChange = () => {
  stats.total_dead = 0
  stats.total_tasks = 0
  stats.total_pending = 0
  streams.value = []
  messages.value = []
  total.value = 0
  loadStreams()
}

const loadStreams = async () => {
  if (!filters.cluster_connection_id) return
  loadingStats.value = true
  try {
    const params = { cluster_connection_id: filters.cluster_connection_id }
    if (filters.project?.trim()) params.project = filters.project.trim()
    if (filters.spider?.trim()) params.spider = filters.spider.trim()
    const res = await listDeadLetterStreams(params)
    streams.value = res.items || []
    stats.total_dead = res.total_dead || 0
    stats.total_tasks = res.total_tasks || 0
    stats.total_pending = res.total_pending || 0
  } catch (e) {
    streams.value = []
    stats.total_dead = 0
    stats.total_tasks = 0
    stats.total_pending = 0
    notifyError(e, '加载死信统计失败')
  } finally {
    loadingStats.value = false
  }
}

const loadMessages = async () => {
  if (!filters.cluster_connection_id || !filters.project?.trim() || !filters.spider?.trim()) {
    messages.value = []
    total.value = 0
    return
  }
  loadingMessages.value = true
  try {
    const res = await listDeadLetterMessages({
      cluster_connection_id: filters.cluster_connection_id,
      project: filters.project.trim(),
      spider: filters.spider.trim(),
      skip: (page.value - 1) * pageSize.value,
      limit: pageSize.value,
    })
    messages.value = res.items || []
    total.value = res.total || 0
  } catch (e) {
    messages.value = []
    total.value = 0
    notifyError(e, '加载死信消息失败')
  } finally {
    loadingMessages.value = false
  }
}

const query = async () => {
  page.value = 1
  selectedIds.value = []
  await Promise.all([loadStreams(), loadMessages()])
}

const selectStream = (row) => {
  filters.project = row.project || ''
  filters.spider = row.spider || ''
  query()
}

const onSelectionChange = (rows) => {
  selectedIds.value = rows.map((r) => r.id)
}

const payloadBase = () => ({
  cluster_connection_id: filters.cluster_connection_id,
  project: filters.project.trim(),
  spider: filters.spider.trim(),
})

const handleRetryOne = async (row) => {
  acting.value = true
  try {
    const res = await retryDeadLetters({ ...payloadBase(), ids: [row.id] })
    ElMessage.success(`已重新入队 ${res.moved} 条，剩余死信 ${res.remaining} 条`)
    await Promise.all([loadMessages(), loadStreams()])
  } catch (e) {
    notifyError(e, '重试失败')
  } finally {
    acting.value = false
  }
}

const handleRetrySelected = async () => {
  if (!selectedIds.value.length) return
  acting.value = true
  try {
    const res = await retryDeadLetters({ ...payloadBase(), ids: selectedIds.value })
    ElMessage.success(`已重新入队 ${res.moved} 条，剩余死信 ${res.remaining} 条`)
    selectedIds.value = []
    await Promise.all([loadMessages(), loadStreams()])
  } catch (e) {
    notifyError(e, '批量重试失败')
  } finally {
    acting.value = false
  }
}

const handleRetryAll = async () => {
  try {
    await ElMessageBox.confirm('将把最近 100 条死信重新投递到主任务流（与 crawlo dead-letter retry 相同的操作），确定继续？',
      '重试全部死信', { type: 'warning' })
  } catch {
    return
  }
  acting.value = true
  try {
    const res = await retryDeadLetters({ ...payloadBase(), all: true, limit: 100 })
    ElMessage.success(`已重新入队 ${res.moved} 条，剩余死信 ${res.remaining} 条`)
    await Promise.all([loadMessages(), loadStreams()])
  } catch (e) {
    notifyError(e, '重试失败')
  } finally {
    acting.value = false
  }
}

const handleDiscardOne = async (row) => {
  try {
    await ElMessageBox.confirm(`确定丢弃死信 ${row.id} 吗？丢弃后不会再入队。`, '丢弃死信', { type: 'warning' })
  } catch {
    return
  }
  acting.value = true
  try {
    const res = await discardDeadLetters({ ...payloadBase(), ids: [row.id] })
    ElMessage.success(`已丢弃 ${res.deleted} 条`)
    await Promise.all([loadMessages(), loadStreams()])
  } catch (e) {
    notifyError(e, '丢弃失败')
  } finally {
    acting.value = false
  }
}

const handleDiscardSelected = async () => {
  if (!selectedIds.value.length) return
  try {
    await ElMessageBox.confirm(`确定丢弃选中的 ${selectedIds.value.length} 条死信吗？`, '丢弃死信', { type: 'warning' })
  } catch {
    return
  }
  acting.value = true
  try {
    const res = await discardDeadLetters({ ...payloadBase(), ids: selectedIds.value })
    ElMessage.success(`已丢弃 ${res.deleted} 条`)
    selectedIds.value = []
    await Promise.all([loadMessages(), loadStreams()])
  } catch (e) {
    notifyError(e, '丢弃失败')
  } finally {
    acting.value = false
  }
}

// ==================== 集群连接管理 ====================
const connDialogVisible = ref(false)
const editingConnId = ref(null)
const savingConn = ref(false)
const connForm = reactive({
  name: '', team_id: null, redis_url: '', description: '', is_active: true,
})

// 表单回到"新建"状态（对话框同时是连接列表，保存后保持打开以便看到结果，但必须清空，避免重复创建）
const resetConnForm = () => {
  editingConnId.value = null
  connForm.name = ''
  connForm.team_id = userStore.currentTeamId || teamOptions.value[0]?.id || (userStore.isAdmin ? 0 : null)
  connForm.redis_url = ''
  connForm.description = ''
  connForm.is_active = true
}

const openConnDialog = (row = null) => {
  editingConnId.value = row?.id || null
  if (row) {
    connForm.name = row.name || ''
    connForm.team_id = row.team_id ?? 0
    connForm.redis_url = ''
    connForm.description = row.description || ''
    connForm.is_active = row.is_active !== false
  } else {
    resetConnForm()
  }
  connDialogVisible.value = true
}

const submitConn = async () => {
  if (!connForm.name.trim()) {
    ElMessage.warning('请填写连接名称')
    return
  }
  if (!editingConnId.value && !connForm.redis_url.trim()) {
    ElMessage.warning('请填写 Redis 地址')
    return
  }
  if (connForm.team_id === null || connForm.team_id === undefined) {
    ElMessage.warning('请选择归属')
    return
  }
  const body = {
    name: connForm.name.trim(),
    description: connForm.description || null,
    is_active: !!connForm.is_active,
  }
  if (connForm.redis_url.trim()) body.redis_url = connForm.redis_url.trim()
  savingConn.value = true
  try {
    if (editingConnId.value) {
      await updateClusterConnection(editingConnId.value, body)
      ElMessage.success('集群连接已更新')
    } else {
      await createClusterConnection({ ...body, team_id: connForm.team_id === 0 ? null : connForm.team_id })
      ElMessage.success('集群连接已创建')
    }
    resetConnForm()
    await loadConnections()
  } catch (e) {
    notifyError(e, '保存失败')
  } finally {
    savingConn.value = false
  }
}

const handleDeleteConn = async (row) => {
  try {
    await ElMessageBox.confirm(`确定删除集群连接「${row.name}」吗？被运行记录引用的连接不能删除（可改为停用）。`,
      '删除集群连接', { type: 'warning' })
  } catch {
    return
  }
  try {
    await deleteClusterConnection(row.id)
    ElMessage.success('已删除')
    await loadConnections()
  } catch (e) {
    notifyError(e, '删除失败')
  }
}

onMounted(async () => {
  if (!userStore.user) {
    try { await userStore.fetchUser() } catch (e) { /* 拦截器处理 */ }
  }
  await loadConnections()
  if (filters.cluster_connection_id) {
    await loadStreams()
  }
})
</script>

<style scoped>
.dead-letters {
  padding: 20px;
}
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.page-header h3 {
  margin: 0;
}
.filters {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: center;
}
.block {
  margin-bottom: 12px;
}
.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.actions {
  display: flex;
  gap: 8px;
}
.muted {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-top: 4px;
  line-height: 1.5;
}
</style>
