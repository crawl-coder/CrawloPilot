<template>
  <el-dialog
    :model-value="modelValue"
    :title="isEdit ? '编辑爬虫' : '登记爬虫'"
    width="760px"
    :close-on-click-modal="false"
    top="6vh"
    @update:model-value="$emit('update:modelValue', $event)"
    @open="handleDialogOpen"
  >
    <el-alert
      v-if="!isEdit"
      type="info"
      :closable="false"
      show-icon
      style="margin-bottom: 16px"
    >
      爬虫由项目版本的静态发现产生；这里手工登记一个爬虫名称（登记后可在项目工作台发现/发布版本时同步模块与类名）。
    </el-alert>

    <el-form :model="spiderForm" :rules="rules" ref="formRef" label-width="120px">
      <div class="form-section">
        <span class="section-bar"></span>
        <span class="section-title">基本信息</span>
      </div>

      <el-form-item label="爬虫名称" prop="name">
        <el-input ref="nameInputRef" v-model="spiderForm.name" placeholder="请输入爬虫名称（与代码中 Spider.name 一致）" maxlength="128" />
      </el-form-item>

      <el-form-item label="所属项目" prop="project_id">
        <el-select v-model="spiderForm.project_id" placeholder="请选择项目" style="width: 100%" :disabled="isEdit" filterable>
          <el-option
            v-for="project in projects"
            :key="project.id"
            :label="project.name"
            :value="project.id"
          />
        </el-select>
        <div class="form-tip">代码源（Git / 上传）在项目上配置；爬虫归属项目。</div>
      </el-form-item>

      <el-form-item label="描述">
        <el-input
          v-model="spiderForm.description"
          type="textarea"
          :rows="2"
          placeholder="请输入爬虫描述"
        />
      </el-form-item>

      <el-form-item label="启用">
        <el-switch v-model="spiderForm.enabled" />
        <span class="form-tip inline">禁用后无法运行（调度仍保留，需手动重新启用）</span>
      </el-form-item>

      <el-form-item label="超时（秒）">
        <el-input-number v-model="spiderForm.timeout_seconds" :min="0" :step="600" controls-position="right"
                         placeholder="留空 = 全局默认；0 = 不限" />
        <span class="form-tip inline">留空 = 全局默认；0 = 不限</span>
      </el-form-item>

      <el-form-item label="并发上限">
        <el-input-number v-model="spiderForm.max_concurrent" :min="0" :max="100" controls-position="right" />
        <span class="form-tip inline">0 = 不限</span>
      </el-form-item>

      <div class="form-section">
        <span class="section-bar"></span>
        <span class="section-title">默认运行参数</span>
        <span class="section-sub">四层合并：项目默认 → 爬虫默认 → 调度 → 单次运行</span>
      </div>

      <el-form-item label="默认参数（-a）">
        <KeyValueTable v-model="spiderForm.default_args" key-placeholder="如 start_date" value-placeholder="如 2026-12-01" add-label="默认参数" />
      </el-form-item>

      <el-form-item label="默认设置（-s）">
        <KeyValueTable v-model="spiderForm.default_settings" key-placeholder="如 LOG_LEVEL" value-placeholder="如 DEBUG" add-label="默认设置" />
      </el-form-item>

      <el-form-item label="默认环境变量">
        <KeyValueTable v-model="spiderForm.default_env" key-placeholder="如 API_REGION" value-placeholder="值，或 secret:<名称>" add-label="环境变量" />
        <div class="form-tip">env 值可写 <code>secret:&lt;名称&gt;</code> 引用项目 / 团队密钥（项目级优先）。</div>
      </el-form-item>

      <div class="form-section">
        <span class="section-bar"></span>
        <span class="section-title">失败自动重试</span>
        <span class="section-sub">默认关闭（次数 = 1）；仅作用于调度触发的运行</span>
      </div>

      <el-form-item label="最大尝试次数">
        <el-input-number v-model="spiderForm.retry_max_attempts" :min="1" :max="50" controls-position="right" />
        <span class="form-tip inline">1 = 不重试；包含首次运行</span>
      </el-form-item>

      <el-form-item label="退避（秒）">
        <el-input-number v-model="spiderForm.retry_backoff_seconds" :min="0" :max="2592000" :step="10" controls-position="right" />
        <span class="form-tip inline">线性退避：第 k 次失败后等待 backoff × k 秒</span>
      </el-form-item>

      <el-form-item label="重试条件">
        <el-checkbox-group v-model="spiderForm.retry_on">
          <el-checkbox label="lost">节点丢失</el-checkbox>
          <el-checkbox label="env_error">环境准备失败</el-checkbox>
          <el-checkbox label="failed">一般失败</el-checkbox>
          <el-checkbox label="timeout">超时</el-checkbox>
        </el-checkbox-group>
        <div class="form-tip">整任务重跑可能重复入库，请谨慎开启；默认仅节点丢失与环境准备失败。</div>
      </el-form-item>

      <div class="form-section">
        <span class="section-bar"></span>
        <span class="section-title">定时调度</span>
        <span class="section-sub">可选；一个爬虫可配置多条调度（此表单维护一条）</span>
      </div>

      <el-form-item label="开启调度">
        <el-switch v-model="spiderForm.schedule_enabled" />
        <span class="form-tip inline">{{ spiderForm.schedule_enabled ? '已开启' : '已关闭' }}</span>
      </el-form-item>

      <template v-if="spiderForm.schedule_enabled">
        <el-form-item label="触发方式">
          <el-radio-group v-model="spiderForm.schedule_type">
            <el-radio value="cron">Cron表达式</el-radio>
            <el-radio value="interval">固定间隔</el-radio>
            <el-radio value="once">一次性</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="spiderForm.schedule_type === 'cron'" label="Cron表达式">
          <el-input v-model="spiderForm.cron_expr" placeholder="例如: 0 */2 * * * (每2小时)" />
        </el-form-item>

        <el-form-item v-if="spiderForm.schedule_type === 'interval'" label="间隔时间">
          <el-input-number v-model="spiderForm.interval_minutes" :min="1" :max="525600" />
          <span class="form-tip inline">分钟</span>
        </el-form-item>

        <el-form-item v-if="spiderForm.schedule_type === 'once'" label="运行时间">
          <el-date-picker
            v-model="spiderForm.run_at"
            type="datetime"
            placeholder="选择运行时间"
            :disabled-date="(d) => d.getTime() < Date.now() - 86400000"
            style="width: 100%"
          />
        </el-form-item>

        <el-form-item label="时区">
          <el-select v-model="spiderForm.schedule_timezone" filterable allow-create default-first-option style="width: 100%">
            <el-option v-for="tz in scheduleTimezones" :key="tz" :label="tz" :value="tz" />
          </el-select>
        </el-form-item>

        <el-form-item label="重叠策略">
          <el-select v-model="spiderForm.schedule_overlap_policy" style="width: 100%">
            <el-option label="跳过（默认）" value="skip" />
            <el-option label="排队一个" value="queue" />
            <el-option label="允许并行" value="allow" />
          </el-select>
        </el-form-item>

        <el-form-item label="错过策略">
          <el-select v-model="spiderForm.schedule_misfire_policy" style="width: 100%">
            <el-option label="跳过（默认）" value="skip" />
            <el-option label="补跑一次" value="run_once" />
          </el-select>
        </el-form-item>

        <el-form-item label="错过宽限（秒）">
          <el-input-number v-model="spiderForm.schedule_misfire_grace_seconds" :min="0" :max="2592000" :step="60" controls-position="right" />
        </el-form-item>

        <el-form-item label="调度超时（秒）">
          <el-input-number v-model="spiderForm.schedule_timeout_seconds" :min="0" :step="60" controls-position="right" />
          <span class="form-tip inline">0 = 不限</span>
        </el-form-item>

        <el-form-item label="运行目标">
          <el-radio-group v-model="spiderForm.schedule_target_kind">
            <el-radio-button value="server">指定服务器</el-radio-button>
            <el-radio-button value="labels">按标签</el-radio-button>
            <el-radio-button value="any">任意服务器</el-radio-button>
            <el-radio-button value="legacy">旧节点（弃用）</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="spiderForm.schedule_target_kind === 'server'" label="服务器" required>
          <el-select v-model="spiderForm.schedule_server_id" filterable placeholder="选择服务器" style="width: 100%">
            <el-option v-for="s in serverOptions" :key="s.id" :value="s.id"
                       :label="`${s.name}（${s.host}）`" :disabled="s.admin_state !== 'active'" />
          </el-select>
        </el-form-item>

        <el-form-item v-if="spiderForm.schedule_target_kind === 'labels'" label="服务器标签" required>
          <KeyValueTable v-model="spiderForm.schedule_labels" key-placeholder="标签名，如 region" value-placeholder="值，如 sh" add-label="标签" />
        </el-form-item>

        <el-form-item v-if="spiderForm.schedule_target_kind === 'any'" label="说明">
          <span class="form-tip">由任意团队可见、在线、有空槽的服务器领取。</span>
        </el-form-item>

        <el-form-item v-if="spiderForm.schedule_target_kind === 'legacy'" label="旧节点">
          <el-select v-model="spiderForm.schedule_node_id" placeholder="不选 = 本地运行" clearable style="width: 100%">
            <el-option v-for="n in nodeOptions" :key="n.id" :label="`${n.name}（${n.connect_type}）`" :value="n.id" />
          </el-select>
        </el-form-item>

        <el-form-item label="运行模式">
          <el-radio-group v-model="spiderForm.schedule_mode">
            <el-radio-button value="standalone">单机</el-radio-button>
            <el-radio-button value="distributed">分布式</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="spiderForm.schedule_mode === 'distributed'" label="Worker 数" required>
          <el-input-number v-model="spiderForm.schedule_worker_count" :min="1" :max="64" controls-position="right" />
        </el-form-item>

        <el-form-item label="调度设置（-s）">
          <KeyValueTable v-model="spiderForm.schedule_settings" key-placeholder="如 LOG_LEVEL" value-placeholder="如 DEBUG" add-label="设置" />
        </el-form-item>

        <el-form-item label="调度参数（-a）">
          <KeyValueTable v-model="spiderForm.schedule_spider_args" key-placeholder="如 start_date" value-placeholder="如 2026-12-01" add-label="参数" />
        </el-form-item>

        <el-form-item label="调度环境变量">
          <KeyValueTable v-model="spiderForm.schedule_env" key-placeholder="如 API_REGION" value-placeholder="值，或 secret:<名称>" add-label="环境变量" />
        </el-form-item>

        <el-form-item label="附加命令行参数">
          <el-input v-model="spiderForm.schedule_args" placeholder='兼容旧用法：如 -a start_date=2026-08-01（触发时追加到启动命令末尾）' />
        </el-form-item>
      </template>
    </el-form>

    <template #footer>
      <el-button @click="$emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" @click="handleSubmit" :loading="submitting">确定</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { fetchAllPages } from '@/utils/pagination'
