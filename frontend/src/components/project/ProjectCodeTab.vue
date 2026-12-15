<template>
  <div class="project-code-tab">
    <el-alert
      v-if="project && !currentRevisionId"
      type="info"
      :closable="false"
      show-icon
      class="mb-12"
      title="还没有当前版本"
    >
      <template #default>
        <div class="guide-body">
          <template v-if="project.source_type === 'git'">
            先在「设置」中配置 Git 仓库地址、分支与凭据，然后点击「从 Git 同步」生成版本，并在「版本」页发布为当前版本。
          </template>
          <template v-else>
            上传包含 <code>crawlo.cfg</code> 的代码包（≤ 100 MB）生成第一个版本，然后在「版本」页发布为当前版本。
            也可以先在「设置」中把代码源切换为 Git。
          </template>
        </div>
        <div class="guide-actions">
          <el-button v-can="{ perm: 'code:write', team: project.team_id }" type="primary" size="small" @click="emit('upload')">上传新版本</el-button>
          <el-button v-if="project.source_type === 'git'" v-can="{ perm: 'code:write', team: project.team_id }" size="small" :loading="syncing" @click="emit('sync')">从 Git 同步</el-button>
          <el-button size="small" @click="emit('go-settings')">前往设置</el-button>
        </div>
      </template>
    </el-alert>

    <template v-if="currentRevisionId">
      <el-card shadow="never" class="section-card">
        <template #header>
          <div class="card-head">
            <span>当前版本摘要</span>
            <div class="card-actions">
              <el-button
                v-if="project?.source_type === 'git'"
                v-can="{ perm: 'code:write', team: project?.team_id }"
                size="small"
                :loading="syncing"
                @click="emit('sync')"
              >
                <el-icon><Refresh /></el-icon>从 Git 同步
              </el-button>
              <el-button
                v-can="{ perm: 'code:write', team: project?.team_id }"
                size="small"
                type="primary"
                @click="emit('upload')"
              >
                <el-icon><Upload /></el-icon>上传新版本
              </el-button>
            </div>
          </div>
        </template>
        <el-descriptions :column="3" border size="small">
          <el-descriptions-item label="版本">#{{ currentRevisionSummary?.seq }}（ID {{ currentRevisionId }}）</el-descriptions-item>
          <el-descriptions-item label="摘要">
            <span class="mono">{{ shortDigest(currentRevisionSummary) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="来源">
            <el-tag size="small" :type="currentRevisionSummary?.source === 'git' ? 'primary' : 'info'">
              {{ sourceLabel(currentRevisionSummary?.source) }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="Git 提交">
            <span class="mono">{{ shortCommit(currentRevisionSummary?.git_commit) }}</span>
          </el-descriptions-item>
          <el-descriptions-item label="发布时间">{{ formatDateTime(publishedInfo.time) }}</el-descriptions-item>
          <el-descriptions-item label="发布人">{{ publishedInfo.actor }}</el-descriptions-item>
          <el-descriptions-item label="消息" :span="3">{{ currentRevisionSummary?.message || '-' }}</el-descriptions-item>
          <el-descriptions-item label="爬虫数">{{ spiderCountOf(currentRevisionSummary) }}</el-descriptions-item>
          <el-descriptions-item label="代码源" :span="2">
            <span v-if="project?.source_type === 'git'">{{ project?.git_url }}（{{ project?.git_ref || 'main' }}）</span>
            <span v-else>上传代码包</span>
          </el-descriptions-item>
        </el-descriptions>
        <div v-if="project?.source_type === 'git'" class="sync-job-tip">
          <el-button link type="primary" size="small" @click="emit('open-jobs')">查看同步作业记录</el-button>
          <span v-if="syncJob" class="job-inline">
            最近作业 #{{ syncJob.id }}：
            <el-tag size="small" :type="jobStatusMeta(syncJob.status).type">{{ jobStatusMeta(syncJob.status).label }}</el-tag>
            <span class="job-msg">{{ syncJob.message || '' }}</span>
          </span>
        </div>
      </el-card>

      <RevisionFileBrowser
        :key="`cur-${projectId}-${currentRevisionId}`"
        :project-id="projectId"
        :revision-id="currentRevisionId"
        height="560px"
      />
    </template>
  </div>
</template>

<script setup>
// 项目工作台「代码」页签：当前版本摘要 + 只读文件浏览（纯展示，操作通过事件交给父组件）
import { Refresh, Upload } from '@element-plus/icons-vue'
import { formatDateTime } from '@/utils/common'
import RevisionFileBrowser from '@/components/RevisionFileBrowser.vue'
import { sourceLabel, shortDigest, shortCommit, spiderCountOf, jobStatusMeta } from './projectHelpers'

defineProps({
  projectId: { type: [String, Number], required: true },
  project: { type: Object, default: null },
  currentRevisionId: { type: [String, Number], default: null },
  currentRevisionSummary: { type: Object, default: null },
  publishedInfo: { type: Object, required: true },
  syncing: { type: Boolean, default: false },
  syncJob: { type: Object, default: null }
})

const emit = defineEmits(['upload', 'sync', 'go-settings', 'open-jobs'])
</script>

<style scoped>
.mb-12 {
  margin-bottom: 12px;
}
.mono {
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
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
.card-actions {
  display: flex;
  gap: 8px;
}
.guide-body {
  font-size: 13px;
  line-height: 1.7;
}
.guide-body code {
  background: var(--cp-page-bg, #f5f7fa);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}
.guide-actions {
  margin-top: 10px;
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.sync-job-tip {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 12px;
}
.job-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--cp-text-secondary, #909399);
}
.job-msg {
  color: var(--cp-text-secondary, #909399);
  font-size: 12px;
}
</style>
