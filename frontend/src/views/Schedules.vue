<template>
  <div class="schedules-page">
    <!-- 筛选栏 -->
    <div class="page-toolbar">
      <div class="filters">
        <el-select
          v-model="filters.enabled"
          placeholder="全部状态"
          clearable
          style="width: 140px"
          @change="loadSchedules"
        >
          <el-option label="已启用" :value="true" />
          <el-option label="已停用" :value="false" />
        </el-select>
        <el-button type="primary" :loading="loading" @click="loadSchedules">
          <el-icon><Refresh /></el-icon>&nbsp;刷新
        </el-button>
        <el-button v-if="canWriteAny" type="success" @click="openCreate">
          <el-icon><Plus /></el-icon>&nbsp;新建定时任务
        </el-button>
      </div>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="一个爬虫可配置多条定时任务；创建/编辑可在爬虫表单，也可在此新建"
        style="flex: 1; margin-left: 16px"
      />
    </div>

    <!-- 调度列表 -->
    <el-card shadow="never" class="table-card">
      <el-table v-loading="loading" :data="pagedSchedules" empty-text="暂无定时任务">
        <el-table-column label="爬虫" min-width="180">
          <template #default="{ row }">
            <el-link type="primary" @click="goSpider(row)">{{ row.spider_name }}</el-link>
          </template>
        </el-table-column>

        <el-table-column label="触发方式" width="120">
          <template #default="{ row }">
            <el-tag :type="typeTagType(row.schedule_type)" size="small">
              {{ typeText(row.schedule_type) }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="目标" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">{{ formatTarget(row) }}</template>
        </el-table-column>

        <el-table-column label="触发配置" min-width="160">
          <template #default="{ row }">
            <span v-if="row.schedule_type === 'cron'" class="mono">{{ row.cron_expr }}</span>
            <span v-else-if="row.schedule_type === 'interval'">
              每 {{ formatInterval(row.interval_seconds) }}
            </span>
            <span v-else-if="row.schedule_type === 'once'">
              {{ formatDateTime(row.run_at) }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="下次运行" width="180">
          <template #default="{ row }">
            <span v-if="row.enabled && (row.next_fire_at || row.next_run_time)" class="nowrap">
              {{ formatDateTime(row.next_fire_at || row.next_run_time) }}
            </span>
            <span v-else>-</span>
          </template>
        </el-table-column>

        <el-table-column label="策略" width="150">
          <template #default="{ row }">
            <el-tag size="small" type="info" style="margin-right: 4px">
              {{ overlapText(row.overlap_policy) }}
            </el-tag>
            <el-tag size="small" :type="row.misfire_policy === 'run_once' ? 'warning' : 'info'">
              {{ misfireText(row.misfire_policy) }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="上次运行" width="180">
          <template #default="{ row }">
            <span v-if="row.last_run_at" class="nowrap">{{ formatDateTime(row.last_run_at) }}</span>
            <span v-else>-</span>
          </template>
        </el-table-column>

        <el-table-column label="最近结果" width="100">
          <template #default="{ row }">
            <el-tag v-if="row.last_run_status" :type="statusTagType(row.last_run_status)" size="small">
              {{ statusText(row.last_run_status) }}
            </el-tag>
            <span v-else>-</span>
          </template>
        </el-table-column>

        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-switch
              :model-value="row.enabled"
              :disabled="!canWrite(row)"
              :loading="togglingId === row.id"
              @change="toggle(row)"
            />
          </template>
        </el-table-column>

        <el-table-column label="操作" width="300" fixed="right">
          <template #default="{ row }">
            <div class="row-actions">
              <template v-if="canWrite(row)">
                <el-button size="small" @click="openEdit(row)">编辑</el-button>
                <el-button size="small" type="success" plain @click="runNow(row)">
                  运行
                </el-button>
                <el-button size="small" type="danger" plain @click="remove(row)">
                  删除
                </el-button>
              </template>
              <el-button size="small" @click="showFires(row)">记录</el-button>
              <el-button size="small" @click="showHistory(row)">历史</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
      <Pagination
        v-if="schedules.length > pageSize"
        v-model:current-page="currentPage"
        v-model:page-size="pageSize"
        :total="schedules.length"
        :page-sizes="[10, 20, 50, 100]"
        @change="onPageChange"
      />
    </el-card>

    <!-- 新建/编辑定时任务对话框 -->
    <el-dialog v-model="createVisible" :title="editingId ? '编辑定时任务' : '新建定时任务'" width="560px">
      <el-form :model="createForm" label-width="100px">
        <el-form-item label="项目" required>
          <el-select
            v-model="createForm.project_id"
            placeholder="选择项目"
            filterable
            :disabled="!!editingId"
            style="width: 100%"
            @change="onProjectChange"
          >
            <el-option
              v-for="p in projectOptions"
              :key="p.id"
              :label="p.name"
              :value="p.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="爬虫" required>
          <el-select
            v-model="createForm.spider_id"
            placeholder="选择爬虫"
            filterable
            :disabled="!!editingId"
            style="width: 100%"
          >
            <el-option
              v-for="s in filteredSpiderOptions"
              :key="s.id"
              :label="`${s.name}${s.project_name ? '（' + s.project_name + '）' : ''}`"
              :value="s.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="触发方式">
          <el-radio-group v-model="createForm.schedule_type">
            <el-radio value="cron">Cron</el-radio>
            <el-radio value="interval">间隔</el-radio>
            <el-radio value="once">一次</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="createForm.schedule_type === 'cron'" label="Cron" required>
          <el-input v-model="createForm.cron_expr" placeholder="如 */5 * * * *（每5分钟）" />
        </el-form-item>

        <el-form-item v-if="createForm.schedule_type === 'interval'" label="间隔(分钟)" required>
          <el-input-number v-model="createForm.interval_minutes" :min="1" :max="10080" />
        </el-form-item>

        <el-form-item v-if="createForm.schedule_type === 'once'" label="运行时间" required>
          <el-date-picker
            v-model="createForm.run_at"
            type="datetime"
            placeholder="选择运行时间"
            value-format="YYYY-MM-DDTHH:mm:ss"
            style="width: 100%"
          />
        </el-form-item>

        <el-form-item label="时区">
          <el-select
            v-model="createForm.timezone"
            filterable
            allow-create
            default-first-option
            placeholder="Asia/Shanghai"
            style="width: 100%"
          >
            <el-option v-for="tz in timezoneOptions" :key="tz" :label="tz" :value="tz" />
          </el-select>
        </el-form-item>

        <el-form-item label="重叠策略">
          <el-select v-model="createForm.overlap_policy" style="width: 100%">
            <el-option label="跳过（默认，同调度 / 同爬虫有活跃运行则不触发）" value="skip" />
            <el-option label="排队一个（最多再排 1 个等待运行）" value="queue" />
            <el-option label="允许并行" value="allow" />
          </el-select>
        </el-form-item>

        <el-form-item label="错过策略">
          <el-select v-model="createForm.misfire_policy" style="width: 100%">
            <el-option label="跳过（默认，只推进到下一次）" value="skip" />
            <el-option label="补跑一次（用原定时刻触发一次）" value="run_once" />
          </el-select>
        </el-form-item>

        <el-form-item label="错过宽限(秒)">
          <el-input-number v-model="createForm.misfire_grace_seconds" :min="0" :max="2592000" :step="60" controls-position="right" />
          <span class="hint inline">超时或错过一个周期即视为错过</span>
        </el-form-item>

        <el-form-item label="超时(秒)">
          <el-input-number v-model="createForm.timeout_seconds" :min="0" :step="60" controls-position="right" />
          <span class="hint inline">0 = 不限</span>
        </el-form-item>

        <el-form-item label="版本策略">
          <el-select v-model="createForm.revision_policy" style="width: 100%">
            <el-option label="跟随项目当前版本（默认）" value="follow_current" />
            <el-option label="固定到指定版本（P4 仅保存校验，运行仍用当前版本）" value="pinned" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="createForm.revision_policy === 'pinned'" label="固定版本" required>
          <el-select v-model="createForm.pinned_revision_id" filterable placeholder="选择代码版本" style="width: 100%">
            <el-option
              v-for="r in revisionOptions"
              :key="r.id"
              :label="`#${r.seq} ${r.message || r.digest?.slice(0, 8) || ''}`"
              :value="r.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="运行目标">
          <el-radio-group v-model="createForm.target_kind">
            <el-radio-button value="server">指定服务器</el-radio-button>
            <el-radio-button value="labels">按标签</el-radio-button>
            <el-radio-button value="any">任意服务器</el-radio-button>
            <el-radio-button value="legacy">旧节点（弃用）</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="createForm.target_kind === 'server'" label="服务器" required>
          <el-select v-model="createForm.server_id" filterable placeholder="选择服务器" style="width: 100%">
            <el-option
              v-for="s in serverOptions"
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

        <el-form-item v-if="createForm.target_kind === 'labels'" label="服务器标签" required>
          <KeyValueTable v-model="createForm.labels" key-placeholder="标签名，如 region" value-placeholder="值，如 sh" add-label="标签" />
        </el-form-item>

        <el-form-item v-if="createForm.target_kind === 'any'" label="说明">
          <span class="hint">由任意团队可见、在线、有空槽的服务器领取。</span>
        </el-form-item>

        <el-form-item v-if="createForm.target_kind === 'legacy'" label="旧节点">
          <el-select v-model="createForm.node_id" placeholder="默认(本地)" clearable style="width: 100%">
            <el-option v-for="n in nodeOptions" :key="n.id" :label="n.name" :value="n.id" />
          </el-select>
        </el-form-item>

        <el-form-item label="运行模式">
          <el-radio-group v-model="createForm.mode">
            <el-radio-button value="standalone">单机</el-radio-button>
            <el-radio-button value="distributed">分布式</el-radio-button>
          </el-radio-group>
          <div class="hint">分布式按调度创建 N 个 worker 的运行（团队级默认集群连接）；单机 = 1 个 worker。</div>
        </el-form-item>

        <el-form-item v-if="createForm.mode === 'distributed'" label="Worker 数" required>
          <el-input-number v-model="createForm.worker_count" :min="1" :max="64" controls-position="right" />
        </el-form-item>

        <el-form-item label="Crawlo 设置">
          <KeyValueTable v-model="createForm.settings" key-placeholder="如 LOG_LEVEL" value-placeholder="如 DEBUG（留空用默认）" add-label="设置（-s）" />
        </el-form-item>
        <el-form-item label="爬虫参数">
          <KeyValueTable v-model="createForm.spider_args" key-placeholder="如 start_date" value-placeholder="如 2026-12-01（留空用默认）" add-label="参数（-a）" />
        </el-form-item>
        <el-form-item label="环境变量">
          <KeyValueTable v-model="createForm.env" key-placeholder="如 API_REGION" value-placeholder="值，或 secret:<名称>" add-label="环境变量" />
          <div class="hint">留空则用项目 / 爬虫默认值；env 值可写 <code>secret:&lt;名称&gt;</code> 引用密钥。</div>
        </el-form-item>

        <el-form-item label="命令行参数">
          <el-input v-model="createForm.args" placeholder='兼容旧用法：如 -a start_date=2026-08-01（追加到启动命令末尾）' />
        </el-form-item>

        <el-form-item label="立即启用">
          <el-switch v-model="createForm.enabled" />
        </el-form-item>

        <el-form-item label="运行预览">
          <el-button :loading="previewLoading" @click="loadPreview">预览下次触发</el-button>
          <div v-if="previewRuns.length" class="preview-list">
            <div v-for="(t, i) in previewRuns" :key="i" class="preview-item">
              {{ i + 1 }}. {{ formatDateTime(t) }}
            </div>
            <div class="hint">按当前表单的触发器与时区计算（{{ createForm.timezone }}）</div>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="submitCreate">
          {{ editingId ? '保存' : '创建' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 触发记录抽屉（运行 / 跳过 / 失败及原因，分页） -->
    <el-drawer
      v-model="firesVisible"
      :title="`触发记录 - ${firesSchedule?.spider_name || ''}`"
      size="680px"
    >
      <div class="fires-toolbar">
        <el-select v-model="firesOutcome" clearable placeholder="全部结果" style="width: 160px" @change="onFiresFilterChange">
          <el-option v-for="(meta, key) in outcomeMeta" :key="key" :label="meta.label" :value="key" />
        </el-select>
        <el-button @click="loadFires">刷新</el-button>
      </div>
      <el-table v-loading="firesLoading" :data="fires" empty-text="暂无触发记录">
        <el-table-column label="记录时间" width="165">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="计划时刻" width="165">
          <template #default="{ row }">{{ formatDateTime(row.scheduled_for) }}</template>
        </el-table-column>
        <el-table-column label="结果" width="110">
          <template #default="{ row }">
            <el-tag :type="outcomeMeta[row.outcome]?.type || 'info'" size="small">
              {{ outcomeMeta[row.outcome]?.label || row.outcome }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="尝试" width="70">
          <template #default="{ row }">{{ row.attempt ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="运行ID" width="80">
          <template #default="{ row }">{{ row.run_id ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="说明 / 原因" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">{{ row.message || '-' }}</template>
        </el-table-column>
      </el-table>
      <Pagination
        v-model:current-page="firesPage"
        v-model:page-size="firesPageSize"
        :total="firesTotal"
        :page-sizes="[10, 20, 50]"
        @change="loadFires"
      />
    </el-drawer>

    <!-- 运行历史抽屉 -->
    <el-drawer
      v-model="historyVisible"
      :title="`运行历史 - ${historySchedule?.spider_name || ''}`"
      size="560px"
    >
      <el-table v-loading="historyLoading" :data="history" empty-text="暂无运行记录">
        <el-table-column prop="id" label="任务ID" width="80" />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)" size="small">
              {{ statusText(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="开始时间" width="170">
          <template #default="{ row }">{{ formatDateTime(row.started_at) }}</template>
        </el-table-column>
        <el-table-column label="时长" width="90">
          <template #default="{ row }">
            {{ row.duration != null ? `${Number(row.duration).toFixed(1)}s` : '-' }}
          </template>
        </el-table-column>
      </el-table>
    </el-drawer>
  </div>
</template>

<script setup>
import { fetchAllPages } from '@/utils/pagination'
import { ref, reactive, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { errorDetail, notifyError } from '@/api/request'
import { useUserStore } from '@/stores/user'
import { Refresh, Plus } from '@element-plus/icons-vue'
import {
  getSchedules, createSchedule, updateSchedule, enableSchedule, disableSchedule,
  runScheduleNow, deleteSchedule, getScheduleHistory, getScheduleFires, previewSchedule
} from '@/api/schedule'
import { formatDateTime } from '@/utils/common'

// 按权限隐藏写操作（界面提示；真正的鉴权在后端）。调度没有返回 team_id 时按当前团队判断
const userStore = useUserStore()
const canWrite = (row) => userStore.can('schedule:write', row?.team_id ?? undefined)
const canWriteAny = computed(() => userStore.can('schedule:write'))
import { getSpiders } from '@/api/spider'
import { getNodes } from '@/api/node'
import { getServers } from '@/api/server'
import { getProjects } from '@/api/project'
import { listRevisions } from '@/api/revision'
import KeyValueTable from '@/components/KeyValueTable.vue'
import Pagination from '@/components/Pagination.vue'
import { agentStateMeta, toRows, toObject } from '@/utils/serverState'

const router = useRouter()
const loading = ref(false)
const schedules = ref([])
const filters = reactive({ enabled: undefined })
const currentPage = ref(1)
const pageSize = ref(20)

const timeoutOptions = [
  'Asia/Shanghai', 'UTC', 'Asia/Tokyo', 'Asia/Singapore',
  'Europe/London', 'Europe/Berlin', 'America/New_York', 'America/Los_Angeles'
]

const togglingId = ref(null)
const historyVisible = ref(false)
const historyLoading = ref(false)
const history = ref([])
const historySchedule = ref(null)

const firesVisible = ref(false)
const firesLoading = ref(false)
const fires = ref([])
const firesTotal = ref(0)
const firesPage = ref(1)
const firesPageSize = ref(20)
const firesOutcome = ref('')
const firesSchedule = ref(null)

const previewLoading = ref(false)
const previewRuns = ref([])

const spiderOptions = ref([])
const projectOptions = ref([])
const nodeOptions = ref([])
const serverOptions = ref([])
const revisionOptions = ref([])
const createVisible = ref(false)
const creating = ref(false)
const editingId = ref(null)
const createForm = reactive({
  project_id: null,
  spider_id: null,
  schedule_type: 'cron',
  cron_expr: '',
  interval_minutes: 60,
  run_at: null,
  timezone: 'Asia/Shanghai',
  overlap_policy: 'skip',
  misfire_policy: 'skip',
  misfire_grace_seconds: 3600,
  timeout_seconds: 3600,
  revision_policy: 'follow_current',
  pinned_revision_id: null,
  mode: 'standalone',
  worker_count: 1,
  target_kind: 'any',
  server_id: null,
  labels: [{ key: '', value: '' }],
  node_id: null,
  enabled: true,
  args: '',
  spider_args: [],
  settings: [],
  env: []
})

const timezoneOptions = timeoutOptions

const filteredSpiderOptions = computed(() => {
  if (!createForm.project_id) return spiderOptions.value
  return spiderOptions.value.filter(s => s.project_id === createForm.project_id)
})

const pagedSchedules = computed(() => {
  const start = (currentPage.value - 1) * pageSize.value
  return schedules.value.slice(start, start + pageSize.value)
})

const outcomeMeta = {
  pending: { label: '触发中', type: 'info' },
  created: { label: '已触发', type: 'success' },
  retry: { label: '自动重试', type: 'warning' },
  skipped_overlap: { label: '重叠跳过', type: 'info' },
  skipped_misfire: { label: '错过跳过', type: 'info' },
  skipped_retry: { label: '放弃重试', type: 'warning' },
  failed: { label: '失败', type: 'danger' }
}

const loadOptions = async () => {
  try {
    const [spiders, nodes, projects, servers] = await Promise.all([
      fetchAllPages(getSpiders),
      getNodes(),
      fetchAllPages(getProjects),
      getServers({ limit: 200 })
    ])
    const items = spiders?.items ?? spiders ?? []
    spiderOptions.value = Array.isArray(items) ? items : []
    nodeOptions.value = Array.isArray(nodes) ? nodes.filter(n => n.status === 'online') : []
    const projItems = projects?.items ?? projects ?? []
    projectOptions.value = Array.isArray(projItems) ? projItems : []
    serverOptions.value = Array.isArray(servers?.items) ? servers.items : []
  } catch (error) {
    ElMessage.warning('加载爬虫/节点/服务器列表失败：' + (error.response?.data?.detail || error.message))
  }
}

const loadRevisions = async (projectId) => {
  revisionOptions.value = []
  if (!projectId) return
  try {
    const resp = await listRevisions(projectId, { limit: 100 })
    revisionOptions.value = Array.isArray(resp?.items) ? resp.items : (Array.isArray(resp) ? resp : [])
  } catch {
    revisionOptions.value = []
  }
}

const resetRows = (obj) => {
  const rows = toRows(obj)
  return rows.length ? rows : [{ key: '', value: '' }]
}

const resetFormExtras = () => {
  createForm.timezone = 'Asia/Shanghai'
  createForm.overlap_policy = 'skip'
  createForm.misfire_policy = 'skip'
  createForm.misfire_grace_seconds = 3600
  createForm.timeout_seconds = 3600
  createForm.revision_policy = 'follow_current'
  createForm.pinned_revision_id = null
  createForm.mode = 'standalone'
  createForm.worker_count = 1
  previewRuns.value = []
}

const openCreate = () => {
  editingId.value = null
  createForm.project_id = null
  createForm.spider_id = null
  createForm.schedule_type = 'cron'
  createForm.cron_expr = ''
  createForm.interval_minutes = 60
  createForm.run_at = null
  createForm.target_kind = 'any'
  createForm.server_id = null
  createForm.labels = [{ key: '', value: '' }]
  createForm.node_id = null
  createForm.enabled = true
  createForm.args = ''
  createForm.spider_args = [{ key: '', value: '' }]
  createForm.settings = [{ key: '', value: '' }]
  createForm.env = [{ key: '', value: '' }]
  resetFormExtras()
  revisionOptions.value = []
  createVisible.value = true
}

const openEdit = (row) => {
  editingId.value = row.id
  createForm.project_id = row.project_id ?? null
  createForm.spider_id = row.spider_id ?? null
  createForm.schedule_type = row.schedule_type || 'cron'
  createForm.cron_expr = row.cron_expr || ''
  createForm.interval_minutes = row.interval_seconds
    ? Math.max(1, Math.round(row.interval_seconds / 60))
    : 60
  createForm.run_at = row.run_at ? row.run_at.slice(0, 19) : null
  createForm.timezone = row.timezone || 'Asia/Shanghai'
  createForm.overlap_policy = row.overlap_policy || 'skip'
  createForm.misfire_policy = row.misfire_policy || 'skip'
  createForm.misfire_grace_seconds = row.misfire_grace_seconds ?? 3600
  createForm.timeout_seconds = row.timeout_seconds ?? 3600
  createForm.revision_policy = row.revision_policy || 'follow_current'
  createForm.pinned_revision_id = row.pinned_revision_id ?? null
  createForm.mode = row.mode || 'standalone'
  createForm.worker_count = row.worker_count ?? (createForm.mode === 'distributed' ? 2 : 1)
  previewRuns.value = []
  const target = row.target || null
  if (target?.server_id != null) {
    createForm.target_kind = 'server'
    createForm.server_id = target.server_id
  } else if (target?.labels && Object.keys(target.labels).length) {
    createForm.target_kind = 'labels'
    createForm.server_id = null
  } else if (target?.any) {
    createForm.target_kind = 'any'
    createForm.server_id = null
  } else if (row.node_id != null) {
    createForm.target_kind = 'legacy'
    createForm.server_id = null
  } else {
    // 旧本地调度（target 与 node_id 均为空）保持本地执行语义
    createForm.target_kind = 'legacy'
    createForm.server_id = null
  }
  createForm.labels = resetRows(target?.labels || {})
  createForm.node_id = row.node_id ?? null
  createForm.enabled = !!row.enabled
  createForm.args = row.args || ''
  createForm.spider_args = resetRows(row.spider_args)
  createForm.settings = resetRows(row.settings)
  createForm.env = resetRows(row.env)
  loadRevisions(row.project_id)
  createVisible.value = true
}

const onProjectChange = () => {
  createForm.spider_id = null
  createForm.pinned_revision_id = null
  loadRevisions(createForm.project_id)
}

const loadPreview = async () => {
  const params = {
    schedule_type: createForm.schedule_type,
    timezone: createForm.timezone || 'Asia/Shanghai',
    count: 5
  }
  if (createForm.schedule_type === 'cron') {
    if (!createForm.cron_expr?.trim()) {
      ElMessage.warning('请先填写 Cron 表达式')
      return
    }
    params.cron_expr = createForm.cron_expr.trim()
  } else if (createForm.schedule_type === 'interval') {
    params.interval_seconds = Math.round(createForm.interval_minutes * 60)
  } else {
    if (!createForm.run_at) {
      ElMessage.warning('请先选择运行时间')
      return
    }
    params.run_at = createForm.run_at
  }
  previewLoading.value = true
  try {
    const resp = await previewSchedule(params)
    previewRuns.value = Array.isArray(resp?.runs) ? resp.runs : []
    if (!previewRuns.value.length) ElMessage.info('没有未来的触发时间')
  } catch (error) {
    notifyError(error, '预览失败')
  } finally {
    previewLoading.value = false
  }
}

const submitCreate = async () => {
  if (!createForm.spider_id) {
    ElMessage.warning('请选择爬虫')
    return
  }
  if (createForm.revision_policy === 'pinned' && !createForm.pinned_revision_id) {
    ElMessage.warning('请选择固定版本')
    return
  }
  if (createForm.mode === 'distributed' && (!createForm.worker_count || createForm.worker_count < 1)) {
    ElMessage.warning('Worker 数至少为 1')
    return
  }
  const payload = {
    mode: createForm.mode || 'standalone',
    worker_count: createForm.mode === 'distributed' ? createForm.worker_count : 1,
    schedule_type: createForm.schedule_type,
    timezone: createForm.timezone || 'Asia/Shanghai',
    overlap_policy: createForm.overlap_policy,
    misfire_policy: createForm.misfire_policy,
    misfire_grace_seconds: createForm.misfire_grace_seconds ?? 3600,
    timeout_seconds: createForm.timeout_seconds ?? 3600,
    revision_policy: createForm.revision_policy,
    pinned_revision_id: createForm.revision_policy === 'pinned' ? createForm.pinned_revision_id : null,
    enabled: createForm.enabled
  }
  if (!editingId.value) {
    payload.spider_id = createForm.spider_id
  }
  // 运行目标：target 优先（服务器 / 标签 / 任意），旧节点走 node_id
  if (createForm.target_kind === 'server') {
    if (!createForm.server_id) {
      ElMessage.warning('请选择服务器')
      return
    }
    payload.target = { server_id: createForm.server_id }
  } else if (createForm.target_kind === 'labels') {
    const labels = toObject(createForm.labels)
    if (!Object.keys(labels).length) {
      ElMessage.warning('请至少填写一个标签')
      return
    }
    payload.target = { labels }
  } else if (createForm.target_kind === 'any') {
    payload.target = { any: true }
  } else {
    payload.target = null
    payload.node_id = createForm.node_id || null
  }
  if (createForm.args.trim()) payload.args = createForm.args.trim()
  const spiderArgs = toObject(createForm.spider_args)
  const settings = toObject(createForm.settings)
  const env = toObject(createForm.env)
  if (Object.keys(spiderArgs).length) payload.spider_args = spiderArgs
  else if (editingId.value) payload.spider_args = null
  if (Object.keys(settings).length) payload.settings = settings
  else if (editingId.value) payload.settings = null
  if (Object.keys(env).length) payload.env = env
  else if (editingId.value) payload.env = null
  if (createForm.schedule_type === 'cron') {
    if (!createForm.cron_expr?.trim()) {
      ElMessage.warning('请填写 Cron 表达式')
      return
    }
    payload.cron_expr = createForm.cron_expr.trim()
  } else if (createForm.schedule_type === 'interval') {
    payload.interval_seconds = Math.round(createForm.interval_minutes * 60)
  } else {
    if (!createForm.run_at) {
      ElMessage.warning('请选择运行时间')
      return
    }
    payload.run_at = new Date(createForm.run_at).toISOString()
  }

  creating.value = true
  try {
    if (editingId.value) {
      await updateSchedule(editingId.value, payload)
      ElMessage.success('定时任务已更新')
    } else {
      await createSchedule(payload)
      ElMessage.success('定时任务已创建')
    }
    createVisible.value = false
    await loadSchedules()
  } catch (error) {
    notifyError(error, '创建失败')
  } finally {
    creating.value = false
  }
}

const loadSchedules = async () => {
  loading.value = true
  try {
    const params = { limit: 200 }
    if (filters.enabled !== undefined && filters.enabled !== null) {
      params.enabled = filters.enabled
    }
    const teamId = useUserStore().currentTeamId
    if (teamId) params.team_id = teamId   // 按当前团队过滤
    schedules.value = await getSchedules(params)
    if (currentPage.value > 1 && (currentPage.value - 1) * pageSize.value >= schedules.value.length) {
      currentPage.value = 1
    }
  } catch (error) {
    notifyError(error, '加载定时任务失败')
  } finally {
    loading.value = false
  }
}

const onPageChange = () => {
  // 分页由 pagedSchedules 计算，无需重新请求
}

const toggle = async (row) => {
  togglingId.value = row.id
  try {
    if (row.enabled) {
      await disableSchedule(row.id)
      ElMessage.success('已停用')
    } else {
      await enableSchedule(row.id)
      ElMessage.success('已启用')
    }
    await loadSchedules()
  } catch (error) {
    notifyError(error, '操作失败')
  } finally {
    togglingId.value = null
  }
}

const runNow = async (row) => {
  try {
    const resp = await runScheduleNow(row.id, { silent: true })
    const runId = resp?.run_id || resp?.task_id
    ElMessage.success(runId ? `已触发立即执行（运行 #${runId}）` : '已触发立即执行')
  } catch (error) {
    // 明确展示后端拒绝原因（如重叠策略 / 并发守卫 409、目标不可用 400）
    ElMessage.error(errorDetail(error, '立即执行失败'))
  }
}

const loadFires = async () => {
  if (!firesSchedule.value) return
  firesLoading.value = true
  try {
    const params = {
      skip: (firesPage.value - 1) * firesPageSize.value,
      limit: firesPageSize.value
    }
    if (firesOutcome.value) params.outcome = firesOutcome.value
    const resp = await getScheduleFires(firesSchedule.value.id, params)
    fires.value = Array.isArray(resp?.items) ? resp.items : []
    firesTotal.value = resp?.total || 0
  } catch (error) {
    notifyError(error, '加载触发记录失败')
    fires.value = []
    firesTotal.value = 0
  } finally {
    firesLoading.value = false
  }
}

const onFiresFilterChange = () => {
  firesPage.value = 1
  loadFires()
}

const showFires = (row) => {
  firesSchedule.value = row
  firesOutcome.value = ''
  firesPage.value = 1
  fires.value = []
  firesTotal.value = 0
  firesVisible.value = true
  loadFires()
}

const remove = async (row) => {
  try {
    await ElMessageBox.confirm(`确定删除 ${row.spider_name} 的定时任务吗？`, '删除确认', {
      type: 'warning'
    })
  } catch {
    return
  }
  try {
    await deleteSchedule(row.id)
    ElMessage.success('已删除')
    await loadSchedules()
  } catch (error) {
    notifyError(error, '删除失败')
  }
}

const showHistory = async (row) => {
  historySchedule.value = row
  historyVisible.value = true
  historyLoading.value = true
  try {
    history.value = await getScheduleHistory(row.id)
  } catch (error) {
    notifyError(error, '加载历史失败')
    history.value = []
  } finally {
    historyLoading.value = false
  }
}

const goSpider = (row) => {
  if (row.spider_id) router.push(`/spiders/${row.spider_id}`)
}

const typeText = (t) => ({ cron: 'Cron', interval: '间隔', once: '一次' }[t] || t)
const typeTagType = (t) => ({ cron: 'primary', interval: 'success', once: 'warning' }[t] || 'info')
const overlapText = (p) => ({ skip: '重叠跳过', queue: '排队一个', allow: '允许并行' }[p] || p || '重叠跳过')
const misfireText = (p) => ({ skip: '错过跳过', run_once: '补跑一次' }[p] || p || '错过跳过')
const statusText = (s) => ({
  success: '成功', failed: '失败', cancelled: '已取消', timeout: '超时', stopping: '停止中', lost: '失联',
  running: '运行中', pending: '待执行', skipped: '跳过'
}[s] || s || '-')
const statusTagType = (s) => ({
  success: 'success', failed: 'danger', cancelled: 'info', timeout: 'warning', stopping: 'warning', lost: 'danger',
  running: 'warning', pending: 'info', skipped: 'info'
}[s] || 'info')

const formatInterval = (seconds) => {
  if (!seconds) return '-'
  if (seconds % 3600 === 0) return `${seconds / 3600} 小时`
  if (seconds % 60 === 0) return `${seconds / 60} 分钟`
  return `${seconds} 秒`
}

const formatTarget = (row) => {
  const target = row.target
  if (target?.server_id != null) {
    const s = serverOptions.value.find((x) => x.id === target.server_id)
    return s ? `服务器：${s.name}` : `服务器 #${target.server_id}`
  }
  if (target?.labels && Object.keys(target.labels).length) {
    return '标签：' + Object.entries(target.labels).map(([k, v]) => `${k}=${v}`).join(', ')
  }
  if (target?.any) return '任意服务器'
  if (row.node_id != null) {
    const n = nodeOptions.value.find((x) => x.id === row.node_id)
    return n ? `旧节点：${n.name}` : `旧节点 #${row.node_id}`
  }
  return '本地'
}

onMounted(() => {
  loadSchedules()
  loadOptions()
})
</script>

<style scoped>
.schedules-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.page-toolbar {
  display: flex;
  align-items: center;
}
.filters {
  display: flex;
  gap: 8px;
}
.table-card :deep(.el-table) {
  width: 100%;
}
.row-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}
.row-actions .el-button {
  margin-left: 0;
  padding: 4px 8px;
}
.nowrap {
  white-space: nowrap;
}
.mono {
  font-family: var(--cp-mono-font, 'SF Mono', Menlo, Consolas, monospace);
  font-size: 12px;
}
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
  margin-top: 4px;
}
.hint.inline {
  margin: 0 0 0 8px;
}
.preview-list {
  margin-top: 8px;
  width: 100%;
  font-size: 12px;
  color: var(--el-text-color-regular);
}
.preview-item {
  line-height: 1.8;
  font-family: var(--cp-mono-font, 'SF Mono', Menlo, Consolas, monospace);
}
.fires-toolbar {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
}
.hint code {
  background: var(--cp-page-bg, #f5f7fa);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}
</style>
