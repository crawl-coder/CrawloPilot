<template>
  <el-form-item label="运行目标">
    <el-radio-group v-model="kind">
      <el-radio-button value="server">指定服务器</el-radio-button>
      <el-radio-button value="labels">按标签</el-radio-button>
      <el-radio-button value="any">任意服务器</el-radio-button>
      <el-radio-button value="legacy">旧节点（弃用）</el-radio-button>
    </el-radio-group>
  </el-form-item>

  <el-form-item v-if="kind === 'server'" label="服务器" required>
    <el-select v-model="serverId" filterable placeholder="选择服务器" style="width: 100%">
      <el-option
        v-for="s in servers"
        :key="s.id"
        :value="s.id"
        :label="s.name"
        :disabled="s.admin_state !== 'active'"
      >
        <div class="opt-row">
          <span>{{ s.name }} <span class="muted">{{ s.host }}</span></span>
          <el-tag size="small" :type="agentStateMeta(s.agent_state).type">{{ agentStateMeta(s.agent_state).label }}</el-tag>
        </div>
      </el-option>
    </el-select>
  </el-form-item>

  <el-form-item v-if="kind === 'labels'" label="服务器标签" required>
    <KeyValueTable v-model="labels" key-placeholder="标签名，如 region" value-placeholder="值，如 sh" add-label="标签" />
  </el-form-item>

  <el-form-item v-if="kind === 'any'" label="说明">
    <span class="hint">由任意团队可见、在线、有空槽的服务器领取。</span>
  </el-form-item>

  <el-form-item v-if="kind === 'legacy'" label="旧节点">
    <el-select v-model="nodeId" :placeholder="legacyPlaceholder" clearable style="width: 100%">
      <el-option v-for="n in nodes" :key="n.id" :label="nodeLabel(n)" :value="n.id" />
    </el-select>
  </el-form-item>
</template>

<script setup>
// 调度"运行目标"表单项（指定服务器 / 按标签 / 任意服务器 / 旧节点），
// 调度对话框（ScheduleFormDialog）与爬虫表单的调度区（SpiderFormDialog）共用；放在 el-form 内使用
import KeyValueTable from '@/components/KeyValueTable.vue'
import { agentStateMeta } from '@/utils/serverState'

defineProps({
  servers: { type: Array, default: () => [] },
  nodes: { type: Array, default: () => [] },
  legacyPlaceholder: { type: String, default: '不选 = 本地运行' }
})

const kind = defineModel('kind', { type: String, default: 'any' })
const serverId = defineModel('serverId', { type: [Number, String], default: null })
const labels = defineModel('labels', { type: Array, default: () => [] })
const nodeId = defineModel('nodeId', { type: [Number, String], default: null })

const nodeLabel = (n) => (n.connect_type ? `${n.name}（${n.connect_type}）` : n.name)
</script>

<style scoped>
.opt-row {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  align-items: center;
}
.muted {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  margin-left: 4px;
}
.hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  line-height: 1.6;
}
</style>
