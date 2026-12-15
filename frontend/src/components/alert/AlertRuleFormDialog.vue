<template>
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
          <span class="form-hint">% （本次条目数 &lt; 中位数 × 百分比）</span>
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
</template>

<script setup>
// 新建 / 编辑告警规则对话框。rule 为空 = 新建；传入规则行 = 编辑（规则类型不可改）。
// 项目 / 爬虫 / 渠道选项由父页面加载后传入；保存成功后触发 saved
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { notifyError } from '@/api/request'
import { createAlertRule, updateAlertRule } from '@/api/alert'
import { useUserStore } from '@/stores/user'
import { RULE_TYPES, SCOPE_TYPES as scopeTypes, channelTypeLabel, defaultConfig, buildRulePayload } from './alertRuleMeta'

const props = defineProps({
  rule: { type: Object, default: null },
  projects: { type: Array, default: () => [] },
  spiders: { type: Array, default: () => [] },
  channels: { type: Array, default: () => [] }
})
const emit = defineEmits(['saved'])
const dialogVisible = defineModel({ type: Boolean, default: false })

const userStore = useUserStore()
const saving = ref(false)
const editingId = ref(null)

// 新建时隐藏暂不可用的类型；编辑已存在的规则（类型不可改）时保留完整列表以正确显示名称
const formRuleTypes = computed(() => (editingId.value ? RULE_TYPES : RULE_TYPES.filter(t => !t.unavailable)))

const teamOptions = computed(() => userStore.teams || [])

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

const formTeamOptions = computed(() => {
  const opts = [...teamOptions.value]
  if (userStore.isAdmin && form.scope_type === 'server_label') {
    opts.push({ id: 0, name: '平台级（仅管理员）' })
  }
  return opts
})
const channelOptions = computed(() => props.channels)
const filteredProjects = computed(() => {
  if (!form.team_id || form.team_id === 0) return props.projects
  return props.projects.filter(p => Number(p.team_id) === Number(form.team_id))
})
const filteredSpiders = computed(() => {
  if (!form.team_id || form.team_id === 0) return props.spiders
  const pids = new Set(filteredProjects.value.map(p => p.id))
  return props.spiders.filter(s => pids.has(s.project_id) || Number(s.team_id) === Number(form.team_id))
})

const onRuleTypeChange = (t) => {
  if (!editingId.value) form.config = defaultConfig(t)
}
const onTeamChange = () => {
  form.project_id = null
  form.spider_id = null
}

const initCreate = () => {
  editingId.value = null
  Object.assign(form, defaultForm())
}

const initEdit = (row) => {
  editingId.value = row.id
  const cfg = { ...defaultConfig(row.rule_type), ...(row.config || {}) }
  const outcomesText = Array.isArray(cfg.outcomes) ? cfg.outcomes.join(',') : ''
  delete cfg.outcomes
  const scopeRef = row.scope_ref || {}
  const labelRows = Object.entries(scopeRef).map(([key, value]) => ({ key, value: String(value) }))
  Object.assign(form, {
    name: row.name,
    rule_type: row.rule_type,
    team_id: row.team_id ?? 0,
    scope_type: row.scope_type || 'team',
    project_id: row.project_id || scopeRef.project_id || null,
    spider_id: row.spider_id || scopeRef.spider_id || null,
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
}

// 每次打开按 rule 重新初始化（在渲染前执行）
watch(dialogVisible, (open) => {
  if (!open) return
  if (props.rule) initEdit(props.rule)
  else initCreate()
})

const handleSubmit = async () => {
  if (!form.name) { ElMessage.warning('请填写规则名称'); return }
  if (form.team_id === null || form.team_id === undefined) { ElMessage.warning('请选择所属团队'); return }
  if (form.scope_type === 'project' && !form.project_id) { ElMessage.warning('请选择项目'); return }
  if (form.scope_type === 'spider' && !form.spider_id) { ElMessage.warning('请选择爬虫'); return }
  if (form.scope_type === 'server_label' && !Object.keys(buildRulePayload(form).scope_ref || {}).length) {
    ElMessage.warning('请至少填写一个服务器标签'); return
  }
  saving.value = true
  try {
    const payload = buildRulePayload(form)
    if (editingId.value) {
      await updateAlertRule(editingId.value, payload)
      ElMessage.success('规则已更新')
    } else {
      await createAlertRule(payload)
      ElMessage.success('规则已创建')
    }
    dialogVisible.value = false
    emit('saved')
  } catch (e) {
    notifyError(e, '保存规则失败')
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.form-hint { margin-left: 8px; color: #999; font-size: 12px; }
.label-rows { width: 100%; }
.label-row { display: flex; gap: 8px; margin-bottom: 6px; align-items: center; }
</style>
