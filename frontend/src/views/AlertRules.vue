<template>
  <div class="alert-rules">
    <div class="page-header">
      <h3>告警规则</h3>
      <div class="filters">
        <el-select v-model="filters.team_id" clearable placeholder="全部团队" size="small" style="width: 150px" @change="reload">
          <el-option v-for="t in teamOptions" :key="t.id" :label="t.name" :value="t.id" />
        </el-select>
        <el-select v-model="filters.scope_type" clearable placeholder="作用域" size="small" style="width: 130px" @change="reload">
          <el-option v-for="s in scopeTypes" :key="s.value" :label="s.label" :value="s.value" />
        </el-select>
        <el-select v-model="filters.rule_type" clearable placeholder="规则类型" size="small" style="width: 160px" @change="reload">
          <el-option v-for="t in ruleTypes" :key="t.value" :label="t.label" :value="t.value" />
        </el-select>
        <el-select v-model="filters.enabled" clearable placeholder="启用状态" size="small" style="width: 120px" @change="reload">
          <el-option label="已启用" :value="true" />
          <el-option label="已停用" :value="false" />
        </el-select>
        <el-button size="small" @click="reload">刷新</el-button>
        <el-button v-if="canWrite" type="primary" size="small" @click="openCreate">新建规则</el-button>
      </div>
    </div>

    <el-table v-loading="loading" :data="rules" stripe>
      <el-table-column prop="name" label="规则名称" min-width="140" />
      <el-table-column label="类型" width="130">
        <template #default="{ row }">
          <el-tag size="small">{{ ruleTypeLabel(row.rule_type) }}</el-tag>
          <el-tooltip v-if="row.available === false" :content="row.unavailable_reason || '暂不可用'" placement="top">
            <el-tag size="small" type="info" style="margin-left: 4px">暂不可用</el-tag>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column label="作用域" min-width="150" show-overflow-tooltip>
        <template #default="{ row }">{{ scopeLabel(row) }}</template>
      </el-table-column>
      <el-table-column label="级别" width="90">
        <template #default="{ row }">
          <el-tag :type="severityType(row.severity)" size="small">{{ row.severity }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="参数" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ configSummary(row) }}</template>
      </el-table-column>
      <el-table-column label="绑定渠道" min-width="140">
        <template #default="{ row }">
          <el-tag v-for="c in row.channels || []" :key="c.id" size="small" style="margin-right: 4px">
            {{ c.name }}
          </el-tag>
          <span v-if="!(row.channels || []).length" class="muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="启用" width="80">
        <template #default="{ row }">
          <el-switch :model-value="row.enabled" :disabled="!canEditRule(row)" @change="toggleRule(row)" />
        </template>
      </el-table-column>
      <el-table-column label="静默" width="150">
        <template #default="{ row }">
          <template v-if="isSilenced(row)">
            <el-tag type="info" size="small">剩余 {{ remainingText(row) }}</el-tag>
            <el-button v-if="canEditRule(row)" link size="small" type="primary" @click="doUnsilence(row)">解除</el-button>
          </template>
          <el-button v-else-if="canEditRule(row)" link size="small" @click="openSilence(row)">静默</el-button>
          <span v-else class="muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="150" fixed="right">
        <template #default="{ row }">
          <template v-if="canEditRule(row)">
            <el-button size="small" @click="openEdit(row)">编辑</el-button>
            <el-button size="small" type="danger" @click="handleDelete(row)">删除</el-button>
          </template>
          <span v-else class="muted">只读</span>
        </template>
      </el-table-column>
    </el-table>

    <Pagination
      v-model:current-page="page"
      v-model:page-size="pageSize"
      :total="total"
      :page-sizes="[10, 20, 50]"
      @change="loadRules"
    />

    <!-- 新建 / 编辑规则 -->
    <AlertRuleFormDialog
      v-model="dialogVisible"
      :rule="editingRule"
      :projects="projects"
      :spiders="spiders"
      :channels="channels"
      @saved="loadRules"
    />

    <!-- 静默 -->
    <el-dialog v-model="silenceVisible" title="静默规则" width="420px">
      <el-form label-width="90px">
        <el-form-item label="静默方式">
          <el-radio-group v-model="silenceForm.mode">
            <el-radio label="minutes">按分钟</el-radio>
            <el-radio label="until">到指定时间</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="silenceForm.mode === 'minutes'" label="分钟数">
          <el-input-number v-model="silenceForm.minutes" :min="1" />
        </el-form-item>
        <el-form-item v-else label="截止时间">
          <el-date-picker
            v-model="silenceForm.until"
            type="datetime"
            value-format="YYYY-MM-DDTHH:mm:ss"
            placeholder="选择时间"
          />
        </el-form-item>
        <div class="form-hint">静默期间不出新记录也不发通知（已有触发中的记录保留）。</div>
      </el-form>
      <template #footer>
        <el-button @click="silenceVisible = false">取消</el-button>
        <el-button type="primary" :loading="silencing" @click="submitSilence">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import Pagination from '@/components/Pagination.vue'
import AlertRuleFormDialog from '@/components/alert/AlertRuleFormDialog.vue'
import { RULE_TYPES as ruleTypes, SCOPE_TYPES as scopeTypes, ruleTypeLabel, configSummary } from '@/components/alert/alertRuleMeta'
import { notifyError } from '@/api/request'
import { getProjects } from '@/api/project'
import { getSpiders } from '@/api/spider'
import { fetchAllPages } from '@/utils/pagination'
import { useUserStore } from '@/stores/user'
import {
  getAlertRules, updateAlertRule, deleteAlertRule,
  silenceAlertRule, unsilenceAlertRule, getAlertChannels,
} from '@/api/alert'

