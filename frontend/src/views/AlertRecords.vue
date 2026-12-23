<template>
  <div class="alert-records">
    <div class="page-header">
      <h3>告警记录</h3>
      <div class="filters">
        <el-select v-model="filters.team_id" clearable placeholder="全部团队" size="small" style="width: 130px" @change="reload">
          <el-option v-for="t in teamOptions" :key="t.id" :label="t.name" :value="t.id" />
        </el-select>
        <el-select v-model="filters.status" clearable placeholder="状态" size="small" style="width: 110px" @change="reload">
          <el-option label="触发中" value="firing" />
          <el-option label="已恢复" value="resolved" />
        </el-select>
        <el-select v-model="filters.severity" clearable placeholder="严重级别" size="small" style="width: 120px" @change="reload">
          <el-option label="critical" value="critical" />
          <el-option label="warning" value="warning" />
          <el-option label="info" value="info" />
        </el-select>
        <el-select v-model="filters.rule_id" clearable filterable placeholder="规则" size="small" style="width: 160px" @change="reload">
          <el-option v-for="r in ruleOptions" :key="r.id" :label="r.name" :value="r.id" />
        </el-select>
        <el-select v-model="filters.acknowledged" clearable placeholder="确认状态" size="small" style="width: 120px" @change="reload">
          <el-option label="未确认" :value="false" />
          <el-option label="已确认" :value="true" />
        </el-select>
        <el-date-picker
          v-model="timeRange"
          type="datetimerange"
          size="small"
          value-format="YYYY-MM-DDTHH:mm:ss"
          start-placeholder="开始时间"
          end-placeholder="结束时间"
          style="width: 340px"
          @change="reload"
        />
        <el-button size="small" @click="loadRecords">刷新</el-button>
        <el-button v-if="canWrite" size="small" type="primary" :disabled="!selectedIds.length" @click="handleBatchAck">
          批量确认（{{ selectedIds.length }}）
        </el-button>
      </div>
    </div>

    <el-table
      v-loading="loading"
      :data="records"
      stripe
      :row-key="row => row.id"
      @selection-change="onSelectionChange"
    >
      <el-table-column v-if="canWrite" type="selection" width="44" />
      <el-table-column label="状态" width="96">
        <template #default="{ row }">
          <el-tag :type="row.status === 'resolved' ? 'success' : 'danger'" size="small">
            {{ row.status === 'resolved' ? '已恢复' : '触发中' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="规则 / 类型" min-width="140">
        <template #default="{ row }">
          <div>{{ row.rule_name || `规则#${row.rule_id}` }}</div>
          <div class="sub-text">{{ row.event_type }}</div>
        </template>
      </el-table-column>
      <el-table-column prop="target_name" label="对象" width="120" show-overflow-tooltip />
      <el-table-column prop="message" label="消息" min-width="200" show-overflow-tooltip />
      <el-table-column prop="severity" label="级别" width="84">
        <template #default="{ row }">
          <el-tag :type="severityType(row.severity)" size="small">{{ row.severity }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="命中" width="64" align="center">
        <template #default="{ row }">{{ row.occurrence_count || 1 }}</template>
      </el-table-column>
      <!-- 首次 / 最近 / 恢复合为一列：三列各 160px 时表格超出常见屏宽，最近时间被固定的操作列遮住 -->
      <el-table-column label="时间" width="210">
        <template #default="{ row }">
          <div class="time-line"><span class="time-label">首次</span>{{ formatTime(row.first_seen_at || row.created_at) }}</div>
          <div class="time-line"><span class="time-label">最近</span>{{ formatTime(row.last_seen_at || row.created_at) }}</div>
          <div v-if="row.resolved_at" class="time-line"><span class="time-label">恢复</span>{{ formatTime(row.resolved_at) }}</div>
        </template>
      </el-table-column>
      <el-table-column label="确认" width="80">
        <template #default="{ row }">
          <el-tag :type="row.acknowledged ? 'success' : 'info'" size="small">
            {{ row.acknowledged ? '已确认' : '未确认' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column v-if="canWrite" label="操作" width="140" fixed="right">
        <template #default="{ row }">
          <el-button v-if="!row.acknowledged && canEditRecord(row)" size="small" type="primary" plain @click="handleAck(row)">确认</el-button>
          <el-button v-if="row.status !== 'resolved' && canEditRecord(row)" size="small" type="success" plain @click="handleResolve(row)">解决</el-button>
        </template>
      </el-table-column>
    </el-table>

    <Pagination
      v-model:current-page="page"
      v-model:page-size="pageSize"
      :total="total"
      :page-sizes="[10, 20, 50, 100]"
      @change="loadRecords"
    />
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import Pagination from '@/components/Pagination.vue'
import { notifyError } from '@/api/request'
import { useUserStore } from '@/stores/user'
import { fetchAllPages } from '@/utils/pagination'
import {
  getAlertRecords, acknowledgeAlertRecord, batchAcknowledgeAlertRecords,
  resolveAlertRecord, getAlertRules,
} from '@/api/alert'

const userStore = useUserStore()
const canWrite = computed(() => userStore.canAny('alert:write'))
const canEditRecord = (row) => (row?.team_id ? userStore.can('alert:write', row.team_id) : userStore.can('platform:alerts'))
const teamOptions = computed(() => userStore.teams || [])

const records = ref([])
const ruleOptions = ref([])
const loading = ref(false)
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const timeRange = ref(null)
const selectedIds = ref([])
const filters = reactive({
  team_id: userStore.currentTeamId || null,
  status: null,
  severity: null,
  rule_id: null,
  acknowledged: null,
})

const severityType = (s) => ({ critical: 'danger', warning: 'warning', info: '' }[s] || '')
const formatTime = (t) => t ? new Date(t).toLocaleString('zh-CN') : '-'

const onSelectionChange = (rows) => {
  selectedIds.value = rows.map(r => r.id)
}

const loadRules = async () => {
  try {
    const res = await fetchAllPages(getAlertRules)
    ruleOptions.value = res.items || []
  } catch (e) { /* 筛选选项加载失败不阻断列表 */ }
}

const loadRecords = async () => {
  loading.value = true
  try {
    const params = { skip: (page.value - 1) * pageSize.value, limit: pageSize.value }
    if (filters.team_id) params.team_id = filters.team_id
    if (filters.status) params.status = filters.status
    if (filters.severity) params.severity = filters.severity
    if (filters.rule_id) params.rule_id = filters.rule_id
    if (filters.acknowledged !== null && filters.acknowledged !== '') params.acknowledged = filters.acknowledged
    if (timeRange.value?.length === 2) {
      params.start_time = timeRange.value[0]
      params.end_time = timeRange.value[1]
    }
    const res = await getAlertRecords(params)
    records.value = res.items || []
    total.value = res.total || 0
  } catch (e) {
    notifyError(e, '加载告警记录失败')
  } finally {
    loading.value = false
  }
}

const reload = () => {
  page.value = 1
  loadRecords()
}

const handleAck = async (row) => {
  try {
    await acknowledgeAlertRecord(row.id)
    row.acknowledged = true
    ElMessage.success('已确认')
  } catch (e) { notifyError(e, '确认失败') }
}

const handleBatchAck = async () => {
  if (!selectedIds.value.length) return
  try {
    const res = await batchAcknowledgeAlertRecords(selectedIds.value)
    ElMessage.success(`已确认 ${res.updated || 0} 条`)
    loadRecords()
  } catch (e) { notifyError(e, '批量确认失败') }
}

const handleResolve = async (row) => {
  try {
    await ElMessageBox.confirm(`确认手动解决告警「${row.rule_name || row.event_type}」？`, '提示', { type: 'warning' })
  } catch { return }
  try {
    await resolveAlertRecord(row.id)
    ElMessage.success('已解决（已恢复）')
    loadRecords()
  } catch (e) { notifyError(e, '解决失败') }
}

onMounted(async () => {
  if (!userStore.user) {
    try { await userStore.fetchUser() } catch (e) { /* 拦截器处理 */ }
  }
  await loadRules()
  await loadRecords()
})
</script>

<style scoped>
.alert-records { padding: 4px; }
.page-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; flex-wrap: wrap; gap: 8px; }
.filters { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.sub-text { color: #999; font-size: 12px; }
.time-line {
  font-size: 12px;
  line-height: 1.6;
  white-space: nowrap;
}
.time-label {
  color: var(--el-text-color-secondary);
  margin-right: 6px;
}
</style>
