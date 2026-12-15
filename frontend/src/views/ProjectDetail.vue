<template>
  <div class="project-detail">
    <el-page-header @back="$router.back()" :title="'返回'">
      <template #content>
        <span class="page-title">{{ project?.name || '项目工作台' }}</span>
        <el-tag v-if="project" size="small" :type="project.source_type === 'git' ? 'primary' : 'info'" effect="plain" class="title-tag">
          {{ sourceLabel(project.source_type) }}
        </el-tag>
        <el-tag v-if="currentRevisionSummary" size="small" type="success" effect="plain" class="title-tag">
          当前版本 #{{ currentRevisionSummary.seq }} · {{ shortDigest(currentRevisionSummary) }}
        </el-tag>
      </template>
      <template #extra>
        <el-button :icon="Refresh" :loading="projectLoading" @click="reloadAll">刷新</el-button>
      </template>
    </el-page-header>

    <!-- 项目不存在 / 已删除：给出明确的空状态，不再渲染空白页签（也不再让各页签继续请求、重复报错） -->
    <el-result v-if="notFound" icon="warning" title="项目不存在或已删除" class="not-found">
      <template #extra>
        <el-button type="primary" @click="$router.push('/projects')">返回项目列表</el-button>
      </template>
    </el-result>

    <el-tabs v-else v-model="activeTab" class="workspace-tabs">
      <el-tab-pane label="代码" name="code">
        <ProjectCodeTab
          :project-id="projectId"
          :project="project"
          :current-revision-id="currentRevisionId"
          :current-revision-summary="currentRevisionSummary"
          :published-info="publishedInfo"
          :syncing="syncing"
          :sync-job="syncJob"
          @upload="uploadVisible = true"
          @sync="startSync"
          @open-jobs="gitSyncRef?.openJobs()"
          @go-settings="activeTab = 'settings'"
        />
      </el-tab-pane>

      <el-tab-pane label="版本" name="revisions">
        <ProjectRevisionsTab
          ref="revisionsTabRef"
          :project-id="projectId"
          :project="project"
          :current-revision-summary="currentRevisionSummary"
          :published-info="publishedInfo"
          :syncing="syncing"
          @upload="uploadVisible = true"
          @sync="startSync"
          @loaded="onRevisionsLoaded"
          @published="reloadWorkspace"
        />
      </el-tab-pane>

      <el-tab-pane label="爬虫" name="spiders">
        <ProjectSpidersTab
          ref="spidersTabRef"
          :project-id="projectId"
          :project="project"
          @discovered="onDiscovered"
        />
      </el-tab-pane>

      <el-tab-pane label="设置" name="settings">
        <ProjectSettingsTab
          ref="settingsTabRef"
          :project-id="projectId"
          :project="project"
          :loading="projectLoading"
          @saved="(p) => (project = p)"
        />
      </el-tab-pane>
    </el-tabs>

    <!-- 上传新版本 -->
    <RevisionUploadDialog v-model="uploadVisible" :project-id="projectId" @uploaded="onUploaded" />

    <!-- Git 同步作业 / 作业记录 -->
    <ProjectGitSync
      ref="gitSyncRef"
      v-model:syncing="syncing"
      v-model:job="syncJob"
      :project-id="projectId"
      :project="project"
      @finished="reloadWorkspace"
    />
  </div>
</template>

<script setup>
// 项目工作台：只负责项目加载、当前版本摘要、页签切换与 ?tab= 深链；
// 各页签内容见 components/project/*，组件间通过 props / 事件 / 暴露的 load 方法协作
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import { getProject } from '@/api/project'
import { getRevision } from '@/api/revision'
import ProjectCodeTab from '@/components/project/ProjectCodeTab.vue'
import ProjectRevisionsTab from '@/components/project/ProjectRevisionsTab.vue'
import ProjectSpidersTab from '@/components/project/ProjectSpidersTab.vue'
import ProjectSettingsTab from '@/components/project/ProjectSettingsTab.vue'
import RevisionUploadDialog from '@/components/project/RevisionUploadDialog.vue'
import ProjectGitSync from '@/components/project/ProjectGitSync.vue'
import { sourceLabel, shortDigest } from '@/components/project/projectHelpers'

const route = useRoute()
const projectId = route.params.id

const validTabs = ['code', 'revisions', 'spiders', 'settings']
const activeTab = ref(validTabs.includes(route.query.tab) ? route.query.tab : 'code')

