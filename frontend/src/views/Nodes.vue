<template>
  <div class="servers-page">
    <div class="page-header">
      <h2>服务器</h2>
      <span class="page-subtitle">Agent v1 执行面：一台机器一行；人设状态与 Agent 状态分开显示</span>
      <div class="header-actions" v-if="canManage">
        <el-button type="primary" @click="showForm = true">
          <el-icon><Plus /></el-icon>
          添加服务器
        </el-button>
        <el-button type="warning" plain @click="showBatch = true">
          <el-icon><Promotion /></el-icon>
          批量安装 Agent v1
        </el-button>
      </div>
    </div>

    <el-card shadow="never" class="cp-animate-in">
      <el-tabs v-model="tab">
        <el-tab-pane :label="`服务器 (${total})`" name="servers" />
        <el-tab-pane name="legacy">
          <template #label>
            旧通道（弃用）<el-badge v-if="upgradeCount" :value="upgradeCount" type="warning" class="tab-badge" />
          </template>
        </el-tab-pane>
      </el-tabs>

      <template v-if="tab === 'servers'">
        <el-alert v-if="upgradeCount" type="warning" show-icon :closable="false" class="upgrade-alert"
                  :title="`${upgradeCount} 台服务器还在使用旧 Agent / 旧通道，需要安装或升级 Agent v1（旧执行器 3.1 删除）`" />
        <el-alert v-if="singleUserCount" type="warning" show-icon :closable="false" class="upgrade-alert"
                  :title="`${singleUserCount} 台服务器为单用户隔离（标「单用户」）：任务与 Agent 同权限运行：任务代码可读取该服务器上 Agent 可读的文件`"
                  :description="sharedConflictCount ? `其中 ${sharedConflictCount} 台是全平台共享的，单用户隔离不能多团队共用，请指定归属团队` : ''" />
        <div class="toolbar">
          <el-input v-model="filters.keyword" placeholder="搜索名称 / 地址" clearable style="width: 220px" @change="reload">
            <template #prefix><el-icon><Search /></el-icon></template>
          </el-input>
          <el-select v-model="filters.admin_state" placeholder="人设状态" clearable style="width: 130px" @change="reload">
            <el-option v-for="s in ADMIN_STATES" :key="s.value" :label="s.label" :value="s.value" />
          </el-select>
          <el-select v-model="filters.agent_state" placeholder="Agent 状态" clearable style="width: 130px" @change="reload">
            <el-option label="在线" value="online" />
            <el-option label="离线" value="offline" />
            <el-option label="未安装" value="never_enrolled" />
            <el-option label="版本过低" value="incompatible" />
            <el-option label="升级中" value="upgrading" />
          </el-select>
          <el-button @click="load" :loading="loading"><el-icon><Refresh /></el-icon>刷新</el-button>
          <div class="summary">
            <el-tag type="success" effect="plain">在线 {{ countBy('online') }}</el-tag>
            <el-tag type="danger" effect="plain">离线 {{ countBy('offline') }}</el-tag>
            <el-tag type="info" effect="plain">未安装 {{ countBy('never_enrolled') }}</el-tag>
          </div>
        </div>
        <ServerTable :servers="servers" :loading="loading" :can-manage="canManage"
                     @open="(s) => router.push(`/servers/${s.id}`)" @delete="remove" />
        <el-pagination v-if="total > pageSize" v-model:current-page="page" :page-size="pageSize" :total="total"
                       layout="total, prev, pager, next" class="pager" @current-change="load" />
      </template>

      <LegacyChannels v-else :servers="servers" :can-manage="canManage" @changed="load" />
    </el-card>

    <ServerFormDialog v-model="showForm" @saved="load" />
    <BatchInstallDialog v-model="showBatch" :servers="servers" @done="load" />
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Promotion, Refresh, Search } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import { deleteServer, getServers } from '@/api/server'
import { useUserStore } from '@/stores/user'
import { ADMIN_STATES } from '@/utils/serverState'
import ServerTable from '@/components/servers/ServerTable.vue'
import ServerFormDialog from '@/components/servers/ServerFormDialog.vue'
import BatchInstallDialog from '@/components/servers/BatchInstallDialog.vue'
import LegacyChannels from '@/components/servers/LegacyChannels.vue'

const router = useRouter()
const userStore = useUserStore()
const canManage = computed(() => userStore.can('platform:nodes'))

const tab = ref('servers')
const servers = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = 50
const loading = ref(false)
const showForm = ref(false)
const showBatch = ref(false)
const filters = reactive({ keyword: '', admin_state: '', agent_state: '' })

const upgradeCount = computed(() => servers.value.filter((s) => s.legacy?.needs_upgrade).length)
const singleUserCount = computed(() => servers.value.filter((s) => s.isolation === 'single_user').length)
const sharedConflictCount = computed(() => servers.value.filter((s) => s.isolation_shared_conflict).length)
const countBy = (state) => servers.value.filter((s) => s.agent_state === state).length

const load = async () => {
  loading.value = true
  try {
    const params = { skip: (page.value - 1) * pageSize, limit: pageSize }
    for (const [k, v] of Object.entries(filters)) if (v) params[k] = v
    const res = await getServers(params)
    servers.value = res.items || []
    total.value = res.total || 0
  } catch (error) {
    notifyError(error, '加载服务器失败')
  } finally {
    loading.value = false
  }
}

const reload = () => {
  page.value = 1
  load()
}

const remove = async (s) => {
  try {
    await ElMessageBox.confirm(
      `删除服务器「${s.name}」？有活跃运行或调度指向它时会被拒绝；历史运行保留服务器名称。`, '删除', { type: 'warning' })
    await deleteServer(s.id)
    ElMessage.success('服务器已删除')
    load()
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '删除失败')
  }
}

onMounted(load)
</script>

<style scoped>
.servers-page {
  padding: 0;
}
.page-header {
  display: flex;
  align-items: center;
  gap: var(--cp-space-sm);
  margin-bottom: var(--cp-space-lg);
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
  gap: 8px;
}
.toolbar {
  display: flex;
  gap: 10px;
  align-items: center;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.summary {
  margin-left: auto;
  display: flex;
  gap: 6px;
}
.upgrade-alert {
  margin-bottom: 12px;
}
.tab-badge {
  margin-left: 4px;
}
.pager {
  margin-top: 12px;
  justify-content: flex-end;
}
</style>
