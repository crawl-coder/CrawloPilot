<template>
  <div class="project-revisions-tab">
    <div class="tab-toolbar">
      <div class="toolbar-left">
        <el-button :icon="Refresh" :loading="revisionsLoading" @click="loadRevisions">刷新</el-button>
        <el-button v-can="{ perm: 'code:write', team: project?.team_id }" type="primary" @click="emit('upload')">
          <el-icon><Upload /></el-icon>上传新版本
        </el-button>
        <el-button
          v-if="project?.source_type === 'git'"
          v-can="{ perm: 'code:write', team: project?.team_id }"
          :loading="syncing"
          @click="emit('sync')"
        >
          从 Git 同步
        </el-button>
      </div>
      <span class="toolbar-hint">发布 / 回滚会同步爬虫列表；旧版本发布即回滚</span>
    </div>

    <el-card shadow="never">
      <el-table :data="revisions" v-loading="revisionsLoading" border size="small" empty-text="暂无版本，请上传或从 Git 同步">
        <el-table-column label="版本" width="140">
          <template #default="{ row }">
            <div class="rev-cell">
              <span class="rev-seq">#{{ row.seq }}</span>
              <el-tag v-if="row.is_current" size="small" type="success" effect="dark">当前</el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="摘要" width="130">
          <template #default="{ row }">
            <span class="mono" :title="row.digest_full">{{ shortDigest(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="来源" width="80">
          <template #default="{ row }">
            <el-tag size="small" :type="row.source === 'git' ? 'primary' : 'info'">{{ sourceLabel(row.source) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="Git 提交" width="110">
          <template #default="{ row }">
            <span class="mono">{{ shortCommit(row.git_commit) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="消息" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ row.message || '-' }}</template>
        </el-table-column>
        <el-table-column label="爬虫数" width="80" align="center">
          <template #default="{ row }">{{ spiderCountOf(row) }}</template>
        </el-table-column>
        <el-table-column label="创建时间" width="165">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="创建者 / 发布人" width="140">
          <template #default="{ row }">{{ creatorText(row) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="310" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="!row.is_current && can('project:write') && row.status === 'ready'"
              size="small"
              type="primary"
              @click="handlePublish(row)"
            >
              {{ isOldRevision(row) ? '回滚到此版本' : '发布' }}
            </el-button>
            <el-tooltip v-else-if="!row.is_current && row.status !== 'ready'" :content="`版本状态为 ${row.status}，无法发布`">
              <el-button size="small" disabled>发布</el-button>
            </el-tooltip>
            <el-button size="small" @click="openRevisionFiles(row)">查看文件</el-button>
            <el-button size="small" @click="openRevisionDiscovery(row)">发现结果</el-button>
            <el-button size="small" @click="openRevisionEvents(row)">事件</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination
        v-if="revisionsTotal > revisionsPageSize"
        v-model:current-page="revisionsPage"
        :page-size="revisionsPageSize"
        :total="revisionsTotal"
        layout="total, prev, pager, next"
        style="margin-top: 12px; justify-content: flex-end"
        @current-change="loadRevisions"
      />
    </el-card>

    <!-- 查看版本文件 -->
    <el-dialog v-model="revisionFilesVisible" :title="`版本 #${revisionFilesRev?.seq || ''} 文件（只读）`" width="88%" top="5vh">
      <RevisionFileBrowser
        v-if="revisionFilesVisible && revisionFilesRev"
        :key="`rev-${revisionFilesRev.id}`"
        :project-id="projectId"
        :revision-id="revisionFilesRev.id"
        height="65vh"
      />
    </el-dialog>

    <!-- 版本发现结果 -->
    <el-dialog v-model="revisionDiscoverVisible" :title="`版本 #${revisionDiscoverRev?.seq || ''} 发现结果`" width="780px">
      <template v-if="revisionDiscoverRev">
        <div class="modal-summary">
          <el-tag size="small" type="info">版本 #{{ revisionDiscoverRev.seq }}</el-tag>
          <el-tag size="small">摘要 {{ shortDigest(revisionDiscoverRev) }}</el-tag>
          <el-tag size="small" :type="revisionDiscoverRev.is_current ? 'success' : 'info'">
            {{ revisionDiscoverRev.is_current ? '当前版本' : '非当前版本' }}
          </el-tag>
          <el-tag size="small">爬虫 {{ (revisionDiscoverRev.spiders || []).length }} 个</el-tag>
        </div>
        <el-alert v-if="discoveryWarnings(revisionDiscoverRev).length" type="warning" :closable="false" style="margin-bottom: 8px">
          <template #title>警告</template>
          <div v-for="(w, i) in discoveryWarnings(revisionDiscoverRev)" :key="i" class="list-line">{{ w }}</div>
        </el-alert>
        <el-alert v-if="discoveryErrors(revisionDiscoverRev).length" type="error" :closable="false" style="margin-bottom: 8px">
          <template #title>错误</template>
          <div v-for="(e, i) in discoveryErrors(revisionDiscoverRev)" :key="i" class="list-line">{{ e }}</div>
        </el-alert>
        <DiscoveredSpidersTable :spiders="revisionDiscoverRev.spiders || []" empty-text="该版本未发现爬虫" />
      </template>
    </el-dialog>

    <!-- 版本事件记录 -->
    <el-dialog v-model="eventsVisible" :title="`版本 #${eventsRev?.seq || ''} 事件记录`" width="680px">
      <el-table :data="revisionEvents" size="small" border empty-text="暂无事件">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column label="动作" width="110">
          <template #default="{ row }">
            <el-tag size="small" :type="eventActionMeta(row.action).type">{{ eventActionMeta(row.action).label }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作人" width="120">
          <template #default="{ row }">{{ row.actor || '-' }}</template>
        </el-table-column>
        <el-table-column label="从版本" width="100">
          <template #default="{ row }">{{ revisionRefLabel(row.from_revision_id, revisions) }}</template>
        </el-table-column>
        <el-table-column label="到版本" width="100">
          <template #default="{ row }">{{ revisionRefLabel(row.to_revision_id, revisions) }}</template>
        </el-table-column>
        <el-table-column label="时间" width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>

<script setup>
// 项目工作台「版本」页签：版本列表（分页）、发布 / 回滚、版本文件 / 发现结果 / 事件对话框。
// 列表加载后通过 loaded 事件把本页版本与 current_revision_id 交给父组件（当前版本摘要的回退数据）
import { ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Upload } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import { listRevisions, getRevision, getRevisionEvents, publishRevision } from '@/api/revision'
import { formatDateTime } from '@/utils/common'
import RevisionFileBrowser from '@/components/RevisionFileBrowser.vue'
import DiscoveredSpidersTable from './DiscoveredSpidersTable.vue'
import { sourceLabel, shortDigest, shortCommit, spiderCountOf, revisionRefLabel, useProjectCan } from './projectHelpers'

const props = defineProps({
  projectId: { type: [String, Number], required: true },
  project: { type: Object, default: null },
  currentRevisionSummary: { type: Object, default: null },
  publishedInfo: { type: Object, required: true },
  syncing: { type: Boolean, default: false }
})

const emit = defineEmits(['upload', 'sync', 'loaded', 'published'])

const { can } = useProjectCan(() => props.project)

// ==================== 列表 ====================
const revisions = ref([])
const revisionsTotal = ref(0)
const revisionsPage = ref(1)
const revisionsPageSize = ref(10)
const revisionsLoading = ref(false)

const loadRevisions = async () => {
  revisionsLoading.value = true
  try {
    const res = await listRevisions(props.projectId, {
      skip: (revisionsPage.value - 1) * revisionsPageSize.value,
      limit: revisionsPageSize.value
    })
    revisions.value = res.items || []
    revisionsTotal.value = res.total || 0
    emit('loaded', { items: revisions.value, currentRevisionId: res.current_revision_id })
  } catch (error) {
    notifyError(error, '加载版本列表失败')
  } finally {
    revisionsLoading.value = false
  }
}

const creatorText = (row) => {
  const info = props.publishedInfo
  if (row.is_current && info?.actor && info.actor !== '-') {
    return info.actor
  }
  if (row.created_by) return `#${row.created_by}`
  if (row.is_current && info?.actor) return info.actor
  return '-'
}

const isOldRevision = (row) => {
  const cur = props.currentRevisionSummary
  if (cur) return Number(row.seq) < Number(cur.seq)
  return false
}

const handlePublish = async (row) => {
  const rollback = isOldRevision(row)
  try {
    await ElMessageBox.confirm(
      rollback
        ? `回滚到该版本？项目当前版本将切换到 #${row.seq}（${shortDigest(row)}），并同步爬虫列表。`
        : `发布版本 #${row.seq}（${shortDigest(row)}）为当前版本？将同步爬虫列表。`,
      rollback ? '回滚到该版本' : '发布版本',
      { type: 'warning', confirmButtonText: rollback ? '回滚到该版本' : '发布' }
    )
  } catch {
    return
  }
  try {
    const res = await publishRevision(props.projectId, row.id, rollback ? 'rollback' : 'publish')
    const extra = []
    if (res?.missing?.length) extra.push(`缺失爬虫 ${res.missing.length} 个`)
    if (res?.disabled_schedules?.length) extra.push(`停用调度 ${res.disabled_schedules.length} 条`)
    ElMessage.success(`${res?.message || (rollback ? '回滚成功' : '发布成功')}${extra.length ? '（' + extra.join('，') + '）' : ''}`)
    // 父组件刷新项目、版本与爬虫列表
    emit('published')
  } catch (error) {
    notifyError(error, '发布失败')
  }
}

// ==================== 版本文件 ====================
const revisionFilesVisible = ref(false)
const revisionFilesRev = ref(null)
const openRevisionFiles = (row) => {
  revisionFilesRev.value = row
  revisionFilesVisible.value = true
}

// ==================== 版本发现结果 ====================
const revisionDiscoverVisible = ref(false)
const revisionDiscoverRev = ref(null)
const discoveryWarnings = (rev) => {
  const c = rev?.check_result || {}
  return Array.isArray(c.warnings) ? [...c.warnings] : []
}
const discoveryErrors = (rev) => {
  const c = rev?.check_result || {}
  return Array.isArray(c.errors) ? c.errors : []
}
const openRevisionDiscovery = async (row) => {
  try {
    const detail = await getRevision(props.projectId, row.id)
    revisionDiscoverRev.value = detail
    revisionDiscoverVisible.value = true
  } catch (error) {
    notifyError(error, '加载发现结果失败')
  }
}

// ==================== 版本事件 ====================
const eventsVisible = ref(false)
const eventsRev = ref(null)
const revisionEvents = ref([])
const eventActionMeta = (action) => ({
  publish: { label: '发布', type: 'success' },
  rollback: { label: '回滚', type: 'warning' },
  upload: { label: '上传', type: 'info' },
  sync: { label: '同步', type: 'primary' }
}[action] || { label: action || '-', type: 'info' })
const openRevisionEvents = async (row) => {
  eventsRev.value = row
  eventsVisible.value = true
  revisionEvents.value = []
  try {
    const res = await getRevisionEvents(props.projectId, row.id)
    revisionEvents.value = res.items || []
  } catch (error) {
    notifyError(error, '加载事件记录失败')
  }
}

defineExpose({ load: loadRevisions })
</script>

<style scoped>
.mono {
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
}
.tab-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.toolbar-left {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.toolbar-hint {
  font-size: 12px;
  color: var(--cp-text-secondary, #909399);
}
.rev-cell {
  display: flex;
  align-items: center;
  gap: 6px;
}
.rev-seq {
  font-weight: 600;
}
.modal-summary {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.list-line {
  font-size: 12px;
  line-height: 1.7;
}
</style>
