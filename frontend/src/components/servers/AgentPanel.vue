<template>
  <el-card shadow="hover">
    <template #header>
      <div class="head">
        <span>Agent v1</span>
        <div>
          <el-tag size="small" :type="agentStateMeta(server.agent_state).type">{{ agentStateMeta(server.agent_state).label }}</el-tag>
          <span v-if="server.agent?.version" class="mono" style="margin-left: 6px">v{{ server.agent.version }}</span>
        </div>
      </div>
    </template>

    <el-alert v-if="server.legacy?.agent_nodes?.length" type="warning" show-icon :closable="false" class="block"
              :title="`这台服务器上还有旧 Agent（${server.legacy.agent_nodes.map((n) => n.name + ' v' + (n.agent_version || '?')).join('、')}）：安装 v1 后可勾选“停用旧 Agent”`" />

    <el-descriptions :column="2" size="small" border class="block">
      <el-descriptions-item label="agent_id"><span class="mono">{{ server.agent?.agent_id || '-' }}</span></el-descriptions-item>
      <el-descriptions-item label="协议">{{ server.agent?.protocol_version ?? '-' }}</el-descriptions-item>
      <el-descriptions-item label="最近心跳">{{ server.agent?.last_heartbeat_at ? relativeTime(server.agent.last_heartbeat_at) : '-' }}</el-descriptions-item>
      <el-descriptions-item label="槽位">
        在途 {{ server.runs_inflight }} / 容量 {{ server.agent?.capacity }}
        <span class="sub">（设置 {{ server.slots_total || '自动' }}，上报 {{ server.agent?.slots_reported ?? '-' }}）</span>
      </el-descriptions-item>
      <el-descriptions-item label="能力" :span="2">
        <el-tag v-for="t in capabilityTags(server)" :key="t.label" size="small" :type="t.type" effect="plain" class="cap">{{ t.label }}</el-tag>
        <span v-if="server.agent?.capabilities?.os" class="sub">{{ server.agent.capabilities.os }} {{ server.agent.capabilities.arch || '' }}</span>
      </el-descriptions-item>
    </el-descriptions>

    <div v-if="canManage" class="actions block">
      <el-input v-model="serverUrl" size="small" style="width: 280px" placeholder="控制面地址（Agent 连接用）" />
      <el-checkbox v-model="stopLegacy" size="small">停用旧 Agent</el-checkbox>
      <el-tooltip :disabled="server.has_access" content="需要先配置管理通道（SSH）">
        <span>
          <el-button size="small" type="primary" :disabled="!server.has_access" :loading="busy === 'install'" @click="run('install')">一键安装</el-button>
          <el-button size="small" :disabled="!server.has_access || !server.agent?.enrolled" :loading="busy === 'upgrade'" @click="run('upgrade')">升级</el-button>
          <el-button size="small" :disabled="!server.has_access" :loading="busy === 'diagnose'" @click="run('diagnose')">诊断</el-button>
        </span>
      </el-tooltip>
    </div>

    <div v-if="canManage" class="block">
      <el-button size="small" plain @click="makeCommand">生成一行安装命令</el-button>
      <el-button size="small" text @click="makeToken">仅生成注册令牌</el-button>
      <span class="sub">没有 SSH 时，在目标机器上以 root 执行；令牌一次性、默认 1 小时有效</span>
      <div v-if="command" class="secret-box">
        <div class="secret-label">安装命令（只显示这一次）<span class="sub">有效期至 {{ formatDateTime(command.expires_at) }}</span></div>
        <el-input :model-value="command.command" type="textarea" :rows="3" readonly />
        <el-button size="small" @click="copy(command.command)">复制</el-button>
        <div v-if="!command.agent_available" class="warn">控制面还没有 agent/crawlo_agent_v1.py，命令暂时无法完成安装。</div>
      </div>
      <div v-if="token" class="secret-box">
        <div class="secret-label">注册令牌（只显示这一次）<span class="sub">有效期至 {{ formatDateTime(token.expires_at) }}</span></div>
        <el-input :model-value="token.enroll_token" readonly />
        <el-button size="small" @click="copy(token.enroll_token)">复制</el-button>
      </div>
    </div>
  </el-card>
</template>

<script setup>
import { ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { notifyError } from '@/api/request'
import { createEnrollToken, getInstallCommand, runAgentJob } from '@/api/server'
import { formatDateTime } from '@/utils/common'
import { agentStateMeta, capabilityTags, JOB_TYPES, relativeTime } from '@/utils/serverState'

const props = defineProps({
  server: { type: Object, required: true },
  canManage: { type: Boolean, default: false }
})
const emit = defineEmits(['job-created'])

const serverUrl = ref(window.location.origin)
const stopLegacy = ref(false)
const busy = ref('')
const command = ref(null)
const token = ref(null)

const run = async (type) => {
  if (type === 'install' && props.server.agent?.enrolled) {
    try {
      await ElMessageBox.confirm('该服务器已注册过 Agent v1，重新安装会签发新令牌，旧令牌失效。继续？', '重新安装', { type: 'warning' })
    } catch (e) {
      return
    }
  }
  busy.value = type
  try {
    const job = await runAgentJob(props.server.id, type, { server_url: serverUrl.value, stop_legacy: stopLegacy.value })
    ElMessage.success(`${JOB_TYPES[type]}作业 #${job.id} 已创建，在下方查看进度`)
    emit('job-created', job)
  } catch (error) {
    notifyError(error, '创建作业失败')
  } finally {
    busy.value = ''
  }
}

const makeCommand = async () => {
  try {
    command.value = await getInstallCommand(props.server.id, { server_url: serverUrl.value })
    token.value = null
  } catch (error) {
    notifyError(error, '生成安装命令失败')
  }
}

const makeToken = async () => {
  try {
    token.value = await createEnrollToken(props.server.id)
    command.value = null
  } catch (error) {
    notifyError(error, '生成注册令牌失败')
  }
}

const copy = async (text) => {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('已复制')
  } catch (e) {
    ElMessage.warning('复制失败，请手动选择复制')
  }
}
</script>

<style scoped>
.head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.block {
  margin-bottom: 12px;
}
.actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.sub {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-left: 6px;
}
.mono {
  font-family: var(--el-font-family-mono, monospace);
  font-size: 12px;
}
.cap {
  margin: 0 4px 4px 0;
}
.secret-box {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.secret-label {
  font-size: 13px;
  font-weight: 600;
}
.warn {
  color: var(--el-color-warning);
  font-size: 12px;
}
</style>