import { ref, reactive, computed, watch, nextTick, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { createSpider, updateSpider } from '@/api/spider'
import { getProjects } from '@/api/project'
import { getSchedules, createSchedule, updateSchedule, disableSchedule } from '@/api/schedule'
import { getServers } from '@/api/server'
import { getNodes } from '@/api/node'
import KeyValueTable from '@/components/KeyValueTable.vue'
import { toRows, toObject } from '@/utils/serverState'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  // null=创建（登记）模式；传入爬虫对象=编辑模式
  spider: { type: Object, default: null },
  // 创建时预选的项目（如从项目详情页跳转）
  defaultProjectId: { type: Number, default: null }
})

const emit = defineEmits(['update:modelValue', 'saved'])

const isEdit = computed(() => !!props.spider)

const projects = ref([])
const serverOptions = ref([])
const nodeOptions = ref([])
const submitting = ref(false)
const formRef = ref(null)
const nameInputRef = ref(null)
const existingSchedule = ref(null)

const rowsOrDefault = (obj) => {
  const rows = toRows(obj)
  return rows.length ? rows : [{ key: '', value: '' }]
}

const scheduleTimezones = [
  'Asia/Shanghai', 'UTC', 'Asia/Tokyo', 'Asia/Singapore',
  'Europe/London', 'Europe/Berlin', 'America/New_York', 'America/Los_Angeles'
]

