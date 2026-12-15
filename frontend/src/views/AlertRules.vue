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
    <el-dialog v-model="dialogVisible" :title="editingId ? '编辑规则' : '新建规则'" width="620px">
      <el-form :model="form" label-width="120px">
        <el-form-item label="规则名称" required>
          <el-input v-model="form.name" />
        </el-form-item>
        <el-form-item label="规则类型" required>
          <el-select v-model="form.rule_type" :disabled="!!editingId" style="width: 100%" @change="onRuleTypeChange">
            <el-option v-for="t in formRuleTypes" :key="t.value" :label="t.label" :value="t.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="所属团队" required>
          <el-select v-model="form.team_id" style="width: 100%" @change="onTeamChange">
            <el-option v-for="t in formTeamOptions" :key="t.id" :label="t.name" :value="t.id" />
          </el-select>
          <div class="form-hint">平台级规则仅管理员可选（作用域为服务器标签时）</div>
        </el-form-item>
        <el-form-item label="作用域" required>
          <el-radio-group v-model="form.scope_type">
            <el-radio-button v-for="s in scopeTypes" :key="s.value" :label="s.value">{{ s.label }}</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="form.scope_type === 'project'" label="项目" required>
          <el-select v-model="form.project_id" filterable style="width: 100%" placeholder="选择项目">
            <el-option v-for="p in filteredProjects" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.scope_type === 'spider'" label="爬虫" required>
          <el-select v-model="form.spider_id" filterable style="width: 100%" placeholder="选择爬虫">
            <el-option v-for="s in filteredSpiders" :key="s.id" :label="s.name" :value="s.id" />
          </el-select>
        </el-form-item>
        <template v-if="form.scope_type === 'server_label'">
          <el-form-item label="服务器标签" required>
            <div class="label-rows">
              <div v-for="(row, idx) in form.label_rows" :key="idx" class="label-row">
                <el-input v-model="row.key" placeholder="标签键，如 env" style="width: 45%" />
                <el-input v-model="row.value" placeholder="标签值，如 prod" style="width: 45%" />
                <el-button link type="danger" @click="form.label_rows.splice(idx, 1)">删除</el-button>
              </div>
              <el-button size="small" @click="form.label_rows.push({ key: '', value: '' })">添加标签</el-button>
            </div>
          </el-form-item>
        </template>

        <!-- 按类型的参数 -->
        <el-form-item v-if="form.rule_type === 'consecutive_failures'" label="连续失败次数">
          <el-input-number v-model="form.config.count" :min="1" />
          <span class="form-hint">同爬虫连续失败 N 次后触发</span>
        </el-form-item>
        <el-form-item v-if="form.rule_type === 'zero_items'" label="条目数阈值">
          <el-input-number v-model="form.config.threshold" :min="0" />
          <span class="form-hint">运行成功但条目数 ≤ 阈值（默认 0）</span>
        </el-form-item>
        <template v-if="form.rule_type === 'items_drop'">
          <el-form-item label="对比窗口">
            <el-input-number v-model="form.config.window" :min="1" />
            <span class="form-hint">近 N 次成功运行</span>
          </el-form-item>
          <el-form-item label="低于中位数">
            <el-input-number v-model="form.config.percent" :min="1" :max="200" />
            <span class="form-hint">% （本次条目数 < 中位数 × 百分比）</span>
          </el-form-item>
          <el-form-item label="最少样本">
            <el-input-number v-model="form.config.min_samples" :min="1" />
          </el-form-item>
        </template>
        <el-form-item v-if="form.rule_type === 'error_rate'" label="错误率阈值">
          <el-input-number v-model="form.config.threshold_percent" :min="0" :max="100" :precision="1" />
          <span class="form-hint">% （非 2xx 或异常占比超过阈值）</span>
        </el-form-item>
        <template v-if="form.rule_type === 'duration_anomaly'">
          <el-form-item label="固定秒数">
            <el-input-number v-model="form.config.max_seconds" :min="0" :value-on-clear="null" />
            <span class="form-hint">超过固定秒数触发（留空则不启用）</span>
          </el-form-item>
          <el-form-item label="中位数倍数">
            <el-input-number v-model="form.config.multiplier" :min="1" :step="0.5" :precision="1" />
            <span class="form-hint">超过近 N 次中位数的倍数</span>
          </el-form-item>
          <el-form-item label="对比窗口">
            <el-input-number v-model="form.config.window" :min="1" />
            <span class="form-hint">最近运行次数</span>
          </el-form-item>
          <el-form-item label="最少样本">
            <el-input-number v-model="form.config.min_samples" :min="1" />
          </el-form-item>
        </template>
        <el-form-item v-if="form.rule_type === 'stale_spider'" label="未成功小时数">
          <el-input-number v-model="form.config.hours" :min="1" />
          <span class="form-hint">小时（周期扫描，非事件驱动）</span>
        </el-form-item>
        <el-form-item v-if="form.rule_type === 'node_offline'" label="离线持续分钟">
          <el-input-number v-model="form.config.minutes" :min="0" />
          <span class="form-hint">持续 N 分钟后触发（0=立即）；服务器维护中自动静默</span>
        </el-form-item>
        <el-form-item v-if="form.rule_type === 'schedule_missed'" label="关注结果">
          <el-input v-model="form.outcomesText" placeholder="留空=skipped_* / failed；可填逗号分隔" />
          <div class="form-hint">调度被跳过或触发失败时告警，正常触发后自动恢复</div>
        </el-form-item>
        <el-form-item v-if="['queue_backlog', 'dead_letter'].includes(form.rule_type)" label="阈值">
          <el-input-number v-model="form.config.threshold" :min="0" />
          <span class="form-hint">来自运行 stats 的分布式队列 / 死信数据</span>
        </el-form-item>
        <el-form-item v-if="form.rule_type === 'runtime_alert'" label="说明">
          <span class="form-hint">接收 Crawlo 运行时告警事件（P4 预留）</span>
        </el-form-item>

        <el-form-item label="严重级别">
          <el-select v-model="form.severity">
            <el-option label="info" value="info" />
            <el-option label="warning" value="warning" />
            <el-option label="critical" value="critical" />
          </el-select>
        </el-form-item>
        <el-form-item label="冷却期(分)">
          <el-input-number v-model="form.cooldown_minutes" :min="0" />
          <span class="form-hint">同规则同对象冷却期内只累加命中次数</span>
        </el-form-item>
        <el-form-item label="统计窗口(分)">
          <el-input-number v-model="form.window_minutes" :min="0" />
        </el-form-item>
        <el-form-item label="绑定渠道">
          <el-select v-model="form.channel_ids" multiple filterable style="width: 100%" placeholder="选择通知渠道">
            <el-option v-for="c in channelOptions" :key="c.id" :label="`${c.name}（${channelTypeLabel(c.channel_type)}）`" :value="c.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="恢复时通知">
          <el-switch v-model="form.notify_on_resolve" />
          <span class="form-hint">告警恢复时也发送通知</span>
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="handleSubmit">{{ editingId ? '保存' : '创建' }}</el-button>
      </template>
    </el-dialog>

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
import { notifyError } from '@/api/request'
import { getProjects } from '@/api/project'
import { getSpiders } from '@/api/spider'
import { fetchAllPages } from '@/utils/pagination'
import { useUserStore } from '@/stores/user'
import {
  getAlertRules, createAlertRule, updateAlertRule, deleteAlertRule,
  silenceAlertRule, unsilenceAlertRule, getAlertChannels,
} from '@/api/alert'

