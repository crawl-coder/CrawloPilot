<template>
  <el-table :data="servers" v-loading="loading" stripe style="width: 100%" row-key="id" @row-click="(row) => emit('open', row)">
    <el-table-column label="服务器" min-width="170">
      <template #default="{ row }">
        <div class="name">
          {{ row.name }}
          <el-tag v-if="row.is_local" size="small" effect="plain">本机</el-tag>
          <el-tooltip v-if="row.isolation === 'single_user'" placement="top"
                      content="任务与 Agent 同权限运行：任务代码可读取该服务器上 Agent 可读的文件">
            <el-tag size="small" :type="row.isolation_shared_conflict ? 'danger' : 'warning'" effect="plain">单用户</el-tag>
          </el-tooltip>
        </div>
        <div class="sub mono">{{ row.host }}<span v-if="row.region"> · {{ row.region }}</span></div>
      </template>
    </el-table-column>
    <el-table-column label="状态" width="150">
      <template #default="{ row }">
        <el-tag size="small" :type="adminStateMeta(row.admin_state).type" effect="plain">{{ adminStateMeta(row.admin_state).label }}</el-tag>
        <el-tag size="small" :type="agentStateMeta(row.agent_state).type" style="margin-left: 4px">{{ agentStateMeta(row.agent_state).label }}</el-tag>
      </template>
    </el-table-column>
    <el-table-column label="Agent" width="110">
      <template #default="{ row }">
        <span v-if="row.agent?.version" class="mono">v{{ row.agent.version }}</span>
        <span v-else class="sub">-</span>
        <div v-if="row.legacy?.needs_upgrade" class="upgrade">
          <el-tooltip :content="legacyHint(row)" placement="top">
            <el-tag size="small" type="warning" effect="dark">需升级</el-tag>
          </el-tooltip>
        </div>
      </template>
    </el-table-column>
    <el-table-column label="能力" min-width="150">
      <template #default="{ row }">
        <el-tag v-for="t in capabilityTags(row)" :key="t.label" size="small" :type="t.type" effect="plain" class="cap">{{ t.label }}</el-tag>
        <span v-if="!capabilityTags(row).length" class="sub">-</span>
      </template>
    </el-table-column>
    <el-table-column label="槽位 / 在途" width="110" align="center">
      <template #default="{ row }">
        <span :class="{ busy: row.runs_inflight >= (row.agent?.capacity || 0) && row.runs_inflight > 0 }">
          {{ row.runs_inflight }} / {{ row.agent?.capacity ?? '-' }}
        </span>
        <div v-if="row.runs_queued" class="sub">排队 {{ row.runs_queued }}</div>
      </template>
    </el-table-column>
    <el-table-column label="资源" min-width="140">
      <template #default="{ row }">
        <div class="sub">{{ row.cpu_cores || '-' }} 核 / {{ formatBytes(row.memory_total) }}</div>
        <div v-if="usage(row).cpu !== null || usage(row).mem !== null" class="sub">
          CPU {{ usage(row).cpu ?? '-' }}% · 内存 {{ usage(row).mem ?? '-' }}%
          <span v-if="usage(row).disk !== null"> · 磁盘 {{ usage(row).disk }}%</span>
        </div>
      </template>
    </el-table-column>
    <el-table-column label="最近心跳" width="110">
      <template #default="{ row }">
        <span class="sub">{{ row.agent?.last_heartbeat_at ? relativeTime(row.agent.last_heartbeat_at) : '-' }}</span>
      </template>
    </el-table-column>
    <el-table-column label="团队" width="110" show-overflow-tooltip>
      <template #default="{ row }">
        <span v-if="row.team_id">{{ row.team_name || `#${row.team_id}` }}</span>
        <span v-else class="sub">共享</span>
      </template>
    </el-table-column>
    <el-table-column label="标签" min-width="140">
      <template #default="{ row }">
        <el-tag v-for="(v, k) in row.labels || {}" :key="k" size="small" type="info" class="cap">{{ k }}={{ v }}</el-tag>
      </template>
    </el-table-column>
    <el-table-column v-if="canManage" label="操作" width="130" fixed="right">
      <template #default="{ row }">
        <el-button size="small" link type="primary" @click.stop="emit('open', row)">详情</el-button>
        <el-button size="small" link type="danger" @click.stop="emit('delete', row)">删除</el-button>
      </template>
    </el-table-column>
  </el-table>
</template>

<script setup>
import { adminStateMeta, agentStateMeta, capabilityTags, formatBytes, relativeTime, usage } from '@/utils/serverState'

defineProps({
  servers: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  canManage: { type: Boolean, default: false }
})
const emit = defineEmits(['open', 'delete'])

const legacyHint = (row) => {
  const parts = []
  if (row.legacy?.agent_nodes?.length) parts.push(`旧 Agent ×${row.legacy.agent_nodes.length}`)
  if (row.legacy?.ssh_channels) parts.push(`SSH 通道 ×${row.legacy.ssh_channels}`)
  if (row.legacy?.docker_channels || row.legacy?.docker_flag) parts.push('Docker 通道')
  if (row.agent_state === 'incompatible') parts.push('Agent 版本过低')
  return `${parts.join('、')}：请安装 / 升级 Agent v1，旧通道 3.1 删除`
}
</script>

<style scoped>
.name {
  font-weight: 600;
  display: flex;
  align-items: center;
  gap: 6px;
}
.sub {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.mono {
  font-family: var(--el-font-family-mono, monospace);
}
.cap {
  margin: 0 4px 4px 0;
}
.upgrade {
  margin-top: 2px;
}
.busy {
  color: var(--el-color-warning);
  font-weight: 600;
}
</style>
