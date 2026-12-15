<template>
  <div class="audit-logs">
    <div class="page-header">
      <h3>操作审计</h3>
      <span class="page-subtitle" v-if="!userStore.isAdmin">只显示你有 audit:read 的团队的记录</span>
    </div>
    <div class="filters">
      <el-date-picker
        v-model="filters.range"
        type="datetimerange"
        size="small"
        start-placeholder="开始时间"
        end-placeholder="结束时间"
        value-format="YYYY-MM-DDTHH:mm:ss"
        style="width: 340px"
      />
      <el-input v-model="filters.username" placeholder="操作者" size="small" style="width:120px" clearable />
      <el-input v-model="filters.action" placeholder="动作（如 spider.* 或 user.create）" size="small"
                style="width:220px" clearable />
      <el-select v-model="filters.resource_type" clearable placeholder="资源类型" size="small" style="width:120px">
        <el-option v-for="(label, value) in resourceMap" :key="value" :label="label" :value="value" />
      </el-select>
      <el-input v-model="filters.resource_id" placeholder="资源 ID" size="small" style="width:90px" clearable />
      <el-select v-model="filters.team_id" clearable placeholder="团队" size="small" style="width:140px">
        <el-option v-for="t in auditTeams" :key="t.id" :label="t.name" :value="t.id" />
      </el-select>
      <el-select v-model="filters.result" clearable placeholder="结果" size="small" style="width:100px">
        <el-option label="成功" value="success" />
        <el-option label="拒绝" value="denied" />
        <el-option label="失败" value="failed" />
      </el-select>
      <el-button size="small" type="primary" @click="search">查询</el-button>
      <el-button size="small" @click="reset">重置</el-button>
    </div>

    <el-table :data="logs" v-loading="loading" stripe>
      <el-table-column type="expand">
        <template #default="{ row }">
          <div class="expand">
            <div><b>请求：</b>{{ row.method }} {{ row.path }}（request_id {{ row.request_id || '-' }}）</div>
            <div><b>来源：</b>{{ row.ip || '-' }} · {{ row.user_agent || '-' }}</div>
            <div v-if="row.token_id"><b>API Token：</b>#{{ row.token_id }}</div>
            <div v-if="row.detail"><b>详情：</b>{{ row.detail }}</div>
            <pre v-if="row.changes" class="changes">{{ JSON.stringify(row.changes, null, 2) }}</pre>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="created_at" label="时间" width="170">
        <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="操作者" width="130">
        <template #default="{ row }">
          {{ row.username || '-' }}
          <el-tag v-if="row.actor_type && row.actor_type !== 'user'" size="small" type="info">{{ row.actor_type }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="action" label="动作" min-width="170" show-overflow-tooltip />
      <el-table-column label="结果" width="80">
        <template #default="{ row }">
          <el-tag :type="resultType(row.result)" size="small">{{ resultLabel(row.result) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="资源" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">
          {{ resourceLabel(row.resource_type) }}
          <span v-if="row.resource_id">#{{ row.resource_id }}</span>
          <span v-if="row.resource_name"> {{ row.resource_name }}</span>
        </template>
      </el-table-column>
      <el-table-column label="团队" width="120">
        <template #default="{ row }">{{ teamName(row.team_id) }}</template>
      </el-table-column>
      <el-table-column prop="ip" label="IP" width="130" />
    </el-table>

    <Pagination
      v-model:current-page="currentPage"
      v-model:page-size="pageSize"
      :total="total"
      @change="loadLogs"
    />
  </div>
</template>

<script setup>
import { computed, ref, reactive, onMounted } from 'vue'
import { getAuditLogs } from '@/api/audit'
import { useUserStore } from '@/stores/user'
import Pagination from '@/components/Pagination.vue'

const userStore = useUserStore()
const logs = ref([])
const loading = ref(false)
const total = ref(0)
const currentPage = ref(1)
const pageSize = ref(20)
const emptyFilters = () => ({
  range: null, username: '', action: '', resource_type: '', resource_id: '',
  team_id: userStore.currentTeamId || null, result: ''
})
const filters = reactive(emptyFilters())

const auditTeams = computed(() => userStore.isAdmin ? userStore.teams : userStore.teamsWith('audit:read'))
const teamName = (id) => (id ? (userStore.teams.find(t => t.id === id)?.name || `#${id}`) : '-')

const formatTime = (t) => t ? new Date(t).toLocaleString('zh-CN') : '-'
const resultLabel = (r) => ({ success: '成功', denied: '拒绝', failed: '失败' }[r] || r || '-')
const resultType = (r) => ({ success: 'success', denied: 'danger', failed: 'warning' }[r] || 'info')

const resourceMap = {
  project: '项目', spider: '爬虫', schedule: '调度', task: '任务', node: '节点', server: '服务器',
  user: '用户', team: '团队', team_member: '团队成员', api_token: 'API Token', git_credential: '共享凭据',
  alert_rule: '告警规则', alert_channel: '通知通道', alert_record: '告警记录'
}
const resourceLabel = (r) => resourceMap[r] || r || '-'

const loadLogs = async ({ page, size } = {}) => {
  loading.value = true
  try {
    if (page) currentPage.value = page
    if (size) pageSize.value = size
    const params = { skip: (currentPage.value - 1) * pageSize.value, limit: pageSize.value }
    for (const key of ['username', 'action', 'resource_type', 'resource_id', 'team_id', 'result']) {
      if (filters[key]) params[key] = filters[key]
    }
    if (filters.range?.length === 2) {
      params.start = filters.range[0]
      params.end = filters.range[1]
    }
    const res = await getAuditLogs(params)
    logs.value = res.items || []
    total.value = res.total || 0
  } catch (e) {
    // 错误提示由请求拦截器统一给出
  } finally { loading.value = false }
}

const search = () => loadLogs({ page: 1 })
const reset = () => {
  Object.assign(filters, emptyFilters(), { team_id: null })
  loadLogs({ page: 1 })
}

onMounted(() => loadLogs())
</script>

<style scoped>
.page-header { display: flex; align-items: baseline; gap: 12px; margin-bottom: 12px; }
.page-subtitle { font-size: 13px; color: var(--cp-text-secondary); }
.filters { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.expand { padding: 4px 16px; font-size: 13px; line-height: 1.8; }
.changes { margin: 6px 0 0; padding: 8px; background: var(--cp-page-bg); border-radius: 4px; font-size: 12px; }
</style>