const userStore = useUserStore()
const canWrite = computed(() => userStore.canAny('alert:write'))
// 行级：团队规则看所属团队的 alert:write；平台级规则（team_id 为空）需要 platform:alerts
const canEditRule = (row) => (row?.team_id ? userStore.can('alert:write', row.team_id) : userStore.can('platform:alerts'))

const ruleTypes = [
  { value: 'run_failed', label: '运行失败' },
  { value: 'run_timeout', label: '运行超时' },
  { value: 'run_lost', label: '运行丢失' },
  { value: 'consecutive_failures', label: '连续失败' },
  { value: 'zero_items', label: '0 条数据' },
  { value: 'items_drop', label: '数据量下降' },
  { value: 'error_rate', label: '错误率过高' },
  { value: 'duration_anomaly', label: '时长异常' },
  { value: 'stale_spider', label: '长时间未成功' },
  { value: 'schedule_missed', label: '调度未触发' },
  { value: 'node_offline', label: '服务器离线' },
  { value: 'queue_backlog', label: '队列积压' },
  // 暂不可用（后端拒绝新建）：Crawlo 1.8 统计里没有死信计数、平台没有运行时告警事件来源；
  // 已存在的此类规则仍在列表中显示并标注"暂不可用"
  { value: 'dead_letter', label: '死信（分布式）', unavailable: true },
  { value: 'runtime_alert', label: '运行时告警', unavailable: true },
]
// 新建时隐藏暂不可用的类型；编辑已存在的规则（类型不可改）时保留完整列表以正确显示名称
const formRuleTypes = computed(() => (editingId.value ? ruleTypes : ruleTypes.filter(t => !t.unavailable)))
const scopeTypes = [
  { value: 'team', label: '团队' },
  { value: 'project', label: '项目' },
  { value: 'spider', label: '爬虫' },
  { value: 'server_label', label: '服务器标签' },
]
const channelTypeLabels = { dingtalk: '钉钉', feishu: '飞书', wecom: '企业微信', email: '邮件', webhook: 'Webhook' }

