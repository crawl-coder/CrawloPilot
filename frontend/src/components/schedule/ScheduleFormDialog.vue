<template>
  <el-dialog v-model="visible" :title="editingId ? '编辑定时任务' : '新建定时任务'" width="560px">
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
            v-for="p in projects"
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
          <el-option v-for="tz in SCHEDULE_TIMEZONES" :key="tz" :label="tz" :value="tz" />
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

      <ScheduleTargetFields
        v-model:kind="createForm.target_kind"
        v-model:server-id="createForm.server_id"
        v-model:labels="createForm.labels"
        v-model:node-id="createForm.node_id"
        :servers="servers"
        :nodes="nodes"
        legacy-placeholder="默认(本地)"
      />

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

      <ScheduleParamsFields
        v-model:settings="createForm.settings"
        v-model:spider-args="createForm.spider_args"
        v-model:env="createForm.env"
        v-model:args="createForm.args"
      />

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
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="creating" @click="submitCreate">
        {{ editingId ? '保存' : '创建' }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
// 新建 / 编辑定时任务对话框。schedule 为空 = 新建；传入调度行 = 编辑（项目 / 爬虫不可改）。
// 选项列表（项目 / 爬虫 / 服务器 / 旧节点）由父页面加载后传入；保存成功后触发 saved
import { ref, reactive, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { notifyError } from '@/api/request'
import { createSchedule, updateSchedule, previewSchedule } from '@/api/schedule'
import { listRevisions } from '@/api/revision'
import { formatDateTime } from '@/utils/common'
import { toRows, toObject } from '@/utils/serverState'
import { SCHEDULE_TIMEZONES, scheduleTargetKind, buildScheduleTarget, cnNaiveToZone } from '@/utils/schedule'
import ScheduleTargetFields from './ScheduleTargetFields.vue'
import ScheduleParamsFields from './ScheduleParamsFields.vue'

const props = defineProps({
  schedule: { type: Object, default: null },
  projects: { type: Array, default: () => [] },
  spiders: { type: Array, default: () => [] },
  servers: { type: Array, default: () => [] },
  nodes: { type: Array, default: () => [] }
})
const emit = defineEmits(['saved'])
const visible = defineModel({ type: Boolean, default: false })

const creating = ref(false)
const editingId = ref(null)
const previewLoading = ref(false)
const previewRuns = ref([])
const revisionOptions = ref([])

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

const filteredSpiderOptions = computed(() => {
  if (!createForm.project_id) return props.spiders
  return props.spiders.filter(s => s.project_id === createForm.project_id)
})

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

const initCreate = () => {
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
}

const initEdit = (row) => {
  editingId.value = row.id
  createForm.project_id = row.project_id ?? null
  createForm.spider_id = row.spider_id ?? null
  createForm.schedule_type = row.schedule_type || 'cron'
  createForm.cron_expr = row.cron_expr || ''
  createForm.interval_minutes = row.interval_seconds
    ? Math.max(1, Math.round(row.interval_seconds / 60))
    : 60
  // 库里是北京时间 naive；表单按调度时区填写 → 换算成调度时区的本地时间回显
  createForm.run_at = row.run_at ? cnNaiveToZone(row.run_at, row.timezone || 'Asia/Shanghai') : null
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
  // 旧本地调度（target 与 node_id 均为空）保持本地执行语义：归为旧节点
  createForm.target_kind = scheduleTargetKind(row, 'legacy')
  createForm.server_id = createForm.target_kind === 'server' ? row.target.server_id : null
  createForm.labels = resetRows(row.target?.labels || {})
  createForm.node_id = row.node_id ?? null
  createForm.enabled = !!row.enabled
  createForm.args = row.args || ''
  createForm.spider_args = resetRows(row.spider_args)
  createForm.settings = resetRows(row.settings)
  createForm.env = resetRows(row.env)
  loadRevisions(row.project_id)
}

// 每次打开按 schedule 重新初始化（在渲染前执行，不会闪现上一次的内容）
watch(visible, (open) => {
  if (!open) return
  if (props.schedule) initEdit(props.schedule)
  else initCreate()
})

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
  try {
    Object.assign(payload, buildScheduleTarget(createForm.target_kind, {
      serverId: createForm.server_id,
      labels: createForm.labels,
      nodeId: createForm.node_id
    }))
  } catch (e) {
    ElMessage.warning(e.message)
    return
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
    // 按调度时区解释的本地时间（naive），与"预览下次触发"一致；此前转成浏览器时区的 UTC 时刻，
    // 调度时区与浏览器时区不同时，保存的时间与预览不一致（E2E 发现）
    payload.run_at = createForm.run_at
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
    visible.value = false
    emit('saved')
  } catch (error) {
    notifyError(error, '创建失败')
  } finally {
    creating.value = false
  }
}
</script>

<style scoped>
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
</style>