const userStore = useUserStore()
const canWrite = computed(() => userStore.canAny('alert:write'))
// 行级：团队规则看所属团队的 alert:write；平台级规则（team_id 为空）需要 platform:alerts
const canEditRule = (row) => (row?.team_id ? userStore.can('alert:write', row.team_id) : userStore.can('platform:alerts'))

const rules = ref([])
const loading = ref(false)
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const filters = reactive({ team_id: null, scope_type: null, rule_type: null, enabled: null })

const projects = ref([])
const spiders = ref([])
const channels = ref([])

const teamOptions = computed(() => userStore.teams || [])

const severityType = (s) => ({ critical: 'danger', warning: 'warning', info: '' }[s] || '')
const teamName = (id) => teamOptions.value.find(t => Number(t.id) === Number(id))?.name || `团队#${id}`
const projectName = (id) => projects.value.find(p => p.id === id)?.name || `项目#${id}`
const spiderName = (id) => spiders.value.find(s => s.id === id)?.name || `爬虫#${id}`

const scopeLabel = (row) => {
  const ref = row.scope_ref || {}
  if (row.scope_type === 'project') return `项目：${projectName(row.project_id || ref.project_id)}`
  if (row.scope_type === 'spider') return `爬虫：${spiderName(row.spider_id || ref.spider_id)}`
  if (row.scope_type === 'server_label') {
    const parts = Object.entries(ref).map(([k, v]) => `${k}=${v}`)
    return `服务器标签：${parts.join(', ') || '-'}`
  }
  return `团队：${row.team_id ? teamName(row.team_id) : '平台级'}`
}

// 新建 / 编辑对话框
const dialogVisible = ref(false)
const editingRule = ref(null)

const loadOptions = async () => {
  try {
    const [projRes, spiderRes, chRes] = await Promise.all([
      fetchAllPages(getProjects),
      fetchAllPages(getSpiders),
      getAlertChannels(),
    ])
    projects.value = projRes.items || projRes || []
    spiders.value = spiderRes.items || spiderRes || []
    channels.value = Array.isArray(chRes) ? chRes : (chRes.items || [])
  } catch (e) {
    // 选项加载失败不阻挡列表展示
  }
}

const loadRules = async () => {
  loading.value = true
  try {
    const params = { skip: (page.value - 1) * pageSize.value, limit: pageSize.value }
    if (filters.team_id) params.team_id = filters.team_id
    if (filters.scope_type) params.scope_type = filters.scope_type
    if (filters.rule_type) params.rule_type = filters.rule_type
    if (filters.enabled !== null && filters.enabled !== '') params.enabled = filters.enabled
    const res = await getAlertRules(params)
    rules.value = res.items || []
    total.value = res.total || 0
  } catch (e) {
    notifyError(e, '加载告警规则失败')
  } finally {
    loading.value = false
  }
}

const reload = () => {
  page.value = 1
  loadRules()
}

const openCreate = () => {
  editingRule.value = null
  dialogVisible.value = true
}

const openEdit = (row) => {
  editingRule.value = row
  dialogVisible.value = true
}

const toggleRule = async (row) => {
  const next = !row.enabled
  try {
    await updateAlertRule(row.id, { enabled: next })
    row.enabled = next
  } catch (e) {
    notifyError(e, '切换启用状态失败')
  }
}

const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(`确认删除规则「${row.name}」？关联告警记录也会删除。`, '提示', { type: 'warning' })
  } catch { return }
  try {
    await deleteAlertRule(row.id)
    ElMessage.success('规则已删除')
    loadRules()
  } catch (e) { notifyError(e, '删除失败') }
}

const isSilenced = (row) => {
  if (!row.silent_until) return false
  return new Date(row.silent_until) > new Date()
}
const remainingText = (row) => {
  const ms = new Date(row.silent_until).getTime() - Date.now()
  if (ms <= 0) return '0 分钟'
  const mins = Math.ceil(ms / 60000)
  if (mins >= 60) return `${Math.floor(mins / 60)} 小时 ${mins % 60} 分钟`
  return `${mins} 分钟`
}

const silenceVisible = ref(false)
const silencing = ref(false)
const silenceTarget = ref(null)
const silenceForm = reactive({ mode: 'minutes', minutes: 30, until: null })

const openSilence = (row) => {
  silenceTarget.value = row
  silenceForm.mode = 'minutes'
  silenceForm.minutes = 30
  silenceForm.until = null
  silenceVisible.value = true
}

const submitSilence = async () => {
  const row = silenceTarget.value
  if (!row) return
  const payload = silenceForm.mode === 'minutes'
    ? { minutes: silenceForm.minutes }
    : { until: silenceForm.until }
  if (silenceForm.mode === 'until' && !silenceForm.until) {
    ElMessage.warning('请选择静默截止时间'); return
  }
  silencing.value = true
  try {
    await silenceAlertRule(row.id, payload)
    ElMessage.success('已静默')
    silenceVisible.value = false
    loadRules()
  } catch (e) {
    notifyError(e, '静默失败')
  } finally {
    silencing.value = false
  }
}

const doUnsilence = async (row) => {
  try {
    await unsilenceAlertRule(row.id)
    ElMessage.success('已解除静默')
    loadRules()
  } catch (e) {
    notifyError(e, '解除静默失败')
  }
}

onMounted(async () => {
  if (!userStore.user) {
    try { await userStore.fetchUser() } catch (e) { /* 由请求拦截器处理 */ }
  }
  await loadOptions()
  await loadRules()
})
</script>

<style scoped>
.alert-rules { padding: 4px; }
.page-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; flex-wrap: wrap; gap: 8px; }
.filters { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.form-hint { margin-left: 8px; color: #999; font-size: 12px; }
.muted { color: #999; }
</style>