const revisionsTabRef = ref(null)
const spidersTabRef = ref(null)
const settingsTabRef = ref(null)
const gitSyncRef = ref(null)

const project = ref(null)
const projectLoading = ref(false)
// 项目不存在（404，含已删除的项目）
const notFound = ref(false)
const uploadVisible = ref(false)
const syncing = ref(false)
const syncJob = ref(null)

// ==================== 项目 / 当前版本 ====================
const currentRevisionId = computed(() => project.value?.current_revision_id ?? null)
const currentRevisionDetail = ref(null)
// 版本页当前页的列表（当前版本详情未加载到时作为摘要回退）
const revisions = ref([])
const revById = computed(() => {
  const map = {}
  for (const r of revisions.value) map[Number(r.id)] = r
  return map
})
const currentRevisionSummary = computed(() => {
  if (!currentRevisionId.value) return null
  if (currentRevisionDetail.value && Number(currentRevisionDetail.value.id) === Number(currentRevisionId.value)) {
    return currentRevisionDetail.value
  }
  return revById.value[Number(currentRevisionId.value)] || null
})
const publishedInfo = computed(() => {
  const detail = currentRevisionDetail.value
  const events = Array.isArray(detail?.events) ? detail.events : []
  const ev = events.find((e) => e.action === 'publish' || e.action === 'rollback') || events[0]
  if (ev) {
    return {
      actor: ev.actor || '-',
      time: ev.created_at,
      action: ev.action
    }
  }
  const summary = currentRevisionSummary.value
  return {
    actor: summary?.created_by ? `#${summary.created_by}` : '-',
    time: summary?.created_at,
    action: ''
  }
})

const loadCurrentRevision = async () => {
  const rid = currentRevisionId.value
  if (!rid) {
    currentRevisionDetail.value = null
    return
  }
  try {
    currentRevisionDetail.value = await getRevision(projectId, rid)
  } catch {
    currentRevisionDetail.value = null
  }
}

const loadProject = async () => {
  projectLoading.value = true
  try {
    project.value = await getProject(projectId, { silent: true })
    notFound.value = false
    await loadCurrentRevision()
  } catch (error) {
    if (error?.response?.status === 404) {
      notFound.value = true
      project.value = null
      return
    }
    notifyError(error, '加载项目信息失败')
  } finally {
    projectLoading.value = false
  }
}

// 版本列表返回的 current_revision_id 与项目不一致（别处发布 / 回滚过）时，同步并刷新当前版本详情
const onRevisionsLoaded = async ({ items, currentRevisionId: rid }) => {
  revisions.value = items
  if (rid !== undefined && project.value) {
    const changed = Number(project.value.current_revision_id || 0) !== Number(rid || 0)
    project.value.current_revision_id = rid
    if (changed) await loadCurrentRevision()
  }
}

const loadRevisions = () => revisionsTabRef.value?.load()
const loadSpiders = () => spidersTabRef.value?.load()
const loadCredentials = () => settingsTabRef.value?.loadCredentials()

// 发布 / 回滚、Git 同步结束后：项目、版本、爬虫一起刷新
const reloadWorkspace = () => Promise.all([loadProject(), loadRevisions(), loadSpiders()])
const onDiscovered = () => Promise.all([loadProject(), loadRevisions()])
const startSync = () => gitSyncRef.value?.sync()

const onUploaded = async () => {
  await Promise.all([loadProject(), loadRevisions()])
  activeTab.value = 'revisions'
}

// ==================== Tab 切换 / 刷新 ====================
watch(activeTab, (tab) => {
  if (tab === 'revisions') loadRevisions()
  else if (tab === 'spiders') loadSpiders()
  else if (tab === 'settings') loadCredentials()
  else if (tab === 'code') {
    if (currentRevisionId.value) loadCurrentRevision()
  }
})

const reloadAll = async () => {
  await loadProject()
  if (notFound.value) return
  await Promise.all([loadRevisions(), loadSpiders()])
  if (activeTab.value === 'settings') loadCredentials()
}

onMounted(reloadAll)
</script>

<style scoped>
.project-detail {
  padding: 4px 0;
}
.page-title {
  font-size: 18px;
  font-weight: 600;
}
.title-tag {
  margin-left: 8px;
}
.workspace-tabs {
  margin-top: 8px;
}
</style>
