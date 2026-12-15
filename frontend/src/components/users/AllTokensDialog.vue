<template>
  <el-dialog :model-value="modelValue" title="全部 API Token" width="980px" @update:model-value="v => emit('update:modelValue', v)"
             @open="load">
    <div class="toolbar">
      <el-input v-model="keyword" placeholder="按用户名 / Token 名称 / 前缀筛选" clearable style="width: 260px" />
      <el-checkbox v-model="includeRevoked" @change="load">包含已吊销</el-checkbox>
      <el-button :loading="loading" @click="load">刷新</el-button>
    </div>
    <el-table :data="filtered" size="small" v-loading="loading" max-height="520" empty-text="没有 API Token">
      <el-table-column prop="username" label="用户" width="110" show-overflow-tooltip />
      <el-table-column prop="name" label="名称" min-width="110" show-overflow-tooltip />
      <el-table-column label="前缀" width="130">
        <template #default="{ row }"><code>cpt_{{ row.prefix }}_…</code></template>
      </el-table-column>
      <el-table-column label="团队" width="100" show-overflow-tooltip>
        <template #default="{ row }">{{ row.team_id ? teamName(row.team_id) : '不限' }}</template>
      </el-table-column>
      <el-table-column label="范围" min-width="140" show-overflow-tooltip>
        <template #default="{ row }">{{ row.scopes?.length ? row.scopes.join(', ') : '与本人权限相同' }}</template>
      </el-table-column>
      <el-table-column label="创建" width="150">
        <template #default="{ row }">{{ row.created_at ? formatDateTime(row.created_at) : '—' }}</template>
      </el-table-column>
      <el-table-column label="最近使用" width="150">
        <template #default="{ row }">
          <span :title="row.last_used_ip || ''">{{ row.last_used_at ? formatDateTime(row.last_used_at) : '—' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="过期" width="150">
        <template #default="{ row }">{{ row.expires_at ? formatDateTime(row.expires_at) : '永不' }}</template>
      </el-table-column>
      <el-table-column label="状态" width="76">
        <template #default="{ row }">
          <el-tag :type="state(row).type" size="small">{{ state(row).label }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="70" fixed="right">
        <template #default="{ row }">
          <el-button v-if="!row.revoked_at" v-can="'platform:tokens'" link type="danger" size="small"
                     @click="revoke(row)">吊销</el-button>
        </template>
      </el-table-column>
    </el-table>
  </el-dialog>
</template>

<script setup>
/** 平台管理员查看 / 吊销全部 API Token（后端 GET/DELETE /tokens，platform:tokens） */
import { computed, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { getAllTokens, revokeToken } from '@/api/user'
import { getTeams } from '@/api/team'
import { notifyError } from '@/api/request'
import { formatDateTime } from '@/utils/common'
import { parseDate } from '@/utils/format'

defineProps({ modelValue: { type: Boolean, default: false } })
const emit = defineEmits(['update:modelValue'])

const tokens = ref([])
const teams = ref([])
const loading = ref(false)
const keyword = ref('')
const includeRevoked = ref(false)

const filtered = computed(() => {
  const k = keyword.value.trim().toLowerCase()
  if (!k) return tokens.value
  return tokens.value.filter(t => [t.username, t.name, t.prefix].some(v => (v || '').toLowerCase().includes(k)))
})
const teamName = (id) => teams.value.find(t => t.id === id)?.name || `#${id}`

function state(row) {
  if (row.revoked_at) return { label: '已吊销', type: 'info' }
  const exp = row.expires_at ? parseDate(row.expires_at) : null
  if (exp && exp.getTime() < Date.now()) return { label: '已过期', type: 'warning' }
  return { label: '有效', type: 'success' }
}

async function load() {
  loading.value = true
  try {
    const [list, teamList] = await Promise.all([
      getAllTokens({ include_revoked: includeRevoked.value }),
      teams.value.length ? Promise.resolve(teams.value) : getTeams()
    ])
    tokens.value = list
    teams.value = teamList
  } catch (e) {
    // 错误提示由请求拦截器统一给出
  } finally {
    loading.value = false
  }
}

async function revoke(row) {
  try {
    await ElMessageBox.confirm(`吊销 ${row.username} 的 Token "${row.name}"？使用它的脚本会立即失效。`, '吊销 API Token',
      { type: 'warning' })
    await revokeToken(row.id)
    ElMessage.success('已吊销')
    load()
  } catch (e) {
    notifyError(e, '吊销失败')
  }
}
</script>

<style scoped>
.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}
</style>
