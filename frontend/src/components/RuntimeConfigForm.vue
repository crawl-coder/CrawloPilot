<template>
  <div class="runtime-form">
    <el-form-item label="运行时">
      <el-select v-model="kind" :disabled="disabled" style="width: 220px">
        <el-option v-if="allowInherit" value="__inherit__" label="继承项目默认" />
        <el-option value="venv" label="venv（默认，用户级隔离）" />
        <el-option value="docker" label="Docker（容器隔离）" />
      </el-select>
      <span v-if="kind === 'docker'" class="hint inline">Agent 需上报 docker 能力；代码只读挂载，依赖层镜像按环境摘要缓存</span>
    </el-form-item>
    <template v-if="kind !== '__inherit__'">
      <el-form-item label="Python 版本">
        <el-select v-model="python" :disabled="disabled" clearable filterable allow-create
                   placeholder="留空 = Agent 默认" style="width: 160px">
          <el-option v-for="v in pythonOptions" :key="v" :value="v" :label="v" />
        </el-select>
        <span class="hint inline">小版本，如 3.11 / 3.12；venv 要求服务器具备该版本</span>
      </el-form-item>
      <el-form-item label="Extras">
        <el-select v-model="extras" :disabled="disabled" multiple filterable collapse-tags
                   collapse-tags-tooltip placeholder="不安装额外 extras" style="width: 100%">
          <el-option v-for="e in extraOptions" :key="e.value" :value="e.value" :label="e.label" />
        </el-select>
        <div class="hint">
          对应 Crawlo 的 extras（如 render / stealth 会使用带浏览器的官方 runner 镜像并加 --shm-size）；
          venv 安装为 <code>crawlo[extras]</code>。
        </div>
      </el-form-item>
      <el-form-item label="Crawlo 版本">
        <el-input v-model="crawloVersion" :disabled="disabled" clearable maxlength="32"
                  placeholder="留空 = 平台默认（仅允许列表内可覆盖）" style="width: 260px" />
        <span class="hint inline">由平台统一钉住；项目 / 爬虫只能在平台允许列表内覆盖</span>
      </el-form-item>
      <el-form-item v-if="kind === 'docker'" label="镜像（高级）">
        <el-input v-model="image" :disabled="disabled" clearable maxlength="256"
                  placeholder="项目自带 Dockerfile 或现成镜像（P4 仅保存不参与运行）" style="width: 100%" />
      </el-form-item>
    </template>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  modelValue: { type: Object, default: null },
  disabled: { type: Boolean, default: false },
  allowInherit: { type: Boolean, default: false }
})
const emit = defineEmits(['update:modelValue'])

const knownExtras = [
  { value: 'render', label: 'render（playwright / camoufox / DrissionPage）' },
  { value: 'stealth', label: 'stealth（cloakbrowser）' },
  { value: 'cli', label: 'cli' },
  { value: 'dates', label: 'dates' },
  { value: 'database', label: 'database' },
  { value: 'sqlite', label: 'sqlite' },
  { value: 'postgresql', label: 'postgresql' },
  { value: 'clickhouse', label: 'clickhouse' },
  { value: 'elasticsearch', label: 'elasticsearch' },
  { value: 'hbase', label: 'hbase' },
  { value: 'bloom', label: 'bloom' },
  { value: 'mcp', label: 'mcp' },
  { value: 'monitoring', label: 'monitoring' }
]
const extraOptions = knownExtras
const pythonOptions = ['3.10', '3.11', '3.12', '3.13']

const current = computed(() => (props.modelValue && typeof props.modelValue === 'object' ? props.modelValue : {}))
const kind = computed({
  get: () => current.value.kind || (props.allowInherit && !props.modelValue ? '__inherit__' : 'venv'),
  set: (v) => {
    if (v === '__inherit__') {
      emit('update:modelValue', null)
      return
    }
    emit('update:modelValue', { ...clean(current.value), kind: v })
  }
})
const python = computed({
  get: () => current.value.python || '',
  set: (v) => update('python', v || null)
})
const extras = computed({
  get: () => Array.isArray(current.value.extras) ? current.value.extras : [],
  set: (v) => update('extras', v && v.length ? v : null)
})
const crawloVersion = computed({
  get: () => current.value.crawlo_version || '',
  set: (v) => update('crawlo_version', (v || '').trim() || null)
})
const image = computed({
  get: () => current.value.image || '',
  set: (v) => update('image', (v || '').trim() || null)
})

const clean = (obj) => {
  const out = {}
  if (!obj) return out
  for (const key of ['kind', 'python', 'extras', 'image', 'crawlo_version']) {
    if (obj[key] !== undefined && obj[key] !== null && obj[key] !== '' &&
        !(Array.isArray(obj[key]) && !obj[key].length)) out[key] = obj[key]
  }
  return out
}
const update = (key, value) => {
  const next = clean({ ...current.value, kind: current.value.kind || 'venv' })
  if (value === null || value === undefined || value === '') delete next[key]
  else next[key] = value
  emit('update:modelValue', next)
}
</script>

<style scoped>
.runtime-form .hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  line-height: 1.6;
}
.runtime-form .hint.inline {
  margin-left: 10px;
}
.runtime-form .hint code {
  background: var(--cp-page-bg, #f5f7fa);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}
</style>
