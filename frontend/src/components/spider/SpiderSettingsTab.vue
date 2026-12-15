<template>
  <div class="spider-settings-tab">
    <el-form :model="settingsForm" label-width="150px" class="settings-form" v-loading="loading">
      <el-card shadow="never" class="section-card">
        <template #header><span>基本信息</span></template>
        <el-form-item label="爬虫名称" required>
          <el-input v-model="settingsForm.name" maxlength="128" :disabled="!can('spider:write')" />
        </el-form-item>
        <el-form-item label="所属项目">
          <el-link type="primary" @click="goProject">{{ project?.name || projectLabel }}</el-link>
          <span class="muted" style="margin-left: 8px">归属项目不可在此变更</span>
        </el-form-item>
        <el-form-item label="模块 / 类名">
          <span class="mono">{{ spider?.module || '-' }}{{ spider?.class_name ? '.' + spider.class_name : '' }}</span>
          <span class="muted" style="margin-left: 8px">由版本静态发现写入</span>
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="settingsForm.description" type="textarea" :rows="2" :disabled="!can('spider:write')" />
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="settingsForm.enabled" :disabled="!can('spider:write') || spider?.missing" />
          <span class="form-tip inline">
            {{ spider?.missing ? '爬虫在当前版本中已不存在，需先发现 / 发布包含它的版本' : '禁用后无法运行' }}
          </span>
        </el-form-item>
        <el-form-item label="超时（秒）">
          <el-input-number
            v-model="settingsForm.timeout_seconds"
            :min="0"
            :step="600"
            controls-position="right"
            :disabled="!can('spider:write')"
            placeholder="留空 = 全局默认"
          />
          <span class="form-tip inline">留空 = 继承全局默认；0 = 不限</span>
        </el-form-item>
        <el-form-item label="并发上限">
          <el-input-number
            v-model="settingsForm.max_concurrent"
            :min="0"
            :max="100"
            controls-position="right"
            :disabled="!can('spider:write')"
          />
          <span class="form-tip inline">0 = 不限</span>
        </el-form-item>
      </el-card>

      <el-card shadow="never" class="section-card">
        <template #header>
          <div class="card-head">
            <span>默认运行参数</span>
            <span class="muted">四层合并：项目默认 → 爬虫默认 → 调度 → 单次运行</span>
          </div>
        </template>
        <el-form-item label="默认参数（-a）">
          <KeyValueTable
            v-model="settingsForm.default_args"
            key-placeholder="如 start_date"
            value-placeholder="如 2026-12-01"
            add-label="默认参数"
          />
        </el-form-item>
        <el-form-item label="默认设置（-s）">
          <KeyValueTable
            v-model="settingsForm.default_settings"
            key-placeholder="如 LOG_LEVEL"
            value-placeholder="如 DEBUG"
            add-label="默认设置"
          />
        </el-form-item>
        <el-form-item label="默认环境变量">
          <KeyValueTable
            v-model="settingsForm.default_env"
            key-placeholder="如 API_REGION"
            value-placeholder="值，或 secret:<名称>"
            add-label="环境变量"
          />
          <div class="form-tip">env 值可写 <code>secret:&lt;名称&gt;</code> 引用项目 / 团队密钥（项目级优先）；运行详情中显示为 <code>******</code>。</div>
        </el-form-item>
      </el-card>

      <el-card shadow="never" class="section-card">
        <template #header>
          <div class="card-head">
            <span>运行环境与断点续爬</span>
            <span class="muted">爬虫级 runtime 覆盖项目级同名字段；未设置时继承项目默认</span>
          </div>
        </template>
        <RuntimeConfigForm v-model="settingsForm.runtime" :allow-inherit="true"
                           :disabled="!can('spider:write')" />
        <el-form-item label="断点续爬">
          <el-switch v-model="settingsForm.checkpoint_enabled" :disabled="!can('spider:write')" />
          <span class="form-tip inline">
            显式开启后，运行注入 Crawlo 检查点配置（CHECKPOINT_ENABLED / CHECKPOINT_SAVE_ON_SIGNAL / CHECKPOINT_DIR）；
            仅单机运行可用，支持“停止并保留断点”与“从断点继续”。
          </span>
        </el-form-item>
        <el-form-item label="保留检查点份数">
          <el-input-number v-model="settingsForm.checkpoint_keep_runs" :min="1" :max="100"
                           controls-position="right" :disabled="!can('spider:write')" />
          <span class="form-tip inline">Crawlo 每项目 + 爬虫维护一份检查点；该值作为保留策略记录</span>
        </el-form-item>
      </el-card>

      <div class="settings-save" v-can="{ perm: 'spider:write', team: spider?.team_id }">
        <el-button type="primary" :loading="savingSettings" @click="handleSaveSettings">保存设置</el-button>
      </div>
    </el-form>
  </div>