const rules = ref([])
const loading = ref(false)
const saving = ref(false)
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const filters = reactive({ team_id: null, scope_type: null, rule_type: null, enabled: null })

const projects = ref([])
const spiders = ref([])
const channels = ref([])

const teamOptions = computed(() => userStore.teams || [])
const formTeamOptions = computed(() => {
  const opts = [...teamOptions.value]
  if (userStore.isAdmin && form.scope_type === 'server_label') {
    opts.push({ id: 0, name: '平台级（仅管理员）' })
  }
  return opts
})
const channelOptions = computed(() => channels.value)
const filteredProjects = computed(() => {
  if (!form.team_id || form.team_id === 0) return projects.value
  return projects.value.filter(p => Number(p.team_id) === Number(form.team_id))
})
const filteredSpiders = computed(() => {
  if (!form.team_id || form.team_id === 0) return spiders.value
  const pids = new Set(filteredProjects.value.map(p => p.id))
  return spiders.value.filter(s => pids.has(s.project_id) || Number(s.team_id) === Number(form.team_id))
})

const ruleTypeLabel = (v) => ruleTypes.find(t => t.value === v)?.label || v
const channelTypeLabel = (v) => channelTypeLabels[v] || v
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

const configSummary = (row) => {
  const c = row.config || {}
  switch (row.rule_type) {
    case 'consecutive_failures': return `连续 ${c.count ?? row.threshold ?? 3} 次`
    case 'zero_items': return `条目 ≤ ${c.threshold ?? 0}`
    case 'items_drop': return `近 ${c.window ?? 5} 次成功 < 中位数 ${c.percent ?? 50}%`
    case 'error_rate': return `错误率 > ${c.threshold_percent ?? row.threshold ?? 10}%`
    case 'duration_anomaly': {
      const parts = []
      if (c.max_seconds) parts.push(`> ${c.max_seconds}s`)
      parts.push(`> 中位数 ${c.multiplier ?? 3} 倍（近 ${c.window ?? 10} 次）`)
      return parts.join(' 或 ')
    }
    case 'stale_spider': return `${c.hours ?? 24} 小时未成功`
    case 'node_offline': return `离线 ≥ ${c.minutes ?? 0} 分钟`
    case 'schedule_missed': return c.outcomes?.length ? `关注：${c.outcomes.join(', ')}` : '跳过 / 触发失败'
    case 'queue_backlog': return `> ${c.threshold ?? 100}`
    case 'dead_letter': return `> ${c.threshold ?? 0}`
    default: return `冷却 ${row.cooldown_minutes ?? 0} 分钟`
  }
}

const defaultConfig = (type) => {
  switch (type) {
    case 'consecutive_failures': return { count: 3 }
    case 'zero_items': return { threshold: 0 }
    case 'items_drop': return { window: 5, percent: 50, min_samples: 1 }
    case 'error_rate': return { threshold_percent: 10 }
    case 'duration_anomaly': return { max_seconds: null, multiplier: 3, window: 10, min_samples: 3 }
    case 'stale_spider': return { hours: 24 }
    case 'node_offline': return { minutes: 0 }
    case 'schedule_missed': return {}
    case 'queue_backlog': return { threshold: 100 }
    case 'dead_letter': return { threshold: 0 }
    default: return {}
  }
}

const defaultForm = () => {
  const firstTeam = userStore.currentTeamId || teamOptions.value[0]?.id || null
  return {
    name: '',
    rule_type: 'run_failed',
    team_id: firstTeam,
    scope_type: 'team',
    project_id: null,
    spider_id: null,
    label_rows: [{ key: '', value: '' }],
    config: defaultConfig('run_failed'),
    outcomesText: '',
    severity: 'warning',
    cooldown_minutes: 30,
    window_minutes: 60,
    channel_ids: [],
    notify_on_resolve: false,
    enabled: true,
  }
}
const form = reactive(defaultForm())
const dialogVisible = ref(false)
const editingId = ref(null)