const defaultRetryPolicy = () => ({
  max_attempts: 1, backoff_seconds: 60, retry_on: ['lost', 'env_error']
})

const spiderForm = reactive({
  name: '',
  project_id: null,
  description: '',
  enabled: true,
  timeout_seconds: null,
  max_concurrent: 1,
  default_args: [{ key: '', value: '' }],
  default_settings: [{ key: '', value: '' }],
  default_env: [{ key: '', value: '' }],
  retry_max_attempts: 1,
  retry_backoff_seconds: 60,
  retry_on: ['lost', 'env_error'],
  schedule_enabled: false,
  schedule_type: 'cron',
  cron_expr: '',
  interval_minutes: 60,
  run_at: null,
  schedule_timezone: 'Asia/Shanghai',
  schedule_overlap_policy: 'skip',
  schedule_misfire_policy: 'skip',
  schedule_misfire_grace_seconds: 3600,
  schedule_timeout_seconds: 3600,
  schedule_mode: 'standalone',
  schedule_worker_count: 1,
  schedule_target_kind: 'any',
  schedule_server_id: null,
  schedule_labels: [{ key: '', value: '' }],
  schedule_node_id: null,
  schedule_args: '',
  schedule_settings: [{ key: '', value: '' }],
  schedule_spider_args: [{ key: '', value: '' }],
  schedule_env: [{ key: '', value: '' }]
})

