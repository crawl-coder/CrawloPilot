<template>
  <el-dialog v-model="visible" :title="server ? '编辑服务器' : '添加服务器'" width="560px" @open="onOpen">
    <el-form :model="form" label-width="90px">
      <el-form-item label="名称" required>
        <el-input v-model="form.name" placeholder="如 beijing-crawler-01" />
      </el-form-item>
      <el-form-item label="主机地址" required>
        <el-input v-model="form.host" placeholder="IP 或域名" />
      </el-form-item>
      <el-form-item label="机房">
        <el-input v-model="form.region" placeholder="可选" />
      </el-form-item>
      <template v-if="!server">
        <el-form-item label="团队">
          <el-select v-model="form.team_id" clearable placeholder="不选 = 全平台共享" style="width: 100%">
            <el-option v-for="t in teams" :key="t.id" :label="t.name" :value="t.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="槽位">
          <el-input-number v-model="form.slots_total" :min="0" :max="1024" />
          <span class="hint">0 = 以 Agent 上报为准</span>
        </el-form-item>
      </template>
      <el-form-item label="标签">
        <KeyValueTable v-model="form.labels" key-placeholder="如 region" value-placeholder="如 sh" add-label="标签" />
      </el-form-item>
      <el-form-item label="备注">
        <el-input v-model="form.description" type="textarea" :rows="2" />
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
import { createServer, updateServer } from '@/api/server'
import { getTeams } from '@/api/team'
import KeyValueTable from '@/components/KeyValueTable.vue'
import { toObject, toRows } from '@/utils/serverState'

const visible = defineModel({ type: Boolean, default: false })
const props = defineProps({ server: { type: Object, default: null } })
const emit = defineEmits(['saved'])

const teams = ref([])
const saving = ref(false)
const form = reactive({ name: '', host: '', region: '', team_id: null, slots_total: 0, labels: [], description: '' })

const onOpen = async () => {
  const s = props.server
  Object.assign(form, {
    name: s?.name || '', host: s?.host || '', region: s?.region || '', team_id: s?.team_id ?? null,
    slots_total: s?.slots_total || 0, labels: toRows(s?.labels), description: s?.description || ''
  })
  if (!s) {
    try {
      const res = await getTeams()
      teams.value = Array.isArray(res) ? res : res?.items || []
    } catch (e) {
      teams.value = []
    }
  }
}

const save = async () => {
  if (!form.name.trim() || !form.host.trim()) {
    ElMessage.warning('请填写名称和主机地址')
    return
  }
  saving.value = true
  const body = {
    name: form.name.trim(), host: form.host.trim(), region: form.region || null,
    labels: toObject(form.labels), description: form.description || null
  }
  try {
    const res = props.server
      ? await updateServer(props.server.id, body)
      : await createServer({ ...body, team_id: form.team_id, slots_total: form.slots_total })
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
  margin-left: 10px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>
