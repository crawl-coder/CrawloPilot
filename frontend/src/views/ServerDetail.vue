<template>
  <div class="server-detail">
    <el-page-header @back="$router.back()">
      <template #content>
        <span class="page-title">{{ server?.name || '服务器详情' }}</span>
        <template v-if="server">
          <el-tag size="small" :type="adminStateMeta(server.admin_state).type" effect="plain" style="margin-left: 12px">
            {{ adminStateMeta(server.admin_state).label }}
          </el-tag>
          <el-tag size="small" :type="agentStateMeta(server.agent_state).type" style="margin-left: 6px">
            Agent {{ agentStateMeta(server.agent_state).label }}
          </el-tag>
          <el-tag v-if="server.legacy?.needs_upgrade" size="small" type="warning" effect="dark" style="margin-left: 6px">需升级</el-tag>
        </template>
      </template>
      <template #extra>
        <div class="header-actions" v-if="canManage && server">
          <el-dropdown trigger="click" @command="quickState">
            <el-button size="small">切换状态<el-icon class="el-icon--right"><ArrowDown /></el-icon></el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item v-for="s in ADMIN_STATES" :key="s.value" :command="s.value" :disabled="s.value === server.admin_state">
                  {{ s.label }} <span class="sub">{{ s.desc }}</span>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-button size="small" @click="showAdmin = true">状态与容量</el-button>
          <el-button size="small" @click="showEdit = true">编辑</el-button>
          <el-button size="small" type="danger" @click="handleDelete">删除</el-button>
        </div>
      </template>
    </el-page-header>

    <template v-if="server">
      <!-- 计划 5.3 / 决策 5：单用户隔离如实提示；全平台共享时提示改为团队自有 -->
      <el-alert v-if="server.isolation === 'single_user'" :type="server.isolation_shared_conflict ? 'error' : 'warning'"
                :closable="false" show-icon class="row"
                :title="`单用户隔离：任务与 Agent 同权限运行：任务代码可读取该服务器上 Agent 可读的文件（含节点令牌）`"
                :description="server.isolation_shared_conflict
                  ? '该服务器是全平台共享的：单用户隔离不能多团队共用，请在「状态与容量」里指定归属团队（已列入升级待办）'
                  : '只用于团队自有服务器；需要多团队共用时请改用双用户或 Docker 隔离'" />
      <el-row :gutter="16" class="row">
        <el-col :xs="24" :lg="12">
          <el-card shadow="hover">
            <template #header><span>概况</span></template>
            <el-descriptions :column="2" size="small" border>
              <el-descriptions-item label="主机"><span class="mono">{{ server.host }}</span></el-descriptions-item>
              <el-descriptions-item label="机房">{{ server.region || '-' }}</el-descriptions-item>
              <el-descriptions-item label="团队">{{ server.team_id ? (server.team_name || `#${server.team_id}`) : '全平台共享' }}</el-descriptions-item>
              <el-descriptions-item label="系统">{{ server.os_type ? `${server.os_type} ${server.os_version || ''}` : '-' }}</el-descriptions-item>
              <el-descriptions-item label="CPU / 内存">{{ server.cpu_cores || '-' }} 核 / {{ formatBytes(server.memory_total) }}</el-descriptions-item>
              <el-descriptions-item label="磁盘">{{ formatBytes(server.disk_total) }}</el-descriptions-item>
              <el-descriptions-item label="资源使用">
                CPU {{ use.cpu ?? '-' }}% · 内存 {{ use.mem ?? '-' }}% · 磁盘 {{ use.disk ?? '-' }}%
              </el-descriptions-item>
              <el-descriptions-item label="排队">{{ server.runs_queued }} 个指定给本机</el-descriptions-item>
              <el-descriptions-item label="标签" :span="2">
                <el-tag v-for="(v, k) in server.labels || {}" :key="k" size="small" type="info" class="cap">{{ k }}={{ v }}</el-tag>
                <span v-if="!Object.keys(server.labels || {}).length" class="sub">-</span>
              </el-descriptions-item>
              <el-descriptions-item label="备注" :span="2">{{ server.description || '-' }}</el-descriptions-item>
            </el-descriptions>
          </el-card>
        </el-col>
        <el-col :xs="24" :lg="12">
          <AgentPanel :server="server" :can-manage="canManage" @job-created="onJobCreated" />
        </el-col>
      </el-row>

      <el-card shadow="hover" class="row">
        <template #header>
          <div class="card-head">
            <span>运行中任务（{{ runs.length }}）</span>
            <el-button size="small" text @click="loadRuns">刷新</el-button>
          </div>
        </template>
        <el-empty v-if="!runs.length" description="没有排队或运行中的任务" :image-size="60" />
        <el-table v-else :data="runs" size="small" @row-click="(r) => router.push(`/tasks/${r.id}`)">
          <el-table-column prop="id" label="ID" width="70" />
          <el-table-column prop="spider_name" label="爬虫" min-width="140" />
          <el-table-column prop="project_name" label="项目" min-width="120" />
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="getStatusType(row.status)">{{ row.status === 'pending' && row.claimed_at ? '准备中' : getStatusText(row.status) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="trigger" label="来源" width="80" />
          <el-table-column label="开始" width="160">
            <template #default="{ row }">{{ formatDateTime(row.started_at || row.queued_at) }}</template>
          </el-table-column>
        </el-table>
      </el-card>

      <el-row v-if="canManage" :gutter="16" class="row">
        <el-col :xs="24" :lg="10">
          <ServerAccessCard :server-id="serverId" :server-host="server.host" @changed="load" />
        </el-col>
        <el-col :xs="24" :lg="14">
          <ServerJobsCard ref="jobsCard" :server-id="serverId" @finished="load" />
        </el-col>
      </el-row>

      <el-collapse class="row legacy">
        <el-collapse-item name="legacy">
          <template #title>
            旧通道（弃用）· SSH {{ server.legacy?.ssh_channels || 0 }} / Docker {{ server.legacy?.docker_channels || 0 }} /
            旧 Agent {{ server.legacy?.agent_nodes?.length || 0 }}
          </template>
          <el-alert type="warning" :closable="false" show-icon style="margin-bottom: 10px"
                    title="旧执行通道 3.0 beta 期间保留（LEGACY_EXECUTORS），3.1 删除。管理入口在「服务器 → 旧通道（弃用）」页签。" />
          <el-table :data="channels" size="small">
            <el-table-column prop="name" label="名称" min-width="140" />
            <el-table-column prop="connect_type" label="类型" width="90" />
            <el-table-column label="状态" width="90">
              <template #default="{ row }"><el-tag size="small" :type="getStatusType(row.status)">{{ getStatusText(row.status) }}</el-tag></template>
            </el-table-column>
            <el-table-column label="Agent" width="100">
              <template #default="{ row }">{{ row.connect_type === 'agent' ? `v${row.agent_version || '-'}` : '-' }}</template>
            </el-table-column>
            <el-table-column label="心跳" width="120">
              <template #default="{ row }">{{ row.last_heartbeat ? relativeTime(row.last_heartbeat) : '-' }}</template>
            </el-table-column>
          </el-table>
        </el-collapse-item>
      </el-collapse>
    </template>

    <ServerFormDialog v-model="showEdit" :server="server" @saved="load" />
    <ServerAdminDialog v-model="showAdmin" :server="server" @saved="load" />
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowDown } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import { deleteServer, getServer, getServerNodes, updateServerAdmin } from '@/api/server'
import { listRuns } from '@/api/run'
import { useUserStore } from '@/stores/user'
import { formatDateTime } from '@/utils/common'
import { getStatusText, getStatusType } from '@/utils/format'
import { ADMIN_STATES, adminStateMeta, agentStateMeta, formatBytes, relativeTime, usage } from '@/utils/serverState'
import AgentPanel from '@/components/servers/AgentPanel.vue'
import ServerAccessCard from '@/components/servers/ServerAccessCard.vue'
import ServerJobsCard from '@/components/servers/ServerJobsCard.vue'
import ServerFormDialog from '@/components/servers/ServerFormDialog.vue'
import ServerAdminDialog from '@/components/servers/ServerAdminDialog.vue'

const route = useRoute()
const router = useRouter()
const serverId = route.params.id
const userStore = useUserStore()
const canManage = computed(() => userStore.can('platform:nodes'))

const server = ref(null)
const channels = ref([])
const runs = ref([])
const showEdit = ref(false)
const showAdmin = ref(false)
const jobsCard = ref(null)
const use = computed(() => usage(server.value))
let timer = null

const load = async () => {
  try {
    server.value = await getServer(serverId)
    channels.value = await getServerNodes(serverId)
  } catch (error) {
    notifyError(error, '加载服务器失败')
  }
  loadRuns()
}

const loadRuns = async () => {
  try {
    const res = await listRuns({ server_id: serverId, status: 'pending,running,paused,stopping', limit: 50 })
    runs.value = res.items || []
  } catch (e) {
    runs.value = []
  }
}

const onJobCreated = async (job) => {
  await nextTick()
  jobsCard.value?.load(job.id)
}

const quickState = async (state) => {
  const meta = adminStateMeta(state)
  try {
    await ElMessageBox.confirm(`切换为「${meta.label}」：${meta.desc}。`, '切换状态', {
      type: state === 'disabled' ? 'error' : 'warning'
    })
    await updateServerAdmin(serverId, { admin_state: state })
    ElMessage.success(`已切换为 ${meta.label}`)
    load()
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '切换失败')
  }
}

const handleDelete = async () => {
  try {
    await ElMessageBox.confirm('删除服务器？有活跃运行或调度指向它时会被拒绝；历史运行保留服务器名称。', '删除', { type: 'warning' })
    await deleteServer(serverId)
    ElMessage.success('服务器已删除')
    router.push('/nodes')
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '删除失败')
  }
}

onMounted(() => {
  load()
  timer = setInterval(() => {
    if (!document.hidden) load()
  }, 15000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<style scoped>
.server-detail {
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
.row {
  margin-top: 16px;
}
.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.sub {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-left: 6px;
}
.mono {
  font-family: var(--el-font-family-mono, monospace);
}
.cap {
  margin: 0 4px 4px 0;
}
.legacy {
  border-top: none;
}
</style>