const rules = {
  name: [{ required: true, message: '请输入爬虫名称', trigger: 'blur' }],
  project_id: [{ required: true, message: '请选择项目', trigger: 'change' }]
}

const loadOptions = async () => {
  loadProjects()
  try {
    const [servers, nodes] = await Promise.all([getServers({ limit: 200 }), getNodes()])
    serverOptions.value = Array.isArray(servers?.items) ? servers.items : []
    nodeOptions.value = Array.isArray(nodes) ? nodes : []
  } catch (error) {
    serverOptions.value = []
    nodeOptions.value = []
  }
}

const handleDialogOpen = () => {
  initForm()
  loadOptions()
  formRef.value?.clearValidate()
  nextTick(() => nameInputRef.value?.focus())
}

const initForm = () => {
  existingSchedule.value = null
  if (props.spider) {
    const row = props.spider
    const retry = row.retry_policy || defaultRetryPolicy()
    Object.assign(spiderForm, {
      name: row.name || '',
      project_id: row.project_id,
      description: row.description || '',
      enabled: row.enabled !== false,
      timeout_seconds: row.timeout_seconds ?? null,
      max_concurrent: row.max_concurrent ?? 1,
      default_args: rowsOrDefault(row.default_args),
      default_settings: rowsOrDefault(row.default_settings),
      default_env: rowsOrDefault(row.default_env),
      retry_max_attempts: retry.max_attempts ?? 1,
      retry_backoff_seconds: retry.backoff_seconds ?? 60,
      retry_on: Array.isArray(retry.retry_on) ? [...retry.retry_on] : ['lost', 'env_error'],
      schedule_enabled: false,
      schedule_type: 'cron',
      cron_expr: '0 * * * *',
      interval_minutes: 60,
      run_at: null,
      schedule_timezone: 'Asia/Shanghai',
      schedule_overlap_policy: 'skip',
      schedule_misfire_policy: 'skip',
      schedule_misfire_grace_seconds: 3600,
      schedule_timeout_seconds: row.timeout_seconds ?? 3600,
      schedule_mode: 'standalone',
      schedule_worker_count: 1,
      schedule_target_kind: 'any',
      schedule_server_id: null,
      schedule_labels: [{ key: '', value: '' }],
      schedule_node_id: null,
      schedule_args: '',
      schedule_settings: [{ key: '', value: '' }],
      schedule_spider_args: [{ key: '', value: '' }],
      schedule_env: [{ key: '', value: '' }]
    })
    loadExistingSchedule(row.id)
  } else {
    const retry = defaultRetryPolicy()
    Object.assign(spiderForm, {
      name: '',
      project_id: props.defaultProjectId,
      description: '',
      enabled: true,
      timeout_seconds: null,
      max_concurrent: 1,
      default_args: [{ key: '', value: '' }],
      default_settings: [{ key: '', value: '' }],
      default_env: [{ key: '', value: '' }],
      retry_max_attempts: retry.max_attempts,
      retry_backoff_seconds: retry.backoff_seconds,
      retry_on: [...retry.retry_on],
      schedule_enabled: false,
      schedule_type: 'cron',
      cron_expr: '',
      interval_minutes: 60,
      run_at: null,
      schedule_timezone: 'Asia/Shanghai',
      schedule_overlap_policy: 'skip',
      schedule_misfire_policy: 'skip',
      schedule_misfire_grace_seconds: 3600,
      schedule_timeout_seconds: 3600,
      schedule_mode: 'standalone',
      schedule_worker_count: 1,
      schedule_target_kind: 'any',
      schedule_server_id: null,
      schedule_labels: [{ key: '', value: '' }],
      schedule_node_id: null,
      schedule_args: '',
      schedule_settings: [{ key: '', value: '' }],
      schedule_spider_args: [{ key: '', value: '' }],
      schedule_env: [{ key: '', value: '' }]
    })
  }
}