const onRuleTypeChange = (t) => {
  if (!editingId.value) form.config = defaultConfig(t)
}
const onTeamChange = () => {
  form.project_id = null
  form.spider_id = null
}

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
  editingId.value = null
  Object.assign(form, defaultForm())
  dialogVisible.value = true
}

const openEdit = (row) => {
  editingId.value = row.id
  const cfg = { ...defaultConfig(row.rule_type), ...(row.config || {}) }
  const outcomesText = Array.isArray(cfg.outcomes) ? cfg.outcomes.join(',') : ''
  delete cfg.outcomes
  const ref = row.scope_ref || {}
  const labelRows = Object.entries(ref).map(([key, value]) => ({ key, value: String(value) }))
  Object.assign(form, {
    name: row.name,
    rule_type: row.rule_type,
    team_id: row.team_id ?? 0,
    scope_type: row.scope_type || 'team',
    project_id: row.project_id || ref.project_id || null,
    spider_id: row.spider_id || ref.spider_id || null,
    label_rows: labelRows.length ? labelRows : [{ key: '', value: '' }],
    config: cfg,
    outcomesText,
    severity: row.severity || 'warning',
    cooldown_minutes: row.cooldown_minutes ?? 30,
    window_minutes: row.window_minutes ?? 60,
    channel_ids: [...(row.channel_ids || [])],
    notify_on_resolve: !!row.notify_on_resolve,
    enabled: !!row.enabled,
  })
  dialogVisible.value = true
}

const buildPayload = () => {
  const config = {}
  const c = form.config || {}
  switch (form.rule_type) {
    case 'consecutive_failures': config.count = c.count; break
    case 'zero_items': config.threshold = c.threshold; break
    case 'items_drop':
      config.window = c.window; config.percent = c.percent; config.min_samples = c.min_samples; break
    case 'error_rate': config.threshold_percent = c.threshold_percent; break
    case 'duration_anomaly':
      if (c.max_seconds !== null && c.max_seconds !== undefined && c.max_seconds !== '') config.max_seconds = c.max_seconds
      config.multiplier = c.multiplier; config.window = c.window; config.min_samples = c.min_samples; break
    case 'stale_spider': config.hours = c.hours; break
    case 'node_offline': config.minutes = c.minutes; break
    case 'schedule_missed': {
      const outcomes = (form.outcomesText || '').split(',').map(s => s.trim()).filter(Boolean)
      if (outcomes.length) config.outcomes = outcomes
      break
    }
    case 'queue_backlog':
    case 'dead_letter': config.threshold = c.threshold; break
    default: break
  }
  const payload = {
    name: form.name,
    rule_type: form.rule_type,
    team_id: form.team_id === 0 ? null : form.team_id,
    scope_type: form.scope_type,
    severity: form.severity,
    cooldown_minutes: form.cooldown_minutes,
    window_minutes: form.window_minutes,
    config,
    channel_ids: form.channel_ids,
    notify_on_resolve: form.notify_on_resolve,
    enabled: form.enabled,
  }
  if (form.scope_type === 'project') payload.project_id = form.project_id
  if (form.scope_type === 'spider') payload.spider_id = form.spider_id
  if (form.scope_type === 'server_label') {
    const ref = {}
    for (const row of form.label_rows) {
      if (row.key && row.value !== '' && row.value !== null && row.value !== undefined) ref[row.key] = row.value
    }
    payload.scope_ref = ref
  }
  return payload
}

const handleSubmit = async () => {
  if (!form.name) { ElMessage.warning('请填写规则名称'); return }
  if (form.team_id === null || form.team_id === undefined) { ElMessage.warning('请选择所属团队'); return }
  if (form.scope_type === 'project' && !form.project_id) { ElMessage.warning('请选择项目'); return }
  if (form.scope_type === 'spider' && !form.spider_id) { ElMessage.warning('请选择爬虫'); return }
  if (form.scope_type === 'server_label' && !Object.keys(buildPayload().scope_ref || {}).length) {
    ElMessage.warning('请至少填写一个服务器标签'); return
  }
  saving.value = true
  try {
    const payload = buildPayload()
    if (editingId.value) {
      await updateAlertRule(editingId.value, payload)
      ElMessage.success('规则已更新')
    } else {
      await createAlertRule(payload)
      ElMessage.success('规则已创建')
    }
    dialogVisible.value = false
    loadRules()
  } catch (e) {
    notifyError(e, '保存规则失败')
  } finally {
    saving.value = false
  }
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
.label-rows { width: 100%; }
.label-row { display: flex; gap: 8px; margin-bottom: 6px; align-items: center; }
</style>
