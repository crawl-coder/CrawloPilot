<template>
  <div class="legacy">
    <el-alert type="warning" :closable="false" show-icon class="legacy-alert"
              title="旧执行通道（SSH / Docker / 旧 Agent）已弃用：3.0 beta 期间保留（LEGACY_EXECUTORS），3.1 删除。请在服务器上安装 Agent v1，任务改用服务器 / 标签 / 任意目标。" />
    <div class="toolbar">
      <el-radio-group v-model="type" size="small">
        <el-radio-button value="">全部 ({{ nodes.length }})</el-radio-button>
        <el-radio-button value="ssh">SSH ({{ count('ssh') }})</el-radio-button>
        <el-radio-button value="docker">Docker ({{ count('docker') }})</el-radio-button>
        <el-radio-button value="agent">旧 Agent ({{ count('agent') }})</el-radio-button>
      </el-radio-group>
      <div>
        <el-button v-if="canManage" size="small" @click="openAdd">添加旧通道</el-button>
        <el-button size="small" :loading="checking" @click="healthCheck">健康检查</el-button>
      </div>
    </div>
    <el-table :data="shown" v-loading="loading" stripe size="small">
      <el-table-column prop="name" label="名称" min-width="140" />
      <el-table-column label="类型" width="90">
        <template #default="{ row }"><el-tag size="small" effect="plain">{{ typeLabel(row.connect_type) }}</el-tag></template>
      </el-table-column>
      <el-table-column label="服务器" min-width="120">
        <template #default="{ row }">
          <router-link v-if="row.server_id" :to="`/servers/${row.server_id}`">{{ serverName(row.server_id) }}</router-link>
          <span v-else class="sub">未关联</span>
        </template>
      </el-table-column>
      <el-table-column label="地址" min-width="140">
        <template #default="{ row }"><span class="mono">{{ row.ssh_host || row.host }}:{{ row.ssh_port || row.port }}</span></template>
      </el-table-column>
      <el-table-column label="状态" width="90">
        <template #default="{ row }"><el-tag size="small" :type="getStatusType(row.status)">{{ getStatusText(row.status) }}</el-tag></template>
      </el-table-column>
      <el-table-column label="Agent" width="110">
        <template #default="{ row }">
          <span v-if="row.connect_type === 'agent'">v{{ row.agent_version || '-' }}</span>
          <span v-else class="sub">-</span>
        </template>
      </el-table-column>
      <el-table-column label="心跳" width="110">
        <template #default="{ row }"><span class="sub">{{ row.last_heartbeat ? relativeTime(row.last_heartbeat) : '-' }}</span></template>
      </el-table-column>
      <el-table-column v-if="canManage" label="操作" width="230" fixed="right">
        <template #default="{ row }">
          <el-button size="small" link @click="test(row)">测试</el-button>
          <el-button v-if="row.connect_type === 'agent'" size="small" link type="warning" @click="rotateToken(row)">轮换令牌</el-button>
          <el-button size="small" link type="primary" @click="openEdit(row)">编辑</el-button>
          <el-button v-if="row.status !== 'online'" size="small" link type="success" @click="act('activate', row)">激活</el-button>
          <el-button size="small" link type="danger" @click="act('delete', row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 添加 / 编辑旧通道 -->
    <el-dialog v-model="showForm" :title="form.id ? '编辑旧通道' : '添加旧通道（弃用）'" width="560px">
      <el-form :model="form" label-width="100px">
        <el-form-item v-if="!form.id" label="所属服务器" required>
          <el-select v-model="form.server_id" filterable style="width: 100%">
            <el-option v-for="s in servers" :key="s.id" :label="`${s.name}（${s.host}）`" :value="s.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="名称" required><el-input v-model="form.name" /></el-form-item>
        <el-form-item v-if="!form.id" label="类型">
          <el-radio-group v-model="form.connect_type">
            <el-radio value="ssh">SSH</el-radio>
            <el-radio value="docker">Docker</el-radio>
            <el-radio value="agent">旧 Agent</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="form.id" label="主机"><el-input v-model="form.host" /></el-form-item>
        <el-form-item label="端口"><el-input-number v-model="form.port" :min="1" :max="65535" /></el-form-item>
        <template v-if="form.connect_type === 'ssh'">
          <el-form-item label="SSH 用户"><el-input v-model="form.ssh_user" /></el-form-item>
          <el-form-item label="SSH 密码"><el-input v-model="form.ssh_pwd" type="password" show-password placeholder="留空 = 不修改 / 与私钥二选一" /></el-form-item>
          <el-form-item label="SSH 私钥"><el-input v-model="form.ssh_key" type="textarea" :rows="3" placeholder="留空 = 不修改" /></el-form-item>
        </template>
      </el-form>
      <template #footer>
        <el-button @click="showForm = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { notifyError } from '@/api/request'
import { activateNode, checkNodesHealth, deleteNode, getNodes, rotateAgentToken, testNodeConnection, updateNode } from '@/api/node'
import { createServerNode } from '@/api/server'
import { getStatusText, getStatusType } from '@/utils/format'
import { relativeTime } from '@/utils/serverState'
import { showAgentTokenDialog } from '@/utils/agentToken'

