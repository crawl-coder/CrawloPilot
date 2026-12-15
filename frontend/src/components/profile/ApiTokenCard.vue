<template>
  <el-card class="profile-card cp-animate-in" shadow="never" v-loading="loading">
    <template #header>
      <div class="panel-header">
        <div class="panel-title">
          <span class="panel-icon icon-key"><el-icon><Key /></el-icon></span>
          <h3>API Token</h3>
        </div>
        <el-button type="primary" size="small" @click="openCreate">新建 Token</el-button>
      </div>
    </template>

    <div class="card-tip">
      用于脚本、CI 或 Prometheus 抓取（<code>Authorization: Bearer cpt_...</code>）。有效权限 = 你的权限 ∩ 所选范围；
      不选范围表示与你的权限相同。明文只在创建时显示一次。
    </div>

    <el-table :data="tokens" size="small" empty-text="还没有 API Token">
      <el-table-column prop="name" label="名称" min-width="120" />
      <el-table-column label="前缀" width="140">
        <template #default="{ row }"><code>cpt_{{ row.prefix }}_…</code></template>
      </el-table-column>
      <el-table-column label="团队" width="120">
        <template #default="{ row }">{{ row.team_id ? teamName(row.team_id) : '不限' }}</template>
      </el-table-column>
      <el-table-column label="范围" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ row.scopes?.length ? row.scopes.join(', ') : '与本人权限相同' }}</template>
      </el-table-column>
      <el-table-column label="创建时间" width="160">
        <template #default="{ row }">{{ row.created_at ? formatDateTime(row.created_at) : '—' }}</template>
      </el-table-column>
      <el-table-column label="过期时间" width="160">
        <template #default="{ row }">{{ row.expires_at ? formatDateTime(row.expires_at) : '永不' }}</template>
      </el-table-column>
      <el-table-column label="最近使用" width="160">
        <template #default="{ row }">
          <span :title="row.last_used_ip || ''">{{ row.last_used_at ? formatDateTime(row.last_used_at) : '—' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="80">
        <template #default="{ row }">
          <el-tag :type="tokenState(row).type" size="small">{{ tokenState(row).label }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="80">
        <template #default="{ row }">
          <el-button v-if="!row.revoked_at" size="small" type="danger" link @click="revoke(row)">吊销</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="dialogVisible" title="新建 API Token" width="520px" @closed="created = null">
      <template v-if="!created">
        <el-form :model="form" label-width="80px">
          <el-form-item label="名称" required>
            <el-input v-model="form.name" maxlength="128" placeholder="如 prometheus / ci" />
          </el-form-item>
          <el-form-item label="限定团队">
            <el-select v-model="form.team_id" clearable placeholder="不限（所有团队）" style="width: 100%">
              <el-option v-for="t in memberTeams" :key="t.id" :label="t.name" :value="t.id" />
            </el-select>
          </el-form-item>
          <el-form-item label="权限范围">
            <el-select v-model="form.scopes" multiple filterable clearable placeholder="不选 = 与本人权限相同"
                       style="width: 100%">
              <el-option-group label="整组（资源:*）">
                <el-option v-for="g in scopeGroups" :key="g" :label="`${g}:*`" :value="`${g}:*`" />
              </el-option-group>
              <el-option-group label="单项权限">
                <el-option v-for="p in permissionOptions" :key="p.code" :label="`${p.code}（${p.label}）`" :value="p.code" />
              </el-option-group>
            </el-select>
          </el-form-item>
          <el-form-item label="有效期">
            <el-select v-model="form.expires_in_days" style="width: 100%">
              <el-option label="30 天" :value="30" />
              <el-option label="90 天" :value="90" />
              <el-option label="365 天" :value="365" />
              <el-option label="永不过期" :value="null" />
            </el-select>
          </el-form-item>
        </el-form>
      </template>
      <template v-else>
        <el-alert type="warning" :closable="false" show-icon
                  title="请立即复制保存，关闭后无法再次查看明文" />
        <el-input class="token-plain" :model-value="created.token" readonly>
          <template #append>
            <el-button @click="copy(created.token)">复制</el-button>
          </template>
        </el-input>
      </template>
      <template #footer>
        <el-button @click="dialogVisible = false">{{ created ? '完成' : '取消' }}</el-button>
        <el-button v-if="!created" type="primary" :loading="saving" :disabled="!form.name" @click="create">创建</el-button>
      </template>
    </el-dialog>
  </el-card>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Key } from '@element-plus/icons-vue'
import { createMyToken, getMyTokens, getPermissionCatalog, revokeMyToken } from '@/api/auth'
import { notifyError } from '@/api/request'
import { useUserStore } from '@/stores/user'
import { formatDateTime } from '@/utils/common'
import { parseDate } from '@/utils/format'

const userStore = useUserStore()
const tokens = ref([])
const loading = ref(false)
const saving = ref(false)
const dialogVisible = ref(false)
const created = ref(null)
const catalog = ref({ permissions: [] })
const form = reactive({ name: '', team_id: null, scopes: [], expires_in_days: 90 })

const memberTeams = computed(() => userStore.teams.filter(t => t.role || userStore.isAdmin))
const permissionOptions = computed(() => (catalog.value.permissions || [])
  .filter(p => userStore.isAdmin || !p.platform))
// 后端 normalize_scopes 也接受"资源:*"整组通配
const scopeGroups = computed(() => [...new Set(permissionOptions.value.map(p => p.code.split(':')[0]))])
const teamName = (id) => userStore.teams.find(t => t.id === id)?.name || `#${id}`

function tokenState(row) {
  if (row.revoked_at) return { label: '已吊销', type: 'info' }
  const exp = row.expires_at ? parseDate(row.expires_at) : null
  if (exp && exp.getTime() < Date.now()) return { label: '已过期', type: 'warning' }
  return { label: '有效', type: 'success' }
}

async function load() {
  loading.value = true
  try {
    tokens.value = await getMyTokens()
  } catch (e) {
    // 错误提示由请求拦截器统一给出
  } finally {
    loading.value = false
  }
}

function openCreate() {
  Object.assign(form, { name: '', team_id: null, scopes: [], expires_in_days: 90 })
  created.value = null
  dialogVisible.value = true
}

async function create() {
  saving.value = true
  try {
    created.value = await createMyToken({ ...form })
    load()
  } catch (e) {
    // 错误提示由请求拦截器统一给出
  } finally {
    saving.value = false
  }
}

async function revoke(row) {
  try {
    await ElMessageBox.confirm(`吊销后使用 "${row.name}" 的脚本会立即失效，确定吗？`, '吊销 API Token', { type: 'warning' })
    await revokeMyToken(row.id)
    ElMessage.success('已吊销')
    load()
  } catch (e) {
    notifyError(e, '吊销失败')
  }
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选择复制')
  }
}

onMounted(async () => {
  load()
  try {
    catalog.value = await getPermissionCatalog()
  } catch (e) { /* 忽略 */ }
})
</script>

<style scoped>
@import './profile-shared.css';

.token-plain {
  margin-top: 12px;
  font-family: monospace;
}
</style>