// 编辑模式：从 /schedules 读取该爬虫的一条调度并回显
const loadExistingSchedule = async (spiderId) => {
  try {
    const list = await getSchedules({ spider_id: spiderId })
    if (list && list.length > 0) {
      const sched = list[0]
      existingSchedule.value = sched
      spiderForm.schedule_enabled = !!sched.enabled
      spiderForm.schedule_type = sched.schedule_type || 'cron'
      spiderForm.cron_expr = sched.cron_expr || '0 * * * *'
      spiderForm.interval_minutes = sched.interval_seconds
        ? Math.max(1, Math.round(sched.interval_seconds / 60))
        : 60
      spiderForm.run_at = sched.run_at ? new Date(sched.run_at + '+08:00') : null
      spiderForm.schedule_timezone = sched.timezone || 'Asia/Shanghai'
      spiderForm.schedule_overlap_policy = sched.overlap_policy || 'skip'
      spiderForm.schedule_misfire_policy = sched.misfire_policy || 'skip'
      spiderForm.schedule_misfire_grace_seconds = sched.misfire_grace_seconds ?? 3600
      spiderForm.schedule_timeout_seconds = sched.timeout_seconds ?? 3600
      spiderForm.schedule_mode = sched.mode || 'standalone'
      spiderForm.schedule_worker_count = sched.worker_count ?? (sched.mode === 'distributed' ? 2 : 1)
      spiderForm.schedule_args = sched.args || ''
      spiderForm.schedule_settings = rowsOrDefault(sched.settings)
      spiderForm.schedule_spider_args = rowsOrDefault(sched.spider_args)
      spiderForm.schedule_env = rowsOrDefault(sched.env)
      const target = sched.target || null
      if (target?.server_id != null) {
        spiderForm.schedule_target_kind = 'server'
        spiderForm.schedule_server_id = target.server_id
      } else if (target?.labels && Object.keys(target.labels).length) {
        spiderForm.schedule_target_kind = 'labels'
        spiderForm.schedule_labels = rowsOrDefault(target.labels)
      } else if (target?.any) {
        spiderForm.schedule_target_kind = 'any'
      } else if (sched.node_id != null) {
        spiderForm.schedule_target_kind = 'legacy'
      } else {
        spiderForm.schedule_target_kind = 'any'
      }
      spiderForm.schedule_node_id = sched.node_id ?? null
    }
  } catch (error) {
    // 读取失败不阻塞编辑，保持关闭状态
  }
}

const loadProjects = async () => {
  try {
    const response = await fetchAllPages(getProjects)
    projects.value = response.items || []
  } catch (error) {
    projects.value = []
  }
}

const buildTriggerPayload = (type, { cronExpr, intervalMinutes, runAt }) => {
  if (type === 'cron') return { cron_expr: cronExpr }
  if (type === 'interval') return { interval_seconds: Math.round(intervalMinutes * 60) }
  if (type === 'once') return { run_at: runAt ? new Date(runAt).toISOString() : null }
  return {}
}

// 提交后同步调度（写 /schedules）
const syncSchedule = async (spiderId) => {
  if (spiderForm.schedule_enabled) {
    const type = spiderForm.schedule_type
    if (type === 'cron' && !spiderForm.cron_expr?.trim()) throw new Error('请填写 Cron 表达式')
    if (type === 'once' && !spiderForm.run_at) throw new Error('请选择一次性调度的运行时间')
    const payload = {
      schedule_type: type,
      ...buildTriggerPayload(type, {
        cronExpr: spiderForm.cron_expr?.trim(),
        intervalMinutes: spiderForm.interval_minutes,
        runAt: spiderForm.run_at
      }),
      timezone: spiderForm.schedule_timezone || 'Asia/Shanghai',
      timeout_seconds: spiderForm.schedule_timeout_seconds ?? 3600,
      overlap_policy: spiderForm.schedule_overlap_policy || 'skip',
      misfire_policy: spiderForm.schedule_misfire_policy || 'skip',
      misfire_grace_seconds: spiderForm.schedule_misfire_grace_seconds ?? 3600,
      mode: spiderForm.schedule_mode || 'standalone',
      worker_count: spiderForm.schedule_mode === 'distributed' ? (spiderForm.schedule_worker_count || 1) : 1,
      enabled: true
    }
    if (spiderForm.schedule_args?.trim()) payload.args = spiderForm.schedule_args.trim()
    const scheduleArgs = toObject(spiderForm.schedule_spider_args)
    const scheduleSettings = toObject(spiderForm.schedule_settings)
    const scheduleEnv = toObject(spiderForm.schedule_env)
    if (Object.keys(scheduleArgs).length) payload.spider_args = scheduleArgs
    if (Object.keys(scheduleSettings).length) payload.settings = scheduleSettings
    if (Object.keys(scheduleEnv).length) payload.env = scheduleEnv
    if (spiderForm.schedule_target_kind === 'server') {
      if (!spiderForm.schedule_server_id) throw new Error('请选择调度目标服务器')
      payload.target = { server_id: spiderForm.schedule_server_id }
    } else if (spiderForm.schedule_target_kind === 'labels') {
      const labels = toObject(spiderForm.schedule_labels)
      if (!Object.keys(labels).length) throw new Error('请至少填写一个服务器标签')
      payload.target = { labels }
    } else if (spiderForm.schedule_target_kind === 'any') {
      payload.target = { any: true }
    } else {
      payload.target = null
      payload.node_id = spiderForm.schedule_node_id || null
    }
    if (existingSchedule.value) {
      await updateSchedule(existingSchedule.value.id, payload)
    } else {
      await createSchedule({ ...payload, spider_id: spiderId })
    }
  } else if (existingSchedule.value) {
    await disableSchedule(existingSchedule.value.id)
  }
}