const props = defineProps({
  servers: { type: Array, default: () => [] },
  canManage: { type: Boolean, default: false }
})
const emit = defineEmits(['changed'])

const nodes = ref([])
const loading = ref(false)
const checking = ref(false)
const type = ref('')
const showForm = ref(false)
const saving = ref(false)
const form = reactive({})

const count = (t) => nodes.value.filter((n) => n.connect_type === t).length
const shown = computed(() => nodes.value.filter((n) => !type.value || n.connect_type === type.value))
const typeLabel = (t) => ({ ssh: 'SSH', docker: 'Docker', agent: '旧 Agent' }[t] || t)
const serverName = (id) => props.servers.find((s) => s.id === id)?.name || `#${id}`

const load = async () => {
  loading.value = true
  try {
    const res = await getNodes()
    nodes.value = Array.isArray(res) ? res : []
  } catch (error) {
    notifyError(error, '加载旧通道失败')
  } finally {
    loading.value = false
  }
}

const healthCheck = async () => {
  checking.value = true
  try {
    await checkNodesHealth()
    ElMessage.success('健康检查完成（维护 / 排空中的通道不改状态）')
    load()
  } catch (error) {
    notifyError(error, '健康检查失败')
  } finally {
    checking.value = false
  }
}

const test = async (row) => {
  try {
    const res = await testNodeConnection(row.id)
    if (res?.status === 'connected') ElMessage.success(res.message || '连接成功')
    else ElMessage.error(res?.error || res?.message || '连接失败')
    load()
  } catch (error) {
    notifyError(error, '连接测试失败')
  }
}

// 令牌库里只存哈希，无法再查看：只能轮换（新令牌只显示一次，旧令牌立即失效）
const rotateToken = async (row) => {
  try {
    await ElMessageBox.confirm(`轮换旧 Agent「${row.name}」的令牌？旧令牌立即失效，需要把新令牌配置到该机器的旧 Agent 上。`,
      '轮换令牌', { type: 'warning' })
    const res = await rotateAgentToken(row.id)
    showAgentTokenDialog({ token: res.agent_token, serverUrl: window.location.origin, nodeName: row.name, nodeId: row.id })
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '轮换令牌失败')
  }
}

const act = async (action, row) => {
  try {
    if (action === 'delete') {
      await ElMessageBox.confirm(`删除旧通道「${row.name}」？有活跃运行时会被拒绝。`, '删除', { type: 'warning' })
      await deleteNode(row.id)
      ElMessage.success('已删除')
    } else {
      await activateNode(row.id)
      ElMessage.success('已激活')
    }
    load()
    emit('changed')
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '操作失败')
  }
}

const openAdd = () => {
  Object.assign(form, { id: null, server_id: null, name: '', connect_type: 'ssh', host: '', port: 22,
    ssh_user: 'root', ssh_pwd: '', ssh_key: '' })
  showForm.value = true
}

const openEdit = (row) => {
  Object.assign(form, { id: row.id, server_id: row.server_id, name: row.name, connect_type: row.connect_type,
    // SSH 通道实际连接用 ssh_port：编辑时回显它（没有再用 port）
    host: row.host, port: (row.connect_type === 'ssh' && row.ssh_port) || row.port,
    ssh_user: row.ssh_user || 'root', ssh_pwd: '', ssh_key: '' })
  showForm.value = true
}

const save = async () => {
  if (!form.name || (!form.id && !form.server_id)) {
    ElMessage.warning('请填写名称并选择服务器')
    return
  }
  saving.value = true
  try {
    const data = { name: form.name, port: form.port }
    if (form.connect_type === 'ssh') {
      data.ssh_port = form.port  // 与 port 一起更新：SSH 连接实际使用 ssh_port
      data.ssh_user = form.ssh_user
      if (form.ssh_pwd) data.ssh_pwd = form.ssh_pwd
      if (form.ssh_key) data.ssh_key = form.ssh_key
    }
    if (form.id) {
      await updateNode(form.id, { ...data, host: form.host })
    } else {
      const created = await createServerNode(form.server_id, { ...data, connect_type: form.connect_type })
      if (created.connect_type === 'agent' && created.agent_token) {
        showAgentTokenDialog({ token: created.agent_token, serverUrl: window.location.origin, nodeName: created.name, nodeId: created.id })
      }
    }
    ElMessage.success('已保存')
    showForm.value = false
    load()
    emit('changed')
  } catch (error) {
    notifyError(error, '保存失败')
  } finally {
    saving.value = false
  }
}

onMounted(load)
defineExpose({ load })
</script>

<style scoped>
.legacy-alert {
  margin-bottom: 12px;
}
.toolbar {
  display: flex;
  justify-content: space-between;
  margin-bottom: 10px;
}
.sub {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.mono {
  font-family: var(--el-font-family-mono, monospace);
}
</style>
