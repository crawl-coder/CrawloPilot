<template>
  <div class="spider-detail">
    <!-- 顶部操作栏 -->
    <div class="top-bar">
      <div class="top-bar-left">
        <el-button @click="$router.back()">
          <el-icon><Back /></el-icon> 返回
        </el-button>
        <h2 class="spider-title">{{ spider?.name || '爬虫详情' }}</h2>
        <el-tag :color="getSpiderTypeColor(spider?.spider_type)" size="small" style="color: white; border: none">
          {{ spider?.spider_type === 'crawlo' ? 'Crawlo⭐' : spider?.spider_type }}
        </el-tag>
        <el-tag v-if="spider?.missing" type="danger" size="small">版本中已不存在</el-tag>
        <el-tag v-else-if="spider && (spider.enabled === false || spider.status === 'disabled')" type="warning" size="small">已禁用</el-tag>
        <el-tag v-else-if="spider" :type="getStatusType(spider.status)" size="small">
          {{ getStatusText(spider.status) }}
        </el-tag>
      </div>
      <div class="top-bar-right">
        <el-button v-if="can('task:run')" type="success" @click="handleRun" :loading="running">
          <el-icon><VideoPlay /></el-icon> 运行
        </el-button>
        <el-button v-if="spider?.project_id" @click="goProject">前往项目</el-button>
        <el-button v-if="can('spider:delete')" type="danger" plain @click="handleDelete">
          <el-icon><Delete /></el-icon> 删除
        </el-button>
      </div>
    </div>

    <!-- 醒目提示 -->
    <el-alert
      v-if="spider?.missing"
      type="error"
      :closable="false"
      show-icon
      class="top-alert"
      title="该爬虫在当前版本中已不存在（missing），无法运行"
    >
      <template #default>
        <div class="alert-body">
          请到项目工作台「版本」页发现 / 发布包含该爬虫的版本，或在「设置」中重新启用后等待发现同步。
          <el-button type="danger" link size="small" @click="goProject">前往项目工作台</el-button>
        </div>
      </template>
    </el-alert>

    <el-alert
      v-else-if="spider && (spider.enabled === false || spider.status === 'disabled')"
      type="warning"
      :closable="false"
      show-icon
      class="top-alert"
      title="该爬虫已禁用，无法运行"
    >
      <template #default>
        <div class="alert-body">
          请先在「设置」页签启用；若爬虫在当前版本中已不存在，请先到项目工作台发现 / 发布包含该爬虫的版本。
          <el-button type="primary" link size="small" @click="goProject">前往项目工作台</el-button>
        </div>
      </template>
    </el-alert>

    <!-- Tab 内容 -->
    <el-tabs v-model="activeTab" style="margin-top: 16px">
      <!-- 概览 -->
      <el-tab-pane label="概览" name="overview">
        <el-descriptions :column="2" border v-loading="loading">
          <el-descriptions-item label="爬虫名称">{{ spider?.name }}</el-descriptions-item>
          <el-descriptions-item label="所属项目">
            <el-link type="primary" @click="goProject">{{ project?.name || projectLabel }}</el-link>
          </el-descriptions-item>
          <el-descriptions-item label="类型">
            <el-tag :color="getSpiderTypeColor(spider?.spider_type)" style="color: white; border: none">
              {{ spider?.spider_type === 'crawlo' ? 'Crawlo⭐' : spider?.spider_type }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="状态">
            <el-tag v-if="spider?.missing" type="danger">版本中已不存在（missing）</el-tag>
            <el-tag v-else-if="spider && (spider.enabled === false || spider.status === 'disabled')" type="warning">已禁用</el-tag>
            <el-tag v-else :type="getStatusType(spider?.status)">{{ getStatusText(spider?.status) }}</el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="模块">
            <span class="mono">{{ spider?.module || '-' }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="类名">
            <span class="mono">{{ spider?.class_name || '-' }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="启用">
            <el-tag size="small" :type="spider?.enabled === false ? 'info' : 'success'">
              {{ spider?.enabled === false ? '已禁用' : '已启用' }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="超时（秒）">
            {{ spider?.timeout_seconds != null ? spider.timeout_seconds : '默认（全局）' }}
          </el-descriptions-item>
          <el-descriptions-item label="并发上限">{{ spider?.max_concurrent ?? 1 }}（0 = 不限）</el-descriptions-item>
          <el-descriptions-item label="运行时配置">{{ runtimeSummary }}</el-descriptions-item>
          <el-descriptions-item label="断点续爬">
            <el-tag size="small" :type="spider?.checkpoint_enabled ? 'success' : 'info'">
              {{ spider?.checkpoint_enabled ? `已开启（保留 ${spider?.checkpoint_keep_runs ?? 5} 份）` : '未开启' }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="运行统计">
            总运行 {{ spider?.run_count || 0 }} 次 · 成功 {{ spider?.success_count || 0 }} / 失败 {{ spider?.error_count || 0 }}
          </el-descriptions-item>
          <el-descriptions-item label="描述" :span="2">{{ spider?.description || '无' }}</el-descriptions-item>
          <el-descriptions-item label="默认参数">
            <span class="mono">{{ formatMap(spider?.default_args) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="默认设置">
            <span class="mono">{{ formatMap(spider?.default_settings) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="默认环境变量" :span="2">
            <span class="mono">{{ formatMap(spider?.default_env) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="创建时间">{{ formatDate(spider?.created_at) }}</el-descriptions-item>
          <el-descriptions-item label="更新时间">{{ formatDate(spider?.updated_at) }}</el-descriptions-item>
          <el-descriptions-item v-if="spider?.deploy_nodes?.length" label="部署节点" :span="2">
            <div v-for="node in spider.deploy_nodes" :key="node.id" class="deploy-node-item">
              <el-tag type="success" size="small" style="margin-right: 6px">在线</el-tag>
              <span class="node-label">{{ node.name }}</span>
              <span class="node-host">{{ node.host }}:{{ node.port }}</span>
            </div>
          </el-descriptions-item>
        </el-descriptions>
      </el-tab-pane>

      <!-- 运行记录 -->
      <el-tab-pane label="运行记录" name="runs">
        <RunTrendChart v-if="activeTab === 'runs'" ref="trendRef" :spider-id="spiderId" />
        <div v-loading="runsLoading">
          <el-empty v-if="runs.length === 0 && !runsLoading" description="暂无运行记录" />
          <el-table v-else :data="runs" border size="small">
            <el-table-column prop="id" label="任务ID" width="100">
              <template #default="{ row }">
                <el-link type="primary" @click="goTaskDetail(row)">#{{ row.id }}</el-link>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="100">
              <template #default="{ row }">
                <el-tag :type="getTaskStatusType(row.status)" size="small">
                  {{ getTaskStatusText(row.status) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="触发" width="70">
              <template #default="{ row }">{{ triggerText(row.trigger) }}</template>
            </el-table-column>
            <el-table-column label="服务器" width="140" show-overflow-tooltip>
              <template #default="{ row }">{{ row.server_name || row.node_name || '-' }}</template>
            </el-table-column>
            <el-table-column label="指标" width="200">
              <template #default="{ row }">
                <span style="font-size: 12px; color: var(--cp-text-regular)">
                  响应 {{ row.responses || 0 }} / 条 {{ row.items || 0 }} / 错 {{ row.errors || 0 }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="结束原因" min-width="120" show-overflow-tooltip>
              <template #default="{ row }">{{ row.finish_reason || row.failure_class || '-' }}</template>
            </el-table-column>
            <el-table-column label="时长" width="90">
              <template #default="{ row }">
                {{ row.duration ? `${Number(row.duration).toFixed(1)}s` : '-' }}
              </template>
            </el-table-column>
            <el-table-column label="开始时间" width="170">
              <template #default="{ row }">{{ formatDate(row.started_at || row.created_at) }}</template>
            </el-table-column>
            <el-table-column label="操作" width="140">
              <template #default="{ row }">
                <el-button size="small" @click="goTaskDetail(row)">详情</el-button>
                <el-button
                  v-if="(row.status === 'failed' || row.status === 'timeout' || row.status === 'lost') && can('task:run')"
                  size="small"
                  type="primary"
                  @click="handleRetryRun(row)"
                >
                  重试
                </el-button>
              </template>
            </el-table-column>
          </el-table>
          <el-pagination
            v-if="runsTotal > 0"
            v-model:current-page="runsPage"
            :page-size="runsPageSize"
            :total="runsTotal"
            layout="total, prev, pager, next"
            style="margin-top: 12px; justify-content: flex-end"
            @current-change="loadRecentRuns"
          />
        </div>
      </el-tab-pane>

      <!-- 代码（只读：项目当前版本） -->
      <el-tab-pane label="代码" name="code">
        <div class="code-toolbar">
          <div class="code-info">
            <span class="toolbar-title">项目当前版本代码（只读）</span>
            <template v-if="currentRevision">
              <el-tag size="small" type="success" effect="plain">版本 #{{ currentRevision.seq }}</el-tag>
              <el-tag size="small" type="info">摘要 {{ (currentRevision.digest_short || currentRevision.digest || '').slice(0, 12) }}</el-tag>
              <span class="muted">{{ formatDate(currentRevision.created_at) }}</span>
            </template>
            <span v-else class="muted">项目还没有当前版本</span>
          </div>
          <el-button type="primary" plain size="small" @click="goProject">前往项目工作台</el-button>
        </div>
        <el-alert type="info" :closable="false" show-icon style="margin-bottom: 12px">
          <template #title>
            代码浏览为只读：读取项目当前版本的文件包。在线编辑与 Git 提交 / 推送 / 拉取 / 切换分支已下线，请到项目工作台同步 / 上传新版本并发布。
          </template>
        </el-alert>
        <template v-if="projectLoading">
          <el-skeleton :rows="8" animated />
        </template>
        <RevisionFileBrowser
          v-else-if="project?.current_revision_id"
          :key="`spider-${spiderId}-${project.current_revision_id}`"
          :project-id="project.id"
          :revision-id="project.current_revision_id"
          height="560px"
        />
        <el-empty v-else description="项目还没有当前版本，请先到项目工作台上传代码包或从 Git 同步并发布版本">
          <el-button type="primary" @click="goProject">前往项目工作台</el-button>
        </el-empty>
      </el-tab-pane>

      <!-- 设置 -->
      <el-tab-pane label="设置" name="settings">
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
      </el-tab-pane>
    </el-tabs>

    <!-- 运行爬虫对话框 -->
    <RunDialog v-model="showRunDialog" :spider="spider" @started="onRunStarted" />
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Back, VideoPlay, Delete } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import { getSpider, deleteSpider, updateSpider } from '@/api/spider'
import { getProject } from '@/api/project'
import { getRevision } from '@/api/revision'
import { retryTask } from '@/api/execution'
import { listRuns } from '@/api/run'
import { useUserStore } from '@/stores/user'
import { triggerText } from '@/utils/run'
import { toRows, toObject } from '@/utils/serverState'
import RunTrendChart from '@/components/run/RunTrendChart.vue'
import RevisionFileBrowser from '@/components/RevisionFileBrowser.vue'
import KeyValueTable from '@/components/KeyValueTable.vue'
import RuntimeConfigForm from '@/components/RuntimeConfigForm.vue'
import RunDialog from '@/components/RunDialog.vue'
import { getSpiderStatusType as getStatusType, getSpiderStatusText as getStatusText, getSpiderTypeColor, formatDateTime as formatDate } from '@/utils/common'
import { getTaskStatusType, getTaskStatusText } from '@/utils/common'

const route = useRoute()
const router = useRouter()
const spiderId = route.params.id

const spider = ref(null)
const project = ref(null)
const currentRevision = ref(null)
const trendRef = ref(null)
const loading = ref(false)
const projectLoading = ref(false)
const running = ref(false)

const userStore = useUserStore()
const can = (perm) => userStore.can(perm, spider.value?.team_id ?? undefined)
const activeTab = ref('overview')

const projectLabel = computed(() => (spider.value?.project_id ? `#${spider.value.project_id}` : '-'))
const formatMap = (obj) => {
  if (!obj || typeof obj !== 'object') return '-'
  const entries = Object.entries(obj)
  if (!entries.length) return '-'
  return entries.map(([k, v]) => `${k}=${v}`).join(', ')
}
const formatRuntime = (rt) => {
  if (!rt || typeof rt !== 'object') return ''
  const parts = [rt.kind || 'venv']
  if (rt.python) parts.push(`Python ${rt.python}`)
  if (Array.isArray(rt.extras) && rt.extras.length) parts.push(`extras: ${rt.extras.join(', ')}`)
  if (rt.crawlo_version) parts.push(`crawlo ${rt.crawlo_version}`)
  if (rt.image) parts.push(`image: ${rt.image}`)
  return parts.join(' · ')
}
const runtimeSummary = computed(() => {
  if (spider.value?.runtime) return formatRuntime(spider.value.runtime)
  if (project.value?.runtime) return `继承项目：${formatRuntime(project.value.runtime)}`
  return '默认（venv）'
})

// 运行对话框
const showRunDialog = ref(false)

// 运行记录
const runs = ref([])
const runsLoading = ref(false)
const runsTotal = ref(0)
const runsPage = ref(1)
const runsPageSize = ref(10)

const loadRecentRuns = async () => {
  runsLoading.value = true
  try {
    const res = await listRuns({
      spider_id: spiderId,
      limit: runsPageSize.value,
      skip: (runsPage.value - 1) * runsPageSize.value
    })
    runs.value = res.items || []
    runsTotal.value = res.total || 0
  } catch (error) {
    notifyError(error, '加载运行记录失败')
  } finally {
    runsLoading.value = false
  }
}

const goTaskDetail = (row) => {
  router.push(`/tasks/${row.id}`)
}

const handleRetryRun = async (row) => {
  try {
    const res = await retryTask(row.id)
    ElMessage.success(`重试已提交: 新任务 #${res.task_id}`)
    loadRecentRuns()
  } catch (error) {
    notifyError(error, '重试失败')
  }
}

watch(activeTab, (tab) => {
  if (tab === 'runs') loadRecentRuns()
})

// 项目当前版本（代码只读）
const loadProject = async () => {
  if (!spider.value?.project_id) return
  projectLoading.value = true
  try {
    project.value = await getProject(spider.value.project_id)
    currentRevision.value = null
    if (project.value?.current_revision_id) {
      try {
        currentRevision.value = await getRevision(
          project.value.id, project.value.current_revision_id, { silent: true }
        )
      } catch (e) {
        currentRevision.value = null
      }
    }
  } catch (error) {
    notifyError(error, '加载项目信息失败')
  } finally {
    projectLoading.value = false
  }
}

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

const loadSpider = async () => {
  loading.value = true
  try {
    spider.value = await getSpider(spiderId)
    fillSettingsForm(spider.value)
    await loadProject()
  } catch (error) {
    notifyError(error, '加载爬虫信息失败')
  } finally {
    loading.value = false
  }
}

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
    spider.value = await updateSpider(spiderId, payload)
    fillSettingsForm(spider.value)
    ElMessage.success('设置已保存')
  } catch (error) {
    notifyError(error, '保存失败')
  } finally {
    savingSettings.value = false
  }
}

const goProject = () => {
  const pid = spider.value?.project_id || project.value?.id
  if (pid) router.push({ path: `/projects/${pid}`, query: { tab: 'code' } })
}

const handleRun = () => {
  const sp = spider.value
  if (!sp) return
  if (sp.missing) {
    ElMessage.warning('爬虫在当前版本中已不存在：请先到项目工作台发现并发布包含该爬虫的版本')
    return
  }
  if (sp.enabled === false || sp.status === 'disabled') {
    ElMessage.warning('爬虫已禁用：请先在「设置」页签启用')
    return
  }
  showRunDialog.value = true
}

const onRunStarted = async (res) => {
  await loadSpider()
  if (res?.id) {
    router.push(`/tasks/${res.id}`)
  }
}

const handleDelete = async () => {
  try {
    await ElMessageBox.confirm(`确定要删除爬虫 "${spider.value?.name}" 吗？此操作不可恢复。`, '警告', {
      type: 'warning'
    })
    await deleteSpider(spiderId)
    ElMessage.success('删除成功')
    router.push('/spiders')
  } catch (error) {
    if (error !== 'cancel') {
      notifyError(error, '删除失败')
    }
  }
}

onMounted(() => {
  loadSpider()
})
</script>

<style scoped>
.spider-detail {
  padding: 20px;
}

.top-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 16px 20px;
  background: var(--cp-card-bg, #fff);
  border-radius: 8px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.06);
}

.top-bar-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.spider-title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--cp-text-primary, #303133);
}

.top-bar-right {
  display: flex;
  gap: 10px;
}

.top-alert {
  margin-top: 12px;
}

.alert-body {
  font-size: 13px;
  line-height: 1.7;
  margin-top: 4px;
}

.code-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.code-info {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.toolbar-title {
  font-size: 14px;
  font-weight: 600;
}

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

.deploy-node-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 2px 0;
}

.node-label {
  font-weight: 500;
  color: var(--cp-text-primary, #303133);
}

.node-host {
  color: var(--cp-text-secondary, #909399);
  font-size: 12px;
}
</style>