const mappingOrNull = (rows) => {
  const obj = toObject(rows)
  return Object.keys(obj).length ? obj : null
}

const handleSubmit = async () => {
  try {
    await formRef.value.validate()
    submitting.value = true
    const defaultArgs = mappingOrNull(spiderForm.default_args)
    const defaultSettings = mappingOrNull(spiderForm.default_settings)
    const defaultEnv = mappingOrNull(spiderForm.default_env)
    const timeout = spiderForm.timeout_seconds === '' ? null : spiderForm.timeout_seconds
    const retryPolicy = {
      max_attempts: spiderForm.retry_max_attempts ?? 1,
      backoff_seconds: spiderForm.retry_backoff_seconds ?? 60,
      retry_on: Array.isArray(spiderForm.retry_on) ? [...spiderForm.retry_on] : []
    }

    if (isEdit.value) {
      const updateData = {
        name: spiderForm.name.trim(),
        description: spiderForm.description?.trim() || null,
        enabled: !!spiderForm.enabled,
        status: spiderForm.enabled ? 'active' : 'disabled',
        timeout_seconds: timeout,
        max_concurrent: spiderForm.max_concurrent,
        default_args: defaultArgs,
        default_settings: defaultSettings,
        default_env: defaultEnv,
        retry_policy: retryPolicy
      }
      await updateSpider(props.spider.id, updateData)
      try {
        await syncSchedule(props.spider.id)
      } catch (error) {
        ElMessage.warning('爬虫已更新，但定时调度配置失败: ' + (error.response?.data?.detail || error.message || '未知错误'))
      }
      ElMessage.success('更新成功')
    } else {
      const payload = {
        name: spiderForm.name.trim(),
        project_id: spiderForm.project_id,
        description: spiderForm.description?.trim() || null,
        spider_type: 'crawlo',
        enabled: !!spiderForm.enabled,
        timeout_seconds: timeout,
        max_concurrent: spiderForm.max_concurrent,
        default_args: defaultArgs,
        default_settings: defaultSettings,
        default_env: defaultEnv,
        retry_policy: retryPolicy
      }
      const newSpider = await createSpider(payload)
      if (spiderForm.schedule_enabled) {
        try {
          await syncSchedule(newSpider.id)
          ElMessage.success('爬虫登记成功，定时调度已配置')
        } catch (error) {
          ElMessage.warning('爬虫已登记，但定时调度配置失败: ' + (error.response?.data?.detail || error.message || '未知错误'))
        }
      } else {
        ElMessage.success('爬虫登记成功')
      }
    }
    emit('update:modelValue', false)
    emit('saved')
  } catch (error) {
    // 表单校验失败由 element 提示；接口错误由请求拦截器统一提示
    if (error?.message && !error.isAxiosError && !String(error.message).includes('validate')) {
      ElMessage.warning(error.message)
    }
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.form-section {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 6px 0 14px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--cp-border-light);
}

.section-bar {
  width: 3px;
  height: 14px;
  background: var(--cp-primary);
  border-radius: 2px;
}

.section-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--cp-text-primary);
  letter-spacing: 0.5px;
}

.section-sub {
  font-size: 12px;
  color: var(--cp-text-secondary);
  margin-left: 4px;
}

.form-tip {
  margin-top: 4px;
  color: var(--cp-text-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.form-tip.inline {
  margin: 0 0 0 10px;
}

.form-tip code {
  background: var(--cp-page-bg);
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 12px;
}
</style>
