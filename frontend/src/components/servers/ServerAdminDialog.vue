<template>
  <el-dialog v-model="visible" title="状态与容量" width="560px" @open="onOpen">
    <el-form :model="form" label-width="90px">
      <el-form-item label="人设状态">
        <el-radio-group v-model="form.admin_state">
          <el-radio-button v-for="s in ADMIN_STATES" :key="s.value" :value="s.value">{{ s.label }}</el-radio-button>
        </el-radio-group>
        <div class="hint">{{ adminStateMeta(form.admin_state).desc }}；健康检查与 Agent 心跳不会改动它</div>
        <el-alert v-if="form.admin_state === 'disabled' && server?.admin_state !== 'disabled'" type="error" :closable="false"
                  show-icon title="停用会立即吊销 Agent 的节点令牌，恢复后需要重新注册（安装或一行命令）" style="margin-top: 6px" />
      </el-form-item>
      <el-form-item label="槽位">
        <el-input-number v-model="form.slots_total" :min="0" :max="1024" />
        <span class="hint inline">0 = 以 Agent 上报为准（当前上报 {{ server?.agent?.slots_reported ?? '-' }}）</span>
      </el-form-item>
      <el-form-item label="团队">
        <el-select v-model="form.team_id" clearable placeholder="不选 = 全平台共享" style="width: 100%">
          <el-option v-for="t in teams" :key="t.id" :label="t.name" :value="t.id" />
        </el-select>
        <el-alert v-if="server?.isolation === 'single_user' && !server?.is_local && !form.team_id" type="error"
                  :closable="false" show-icon style="margin-top: 6px"
                  title="该服务器为单用户隔离（任务与 Agent 同权限运行：任务代码可读取该服务器上 Agent 可读的文件），不能设为全平台共享，请选择归属团队" />
      </el-form-item>
      <el-form-item label="标签">
        <KeyValueTable v-model="form.labels" key-placeholder="如 region" value-placeholder="如 sh" add-label="标签" />
        <div class="hint">按标签运行时，服务器必须包含目标里的全部标签</div>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="save">保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { notifyError } from '@/api/request'
import { updateServerAdmin } from '@/api/server'
import { getTeams } from '@/api/team'
import KeyValueTable from '@/components/KeyValueTable.vue'
import { ADMIN_STATES, adminStateMeta, toObject, toRows } from '@/utils/serverState'

const visible = defineModel({ type: Boolean, default: false })
const props = defineProps({ server: { type: Object, default: null } })
const emit = defineEmits(['saved'])

const teams = ref([])
const saving = ref(false)
const form = reactive({ admin_state: 'active', slots_total: 0, team_id: null, labels: [] })

const onOpen = async () => {
  const s = props.server || {}
  Object.assign(form, { admin_state: s.admin_state || 'active', slots_total: s.slots_total || 0,
    team_id: s.team_id ?? null, labels: toRows(s.labels) })
  try {
    const res = await getTeams()
    teams.value = Array.isArray(res) ? res : res?.items || []
  } catch (e) {
    teams.value = []
  }
}

const save = async () => {
  saving.value = true
  try {
    const res = await updateServerAdmin(props.server.id, {
      admin_state: form.admin_state, slots_total: form.slots_total, team_id: form.team_id ?? null,
      labels: toObject(form.labels)
    })
    ElMessage.success('已保存')
    visible.value = false
    emit('saved', res)
  } catch (error) {
    notifyError(error, '保存失败')
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  line-height: 1.6;
  width: 100%;
}
.hint.inline {
  width: auto;
  margin-left: 10px;
}
</style>