</template>

<script setup>
// 爬虫详情「设置」页签：基本信息、默认运行参数、运行环境与断点续爬。
// spider 对象变化（加载 / 刷新）时回填表单；保存成功后通过 saved 事件把新爬虫对象交给父组件
import { ref, reactive, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { notifyError } from '@/api/request'
import { updateSpider } from '@/api/spider'
import { useUserStore } from '@/stores/user'
import { toRows, toObject } from '@/utils/serverState'
import KeyValueTable from '@/components/KeyValueTable.vue'
import RuntimeConfigForm from '@/components/RuntimeConfigForm.vue'

const props = defineProps({
  spiderId: { type: [String, Number], required: true },
  spider: { type: Object, default: null },
  project: { type: Object, default: null },
  loading: { type: Boolean, default: false }
})
const emit = defineEmits(['saved', 'go-project'])

const userStore = useUserStore()
const can = (perm) => userStore.can(perm, props.spider?.team_id ?? undefined)
const projectLabel = computed(() => (props.spider?.project_id ? `#${props.spider.project_id}` : '-'))
const goProject = () => emit('go-project')

// 设置表单
const settingsForm = reactive({
  name: '',
  description: '',
  enabled: true,
  timeout_seconds: null,
  max_concurrent: 1,
  default_args: [{ key: '', value: '' }],
  default_settings: [{ key: '', value: '' }],
  default_env: [{ key: '', value: '' }],
  runtime: null,
  checkpoint_enabled: false,
  checkpoint_keep_runs: 5
})
const savingSettings = ref(false)

const rowsOrDefault = (obj) => {
  const rows = toRows(obj)
  return rows.length ? rows : [{ key: '', value: '' }]
}

const fillSettingsForm = (sp) => {
  if (!sp) return
  Object.assign(settingsForm, {
    name: sp.name || '',
    description: sp.description || '',
    enabled: sp.enabled !== false,
    timeout_seconds: sp.timeout_seconds ?? null,
    max_concurrent: sp.max_concurrent ?? 1,
    default_args: rowsOrDefault(sp.default_args),
    default_settings: rowsOrDefault(sp.default_settings),
    default_env: rowsOrDefault(sp.default_env),
    runtime: sp.runtime && typeof sp.runtime === 'object' ? { ...sp.runtime } : null,
    checkpoint_enabled: !!sp.checkpoint_enabled,
    checkpoint_keep_runs: sp.checkpoint_keep_runs ?? 5
  })
}

// 与原先 loadSpider / 保存后回填表单的时机一致：父组件每次加载都会替换 spider 对象
watch(() => props.spider, fillSettingsForm, { immediate: true })

const mappingOrNull = (rows) => {
  const obj = toObject(rows)
  return Object.keys(obj).length ? obj : null
}

const handleSaveSettings = async () => {
  if (!can('spider:write')) return
  const name = settingsForm.name.trim()
  if (!name) {
    ElMessage.warning('请输入爬虫名称')
    return
  }
  savingSettings.value = true
  try {
    const payload = {
      name,
      description: settingsForm.description?.trim() || null,
      enabled: !!settingsForm.enabled,
      status: settingsForm.enabled ? 'active' : 'disabled',
      timeout_seconds: settingsForm.timeout_seconds === '' ? null : settingsForm.timeout_seconds,
      max_concurrent: settingsForm.max_concurrent ?? 1,
      default_args: mappingOrNull(settingsForm.default_args),
      default_settings: mappingOrNull(settingsForm.default_settings),
      default_env: mappingOrNull(settingsForm.default_env),
      runtime: settingsForm.runtime && typeof settingsForm.runtime === 'object' ? settingsForm.runtime : null,
      checkpoint_enabled: !!settingsForm.checkpoint_enabled,
      checkpoint_keep_runs: settingsForm.checkpoint_keep_runs ?? 5
    }
    const saved = await updateSpider(props.spiderId, payload)
    emit('saved', saved)
    fillSettingsForm(saved)
    ElMessage.success('设置已保存')
  } catch (error) {
    notifyError(error, '保存失败')
  } finally {
    savingSettings.value = false
  }
}
</script>

<style scoped>
.muted {
  color: var(--cp-text-secondary, #909399);
  font-size: 12px;
}
.mono {
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
}
.settings-form {
  max-width: 100%;
}
.section-card {
  margin-bottom: 12px;
  border-radius: 8px;
}
.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.form-tip {
  margin-top: 4px;
  font-size: 12px;
  color: var(--cp-text-secondary, #909399);
  line-height: 1.5;
}
.form-tip.inline {
  margin: 0 0 0 10px;
}
.form-tip code {
  background: var(--cp-page-bg, #f5f7fa);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}
.settings-save {
  display: flex;
  justify-content: flex-end;
  margin-top: 4px;
}
</style>
