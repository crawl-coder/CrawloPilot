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

    <el-tabs v-model="activeTab" class="workspace-tabs">
      <!-- ==================== 代码 ==================== -->
      <el-tab-pane label="代码" name="code">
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
              <el-button v-can="{ perm: 'code:write', team: project.team_id }" type="primary" size="small" @click="openUpload">上传新版本</el-button>
              <el-button v-if="project.source_type === 'git'" v-can="{ perm: 'code:write', team: project.team_id }" size="small" :loading="syncing" @click="handleSync">从 Git 同步</el-button>
              <el-button size="small" @click="activeTab = 'settings'">前往设置</el-button>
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
                    @click="handleSync"
                  >
                    <el-icon><Refresh /></el-icon>从 Git 同步
                  </el-button>
                  <el-button
                    v-can="{ perm: 'code:write', team: project?.team_id }"
                    size="small"
                    type="primary"
                    @click="openUpload"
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
              <el-button link type="primary" size="small" @click="openJobs">查看同步作业记录</el-button>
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
      </el-tab-pane>

      <!-- ==================== 版本 ==================== -->
      <el-tab-pane label="版本" name="revisions">
        <div class="tab-toolbar">
          <div class="toolbar-left">
            <el-button :icon="Refresh" :loading="revisionsLoading" @click="loadRevisions">刷新</el-button>
            <el-button v-can="{ perm: 'code:write', team: project?.team_id }" type="primary" @click="openUpload">
              <el-icon><Upload /></el-icon>上传新版本
            </el-button>
            <el-button
              v-if="project?.source_type === 'git'"
              v-can="{ perm: 'code:write', team: project?.team_id }"
              :loading="syncing"
              @click="handleSync"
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
      </el-tab-pane>

      <!-- ==================== 爬虫 ==================== -->
      <el-tab-pane label="爬虫" name="spiders">
        <div class="tab-toolbar">
          <div class="toolbar-left">
            <el-button :icon="Refresh" :loading="spidersLoading" @click="loadSpiders">刷新</el-button>
            <el-button
              v-can="{ perm: 'code:write', team: project?.team_id }"
              :loading="discovering"
              @click="handleDiscover"
            >
              立即发现
            </el-button>
            <el-button
              v-can="{ perm: 'spider:create', team: project?.team_id }"
              type="primary"
              @click="spiderDialogVisible = true"
            >
              <el-icon><Plus /></el-icon>登记爬虫
            </el-button>
          </div>
          <span class="toolbar-hint">爬虫由当前版本的静态发现产生；手工登记只需名称</span>
        </div>

        <el-card shadow="never">
          <el-table :data="spiders" v-loading="spidersLoading" border size="small" empty-text="暂无爬虫，点击「立即发现」扫描当前版本">
            <el-table-column label="名称" min-width="160">
              <template #default="{ row }">
                <el-link type="primary" @click="$router.push(`/spiders/${row.id}`)">{{ row.name }}</el-link>
                <div v-if="row.module" class="sub-line mono">{{ row.module }}{{ row.class_name ? '.' + row.class_name : '' }}</div>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="170">
              <template #default="{ row }">
                <el-tag v-if="row.missing" size="small" type="danger">版本中已不存在</el-tag>
                <el-tag v-else-if="row.enabled === false || row.status === 'disabled'" size="small" type="warning">已禁用</el-tag>
                <el-tag v-else size="small" type="success">启用</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="最近运行" width="180">
              <template #default="{ row }">
                <template v-if="row.last_run_at">
                  <div>{{ formatDateTime(row.last_run_at) }}</div>
                  <el-tag size="small" :type="row.last_run_status === 'success' ? 'success' : 'danger'">
                    {{ row.last_run_status || '-' }}
                  </el-tag>
                </template>
                <span v-else class="muted">未运行</span>
              </template>
            </el-table-column>
            <el-table-column label="启用" width="80" align="center">
              <template #default="{ row }">
                <el-switch
                  :model-value="row.enabled !== false"
                  :disabled="!can('spider:write') || row.missing"
                  :loading="togglingSpiderId === row.id"
                  @change="(val) => toggleSpiderEnabled(row, val)"
                />
              </template>
            </el-table-column>
            <el-table-column label="操作" width="190" fixed="right">
              <template #default="{ row }">
                <el-button size="small" @click="$router.push(`/spiders/${row.id}`)">详情</el-button>
                <el-tooltip
                  :disabled="spiderRunnable(row)"
                  :content="row.missing ? '爬虫在当前版本中已不存在，请先发现 / 发布包含它的版本' : '爬虫已禁用，请先启用'"
                >
                  <span>
                    <el-button
                      v-can="{ perm: 'task:run', team: project?.team_id }"
                      size="small"
                      type="success"
                      :disabled="!spiderRunnable(row)"
                      @click="openRun(row)"
                    >
                      运行
                    </el-button>
                  </span>
                </el-tooltip>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-tab-pane>

      <!-- ==================== 设置 ==================== -->
      <el-tab-pane label="设置" name="settings">
        <el-form :model="settingsForm" label-width="150px" class="settings-form" v-loading="projectLoading">
          <el-card shadow="never" class="section-card">
            <template #header><span>基本信息</span></template>
            <el-form-item label="项目名称" required>
              <el-input v-model="settingsForm.name" maxlength="128" :disabled="!can('project:write')" />
            </el-form-item>
            <el-form-item label="所属团队">
              <span>{{ teamName(project?.team_id) }}（创建后不可变更）</span>
            </el-form-item>
            <el-form-item label="描述">
              <el-input v-model="settingsForm.description" type="textarea" :rows="2" :disabled="!can('project:write')" />
            </el-form-item>
            <el-form-item label="状态">
              <el-tag :type="project?.status === 'active' ? 'success' : 'info'">{{ project?.status }}</el-tag>
            </el-form-item>
          </el-card>

          <el-card shadow="never" class="section-card">
            <template #header><span>代码源设置</span></template>
            <el-form-item label="代码源类型">
              <el-radio-group v-model="settingsForm.source_type" :disabled="!can('project:write')">
                <el-radio value="git">Git 仓库</el-radio>
                <el-radio value="upload">上传代码包</el-radio>
              </el-radio-group>
            </el-form-item>

            <template v-if="settingsForm.source_type === 'git'">
              <el-form-item label="Git 仓库地址" required>
                <el-input
                  v-model="settingsForm.git_url"
                  placeholder="https://github.com/user/repo.git 或 git@github.com:user/repo.git"
                  :disabled="!can('project:write')"
                />
                <div class="form-tip">支持 HTTP(S) 与 SSH（git@host:path）地址；bare 镜像同步，不保留本地工作区。</div>
              </el-form-item>
              <el-form-item label="分支 / Tag / Commit">
                <el-input v-model="settingsForm.git_ref" placeholder="默认 main" :disabled="!can('project:write')" />
              </el-form-item>
              <el-form-item label="Git 凭据">
                <el-select
                  v-model="settingsForm.git_credential_id"
                  clearable
                  filterable
                  placeholder="不选 = 匿名（公开仓库）"
                  style="width: 100%"
                  :disabled="!can('project:write')"
                  :loading="credentialsLoading"
                >
                  <el-option
                    v-for="c in availableCredentials"
                    :key="c.id"
                    :value="c.id"
                    :label="credentialOptionLabel(c)"
                  >
                    <div class="cred-option">
                      <span>{{ c.name }}</span>
                      <span class="muted">{{ scopeLabel(c.scope) }}{{ c.host ? ' · ' + c.host : '' }}{{ c.auth_type === 'ssh' ? ' · SSH' : ' · Token' }}</span>
                    </div>
                  </el-option>
                </el-select>
                <div class="form-tip">
                  只列出可用于本项目的启用凭据（团队凭据需同团队、host 需与仓库主机一致；未绑定 host 的凭据仅管理员可用）。
                  在个人中心 / 团队页 / 凭据管理维护。
                </div>
              </el-form-item>
              <el-form-item label="crawlo.cfg 子目录">
                <el-input v-model="settingsForm.subdir" placeholder="留空 = 仓库根目录；如 src/project" :disabled="!can('project:write')" />
              </el-form-item>
              <el-form-item label="自动同步">
                <el-switch v-model="settingsForm.auto_sync" :disabled="!can('project:write')" />
                <span class="form-tip inline">开启后按调度自动同步 Git 仓库（由后台任务触发）</span>
              </el-form-item>
            </template>
            <template v-else>
              <el-alert type="info" :closable="false" show-icon
                        title="上传型：在「代码」页上传新版本代码包（.zip / .tar / .tar.gz / .tgz / .tar.bz2，≤ 100 MB，根目录必须包含 crawlo.cfg）。" />
            </template>
          </el-card>

          <el-card shadow="never" class="section-card">
            <template #header>
              <div class="card-head">
                <span>默认运行参数</span>
                <span class="toolbar-hint">四层合并：项目默认 → 爬虫默认 → 调度 → 单次运行（同键后者覆盖）</span>
              </div>
            </template>
            <el-form-item label="默认设置（-s）">
              <KeyValueTable
                v-model="settingsForm.default_settings"
                key-placeholder="如 LOG_LEVEL"
                value-placeholder="如 DEBUG"
                add-label="默认设置"
              />
              <div class="form-tip">键为 Crawlo 设置项（字母 / 数字 / 下划线）；本次运行留空的字段沿用默认。</div>
            </el-form-item>
            <el-form-item label="默认环境变量">
              <KeyValueTable
                v-model="settingsForm.default_env"
                key-placeholder="如 API_REGION"
                value-placeholder="值，或 secret:<名称>"
                add-label="环境变量"
              />
              <div class="form-tip">
                值可写 <code>secret:&lt;名称&gt;</code> 引用密钥（项目级优先，其次团队级）；密钥在任务领取时解析注入，运行详情中显示为 <code>******</code>。
              </div>
            </el-form-item>
          </el-card>

          <el-card shadow="never" class="section-card">
            <template #header>
              <div class="card-head">
                <span>默认运行环境（runtime）</span>
                <span class="toolbar-hint">项目级默认；爬虫可在自身设置中覆盖。修改代码不触发镜像构建</span>
              </div>
            </template>
            <RuntimeConfigForm v-model="settingsForm.runtime" :disabled="!can('project:write')" />
            <div class="form-tip">
              venv：按环境摘要缓存共享只读虚拟环境；Docker：官方 runner 镜像 + 依赖层镜像（<code>crawlopilot/env:&lt;env_key&gt;</code>），
              代码只读挂载、不进镜像。Crawlo 版本由平台统一钉住（<code>CRAWLO_DEFAULT_VERSION</code>），
              项目仅可在允许列表内覆盖；镜像（image）为高级选项，P4 仅保存不参与运行。
            </div>
          </el-card>

          <div class="settings-save" v-can="{ perm: 'project:write', team: project?.team_id }">
            <el-button type="primary" :loading="savingSettings" @click="handleSaveSettings">保存设置</el-button>
          </div>
        </el-form>

        <el-card shadow="never" class="section-card secret-card">
          <SecretManager v-if="project" :team-id="project.team_id" :project-id="Number(projectId)" />
        </el-card>
      </el-tab-pane>
    </el-tabs>

    <!-- 上传新版本对话框 -->
    <el-dialog v-model="uploadVisible" title="上传新版本" width="560px" :close-on-click-modal="false" @closed="resetUpload">
      <el-alert type="info" :closable="false" show-icon style="margin-bottom: 12px">
        <template #title>上传要求</template>
        <div class="dialog-tip">
          支持 .zip / .tar / .tar.gz / .tgz / .tar.bz2，大小上限 <strong>100 MB</strong>；
          压缩包根目录必须包含 <code>crawlo.cfg</code>（单层顶层目录会自动展开）。上传后生成不可变版本，需在「版本」页发布。
        </div>
      </el-alert>
      <el-upload
        drag
        action="#"
        :auto-upload="false"
        :limit="1"
        :file-list="uploadFileList"
        accept=".zip,.tar,.tar.gz,.tgz,.tar.bz2"
        :on-change="onUploadChange"
        :on-remove="onUploadRemove"
      >
        <el-icon class="el-icon--upload"><UploadFilled /></el-icon>
        <div class="el-upload__text">拖拽文件到此处或 <em>点击选择</em></div>
        <template #tip>
          <div class="el-upload__tip">仅支持 .zip / .tar / .tar.gz / .tgz / .tar.bz2，大小不超过 100MB</div>
        </template>
      </el-upload>
      <el-form label-width="80px" style="margin-top: 12px">
        <el-form-item label="版本说明">
          <el-input v-model="uploadMessage" placeholder="可选，如：修复价格解析" maxlength="512" />
        </el-form-item>
      </el-form>
      <el-progress v-if="uploading" :percentage="uploadProgress" :stroke-width="8" style="margin-top: 8px" />
      <template #footer>
        <el-button @click="uploadVisible = false">取消</el-button>
        <el-button type="primary" :loading="uploading" :disabled="!uploadFile" @click="submitUpload">上传</el-button>
      </template>
    </el-dialog>

    <!-- 同步作业对话框（轮询展示日志） -->
    <el-dialog v-model="jobDialogVisible" :title="`Git 同步作业${syncJob ? ' #' + syncJob.id : ''}`" width="640px">
      <template v-if="syncJob">
        <div class="job-head">
          <el-tag :type="jobStatusMeta(syncJob.status).type">{{ jobStatusMeta(syncJob.status).label }}</el-tag>
          <span class="job-msg">{{ syncJob.message || (syncJob.status === 'running' ? '同步中…' : '') }}</span>
        </div>
        <div v-if="syncJob.status === 'failed' || syncJob.status === 'pending' || syncJob.status === 'running'" class="job-progress">
          <el-progress v-if="syncJob.status === 'pending' || syncJob.status === 'running'" :percentage="syncProgress" :indeterminate="true" :duration="2" />
        </div>
        <pre class="job-log">{{ syncJob.log || '（暂无日志）' }}</pre>
      </template>
      <template #footer>
        <el-button @click="jobDialogVisible = false">{{ syncJob && (syncJob.status === 'pending' || syncJob.status === 'running') ? '后台继续（关闭）' : '关闭' }}</el-button>
      </template>
    </el-dialog>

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
        <el-table :data="revisionDiscoverRev.spiders || []" size="small" border empty-text="该版本未发现爬虫">
          <el-table-column prop="name" label="爬虫名称" min-width="140" />
          <el-table-column prop="class" label="类名" min-width="130">
            <template #default="{ row }">{{ row.class || row.class_name || '-' }}</template>
          </el-table-column>
          <el-table-column prop="module" label="模块" min-width="200" />
          <el-table-column label="域名" min-width="180">
            <template #default="{ row }">{{ (row.allowed_domains || []).join(', ') || '-' }}</template>
          </el-table-column>
        </el-table>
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
          <template #default="{ row }">{{ row.from_revision_id ? '#' + row.from_revision_id : '-' }}</template>
        </el-table-column>
        <el-table-column label="到版本" width="100">
          <template #default="{ row }">{{ row.to_revision_id ? '#' + row.to_revision_id : '-' }}</template>
        </el-table-column>
        <el-table-column label="时间" width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
      </el-table>
    </el-dialog>

    <!-- 项目爬虫发现结果 -->
    <el-dialog v-model="discoverVisible" title="发现结果" width="780px">
      <template v-if="discoverResult">
        <div class="modal-summary">
          <el-tag size="small" type="info">版本 #{{ discoverResult.seq }}</el-tag>
          <el-tag size="small">发现爬虫 {{ discoverResult.spiders_count }} 个</el-tag>
          <el-tag size="small" :type="discoverResult.synced ? 'success' : 'info'">
            {{ discoverResult.synced ? '已同步爬虫表' : '非当前版本，未同步爬虫表' }}
          </el-tag>
        </div>
        <div v-if="discoverResult.synced" class="sync-stats">
          <span>新增：{{ (discoverResult.created || []).join(', ') || '无' }}</span>
          <span>更新：{{ (discoverResult.updated || []).join(', ') || '无' }}</span>
          <span>缺失：{{ (discoverResult.missing || []).join(', ') || '无' }}</span>
        </div>
        <el-alert v-if="(discoverResult.warnings || []).length" type="warning" :closable="false" style="margin-bottom: 8px">
          <template #title>警告</template>
          <div v-for="(w, i) in discoverResult.warnings" :key="i" class="list-line">{{ w }}</div>
        </el-alert>
        <el-alert v-if="(discoverResult.errors || []).length" type="error" :closable="false" style="margin-bottom: 8px">
          <template #title>错误</template>
          <div v-for="(e, i) in discoverResult.errors" :key="i" class="list-line">{{ e }}</div>
        </el-alert>
        <el-alert v-if="(discoverResult.duplicates || []).length" type="warning" :closable="false" style="margin-bottom: 8px"
                  :title="`同名爬虫冲突：${discoverResult.duplicates.map(d => d.name).join(', ')}`" />
        <el-table :data="discoverResult.spiders || []" size="small" border empty-text="未发现爬虫">
          <el-table-column prop="name" label="爬虫名称" min-width="140" />
          <el-table-column prop="class" label="类名" min-width="130">
            <template #default="{ row }">{{ row.class || row.class_name || '-' }}</template>
          </el-table-column>
          <el-table-column prop="module" label="模块" min-width="200" />
          <el-table-column label="域名" min-width="180">
            <template #default="{ row }">{{ (row.allowed_domains || []).join(', ') || '-' }}</template>
          </el-table-column>
        </el-table>
      </template>
    </el-dialog>

    <!-- 同步作业记录 -->
    <el-dialog v-model="jobsVisible" title="同步作业记录" width="760px">
      <el-table :data="jobs" size="small" border empty-text="暂无作业记录">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="type" label="类型" width="90" />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="jobStatusMeta(row.status).type">{{ jobStatusMeta(row.status).label }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="message" label="消息" min-width="200" show-overflow-tooltip />
        <el-table-column label="创建时间" width="165">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-button size="small" @click="showJob(row)">查看日志</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>

    <!-- 运行爬虫 -->
    <RunDialog v-model="runDialogVisible" :spider="runningSpider" @started="onRunStarted" />

    <!-- 登记爬虫 -->
    <SpiderFormDialog
      v-model="spiderDialogVisible"
      :default-project-id="Number(projectId)"
      @saved="onSpiderRegistered"
    />
  </div>
</template>

<script setup>
import { fetchAllPages } from '@/utils/pagination'
import { ref, reactive, computed, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Upload, Plus } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import { getProject, updateProject } from '@/api/project'
import { getSpiders, updateSpider } from '@/api/spider'
import { getGitCredentials } from '@/api/git-credential'
import {
  listRevisions, getRevision, getRevisionEvents, publishRevision, discoverProject,
  syncProject, getProjectJob, listProjectJobs, uploadRevision
} from '@/api/revision'
import { useUserStore } from '@/stores/user'
import { formatDateTime } from '@/utils/common'
import { toRows, toObject } from '@/utils/serverState'
import KeyValueTable from '@/components/KeyValueTable.vue'
import RuntimeConfigForm from '@/components/RuntimeConfigForm.vue'
import RevisionFileBrowser from '@/components/RevisionFileBrowser.vue'
import SecretManager from '@/components/SecretManager.vue'
import RunDialog from '@/components/RunDialog.vue'
import SpiderFormDialog from '@/components/SpiderFormDialog.vue'

const route = useRoute()
const router = useRouter()
const userStore = useUserStore()
const projectId = route.params.id

const project = ref(null)
const projectLoading = ref(false)
const teamId = computed(() => (project.value?.team_id != null ? Number(project.value.team_id) : null))
const can = (perm) => userStore.can(perm, teamId.value ?? undefined)

const validTabs = ['code', 'revisions', 'spiders', 'settings']
const activeTab = ref(validTabs.includes(route.query.tab) ? route.query.tab : 'code')

const labelMaps = {
  source: { git: 'Git', upload: '上传' },
  scope: { platform: '平台', team: '团队', personal: '个人' }
}
const sourceLabel = (v) => labelMaps.source[v] || v || '-'
const scopeLabel = (v) => labelMaps.scope[v || 'platform'] || v
const teamName = (id) => userStore.teams.find((t) => t.id === id)?.name || (id ? `#${id}` : '-')
const shortDigest = (rev) => (rev?.digest_short || rev?.digest || '').slice(0, 12) || '-'
const shortCommit = (c) => (c ? String(c).slice(0, 12) : '-')
const spiderCountOf = (rev) => {
  if (!rev) return 0
  if (typeof rev.spiders_count === 'number') return rev.spiders_count
  if (typeof rev.spiders === 'number') return rev.spiders
  if (Array.isArray(rev.spiders)) return rev.spiders.length
  return 0
}

// ==================== 项目 / 当前版本 ====================
const currentRevisionId = computed(() => project.value?.current_revision_id ?? null)
const currentRevisionDetail = ref(null)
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
  if (revById.value[Number(currentRevisionId.value)]) return revById.value[Number(currentRevisionId.value)]
  return null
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
  } catch (error) {
    currentRevisionDetail.value = null
  }
}

const loadProject = async () => {
  projectLoading.value = true
  try {
    project.value = await getProject(projectId)
    fillSettingsForm(project.value)
    await loadCurrentRevision()
  } catch (error) {
    notifyError(error, '加载项目信息失败')
  } finally {
    projectLoading.value = false
  }
}

// ==================== 版本 ====================
const revisions = ref([])
const revisionsTotal = ref(0)
const revisionsPage = ref(1)
const revisionsPageSize = ref(10)
const revisionsLoading = ref(false)

const loadRevisions = async () => {
  revisionsLoading.value = true
  try {
    const res = await listRevisions(projectId, {
      skip: (revisionsPage.value - 1) * revisionsPageSize.value,
      limit: revisionsPageSize.value
    })
    revisions.value = res.items || []
    revisionsTotal.value = res.total || 0
    if (res.current_revision_id !== undefined && project.value) {
      const changed = Number(project.value.current_revision_id || 0) !== Number(res.current_revision_id || 0)
      project.value.current_revision_id = res.current_revision_id
      if (changed) await loadCurrentRevision()
    }
  } catch (error) {
    notifyError(error, '加载版本列表失败')
  } finally {
    revisionsLoading.value = false
  }
}

const creatorText = (row) => {
  if (row.is_current && publishedInfo.value?.actor && publishedInfo.value.actor !== '-') {
    return publishedInfo.value.actor
  }
  if (row.created_by) return `#${row.created_by}`
  if (row.is_current && publishedInfo.value?.actor) return publishedInfo.value.actor
  return '-'
}

const isOldRevision = (row) => {
  const cur = currentRevisionSummary.value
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
    const res = await publishRevision(projectId, row.id, rollback ? 'rollback' : 'publish')
    const extra = []
    if (res?.missing?.length) extra.push(`缺失爬虫 ${res.missing.length} 个`)
    if (res?.disabled_schedules?.length) extra.push(`停用调度 ${res.disabled_schedules.length} 条`)
    ElMessage.success(`${res?.message || (rollback ? '回滚成功' : '发布成功')}${extra.length ? '（' + extra.join('，') + '）' : ''}`)
    await Promise.all([loadProject(), loadRevisions(), loadSpiders()])
  } catch (error) {
    notifyError(error, '发布失败')
  }
}

// 版本文件
const revisionFilesVisible = ref(false)
const revisionFilesRev = ref(null)
const openRevisionFiles = (row) => {
  revisionFilesRev.value = row
  revisionFilesVisible.value = true
}

// 版本发现结果
const revisionDiscoverVisible = ref(false)
const revisionDiscoverRev = ref(null)
const discoveryWarnings = (rev) => {
  const c = rev?.check_result || {}
  const warns = Array.isArray(c.warnings) ? [...c.warnings] : []
  return warns
}
const discoveryErrors = (rev) => {
  const c = rev?.check_result || {}
  return Array.isArray(c.errors) ? c.errors : []
}
const openRevisionDiscovery = async (row) => {
  try {
    const detail = await getRevision(projectId, row.id)
    revisionDiscoverRev.value = detail
    revisionDiscoverVisible.value = true
  } catch (error) {
    notifyError(error, '加载发现结果失败')
  }
}

// 版本事件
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
    const res = await getRevisionEvents(projectId, row.id)
    revisionEvents.value = res.items || []
  } catch (error) {
    notifyError(error, '加载事件记录失败')
  }
}

// ==================== 同步（Git 作业轮询） ====================
const syncing = ref(false)
const syncJob = ref(null)
const jobDialogVisible = ref(false)
const jobsVisible = ref(false)
const jobs = ref([])
const syncProgress = ref(0)
let syncTimer = null
let syncProgressTimer = null

const jobStatusMeta = (status) => ({
  pending: { label: '排队', type: 'info' },
  running: { label: '同步中', type: 'warning' },
  succeeded: { label: '成功', type: 'success' },
  failed: { label: '失败', type: 'danger' }
}[status] || { label: status || '-', type: 'info' })

const stopSyncTimers = () => {
  if (syncTimer) { clearTimeout(syncTimer); syncTimer = null }
  if (syncProgressTimer) { clearInterval(syncProgressTimer); syncProgressTimer = null }
}

const pollSyncJob = async (jobId) => {
  try {
    const job = await getProjectJob(projectId, jobId, { silent: true })
    syncJob.value = job
    if (job.status === 'pending' || job.status === 'running') {
      syncTimer = setTimeout(() => pollSyncJob(jobId), 1500)
      return
    }
    stopSyncTimers()
    syncing.value = false
    syncingJobId = null
    if (job.status === 'succeeded') {
      ElMessage.success(`${job.message || 'Git 同步完成'}（新版本需在「版本」页发布为当前版本）`)
    } else if (job.status === 'failed') {
      ElMessage.error(job.message || 'Git 同步失败')
    }
    await Promise.all([loadProject(), loadRevisions(), loadSpiders()])
  } catch (error) {
    stopSyncTimers()
    syncing.value = false
    syncingJobId = null
    notifyError(error, '查询同步作业失败')
  }
}

let syncingJobId = null
const handleSync = async () => {
  if (!project.value || project.value.source_type !== 'git' || !project.value.git_url) {
    ElMessage.warning('项目不是 Git 代码源或未配置 Git 仓库地址')
    return
  }
  if (syncing.value && syncingJobId) {
    jobDialogVisible.value = true
    return
  }
  syncing.value = true
  syncProgress.value = 0
  try {
    const job = await syncProject(projectId)
    syncJob.value = job
    syncingJobId = job.id
    jobDialogVisible.value = true
    if (job.status === 'pending' || job.status === 'running') {
      syncProgressTimer = setInterval(() => {
        if (syncProgress.value < 95) syncProgress.value += 5
      }, 800)
      syncTimer = setTimeout(() => pollSyncJob(job.id), 1200)
    } else {
      syncing.value = false
    }
  } catch (error) {
    syncing.value = false
    notifyError(error, '发起同步失败')
  }
}

const showJob = (job) => {
  syncJob.value = job
  jobDialogVisible.value = true
}
const openJobs = async () => {
  jobsVisible.value = true
  jobs.value = []
  try {
    const res = await listProjectJobs(projectId, { limit: 20 })
    jobs.value = res.items || []
  } catch (error) {
    notifyError(error, '加载作业记录失败')
  }
}

// ==================== 上传 ====================
const uploadVisible = ref(false)
const uploadFile = ref(null)
const uploadFileList = ref([])
const uploadMessage = ref('')
const uploadProgress = ref(0)
const uploading = ref(false)
const acceptExts = ['.zip', '.tar', '.tar.gz', '.tgz', '.tar.bz2']
const MAX_UPLOAD_BYTES = 100 * 1024 * 1024

const openUpload = () => {
  resetUpload()
  uploadVisible.value = true
}
const resetUpload = () => {
  uploadFile.value = null
  uploadFileList.value = []
  uploadMessage.value = ''
  uploadProgress.value = 0
  uploading.value = false
}
const onUploadChange = (file, fileList) => {
  const name = (file.name || '').toLowerCase()
  if (!acceptExts.some((ext) => name.endsWith(ext))) {
    ElMessage.error('仅支持 .zip / .tar / .tar.gz / .tgz / .tar.bz2 格式')
    uploadFile.value = null
    uploadFileList.value = []
    return
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    ElMessage.error('文件大小不能超过 100MB')
    uploadFile.value = null
    uploadFileList.value = []
    return
  }
  uploadFile.value = file.raw
  uploadFileList.value = fileList.slice(-1)
}
const onUploadRemove = () => {
  uploadFile.value = null
  uploadFileList.value = []
}
const submitUpload = async () => {
  if (!uploadFile.value) {
    ElMessage.warning('请先选择要上传的代码包')
    return
  }
  uploading.value = true
  uploadProgress.value = 0
  try {
    const res = await uploadRevision(projectId, {
      file: uploadFile.value,
      message: uploadMessage.value.trim() || undefined,
      onProgress: (p) => { uploadProgress.value = p }
    })
    const rev = res?.revision || res
    ElMessage.success(`上传成功${rev?.seq ? `，生成版本 #${rev.seq}` : ''}；请在「版本」页发布为当前版本`)
    uploadVisible.value = false
    await Promise.all([loadProject(), loadRevisions()])
    activeTab.value = 'revisions'
  } catch (error) {
    notifyError(error, '上传失败')
  } finally {
    uploading.value = false
  }
}

// ==================== 爬虫 ====================
const spiders = ref([])
const spidersLoading = ref(false)
const discovering = ref(false)
const togglingSpiderId = ref(null)
const discoverVisible = ref(false)
const discoverResult = ref(null)
const spiderDialogVisible = ref(false)
const runDialogVisible = ref(false)
const runningSpider = ref(null)

const loadSpiders = async () => {
  spidersLoading.value = true
  try {
    const res = await fetchAllPages(getSpiders, { project_id: projectId })
    spiders.value = Array.isArray(res) ? res : (res.items || [])
  } catch (error) {
    notifyError(error, '加载爬虫列表失败')
  } finally {
    spidersLoading.value = false
  }
}

const spiderRunnable = (row) => !row.missing && row.enabled !== false && row.status !== 'disabled'

const toggleSpiderEnabled = async (row, val) => {
  togglingSpiderId.value = row.id
  try {
    await updateSpider(row.id, { enabled: !!val, status: val ? 'active' : 'disabled' })
    ElMessage.success(val ? '已启用' : '已禁用')
    await loadSpiders()
  } catch (error) {
    notifyError(error, '更新失败')
  } finally {
    togglingSpiderId.value = null
  }
}

const handleDiscover = async () => {
  discovering.value = true
  try {
    const res = await discoverProject(projectId)
    discoverResult.value = res
    discoverVisible.value = true
    await Promise.all([loadSpiders(), loadProject(), loadRevisions()])
  } catch (error) {
    notifyError(error, '发现失败')
  } finally {
    discovering.value = false
  }
}

const openRun = (row) => {
  if (!spiderRunnable(row)) {
    ElMessage.warning(row.missing ? '爬虫在当前版本中已不存在，请先发现 / 发布包含它的版本' : '爬虫已禁用，请先启用')
    return
  }
  runningSpider.value = row
  runDialogVisible.value = true
}
const onRunStarted = () => {
  loadSpiders()
}
const onSpiderRegistered = () => {
  loadSpiders()
}

// ==================== 设置 ====================
const settingsForm = reactive({
  name: '',
  description: '',
  source_type: 'upload',
  git_url: '',
  git_ref: 'main',
  git_credential_id: null,
  subdir: '',
  auto_sync: false,
  default_settings: [{ key: '', value: '' }],
  default_env: [{ key: '', value: '' }],
  runtime: null
})
const savingSettings = ref(false)
const credentials = ref([])
const credentialsLoading = ref(false)

const rowsOrDefault = (obj) => {
  const rows = toRows(obj)
  return rows.length ? rows : [{ key: '', value: '' }]
}

const fillSettingsForm = (p) => {
  if (!p) return
  Object.assign(settingsForm, {
    name: p.name || '',
    description: p.description || '',
    source_type: p.source_type || 'upload',
    git_url: p.git_url || '',
    git_ref: p.git_ref || 'main',
    git_credential_id: p.git_credential_id ?? null,
    subdir: p.subdir || '',
    auto_sync: !!p.auto_sync,
    default_settings: rowsOrDefault(p.default_settings),
    default_env: rowsOrDefault(p.default_env),
    runtime: p.runtime && typeof p.runtime === 'object' ? { ...p.runtime } : null
  })
}

const parseGitHost = (url) => {
  const u = (url || '').trim()
  if (!u) return null
  let m = u.match(/^[a-z][a-z0-9+.-]*:\/\/(?:[^@/]+@)?([^/:]+)/i)
  if (m) return m[1].toLowerCase()
  m = u.match(/^[^@]+@([^:/]+):/)
  if (m) return m[1].toLowerCase()
  return null
}
const repoHost = computed(() => parseGitHost(settingsForm.git_url))

const availableCredentials = computed(() => {
  const team = project.value?.team_id
  const host = repoHost.value
  return credentials.value.filter((c) => {
    const scope = c.scope || 'platform'
    if (scope === 'platform' && !userStore.can('platform:credentials')) return false
    if (scope === 'team') {
      if (Number(c.team_id) !== Number(team)) return false
      if (!userStore.can('credential:use', team)) return false
    }
    if (c.host) {
      if (host && c.host.toLowerCase() !== host) return false
    } else if (!userStore.can('platform:credentials')) {
      return false
    }
    return c.is_active !== false
  })
})

const credentialOptionLabel = (c) => {
  const parts = [c.name, scopeLabel(c.scope)]
  if (c.host) parts.push(c.host)
  if (c.auth_type === 'ssh') parts.push('SSH')
  return parts.join(' · ')
}

const loadCredentials = async () => {
  if (!can('project:write') && !can('credential:read')) return
  credentialsLoading.value = true
  try {
    const res = await getGitCredentials()
    credentials.value = Array.isArray(res) ? res : []
  } catch (error) {
    credentials.value = []
  } finally {
    credentialsLoading.value = false
  }
}

const handleSaveSettings = async () => {
  if (!can('project:write')) return
  const name = settingsForm.name.trim()
  if (!name) {
    ElMessage.warning('请输入项目名称')
    return
  }
  if (settingsForm.source_type === 'git' && !settingsForm.git_url.trim()) {
    ElMessage.warning('Git 代码源必须配置 git_url')
    return
  }
  const settingsObj = toObject(settingsForm.default_settings)
  const envObj = toObject(settingsForm.default_env)
  const payload = {
    name,
    description: settingsForm.description?.trim() || null,
    source_type: settingsForm.source_type,
    git_url: settingsForm.git_url.trim() || null,
    git_ref: settingsForm.git_ref.trim() || 'main',
    git_credential_id: settingsForm.git_credential_id || null,
    subdir: settingsForm.subdir.trim() || null,
    auto_sync: !!settingsForm.auto_sync,
    default_settings: Object.keys(settingsObj).length ? settingsObj : null,
    default_env: Object.keys(envObj).length ? envObj : null,
    runtime: settingsForm.runtime && typeof settingsForm.runtime === 'object' ? settingsForm.runtime : null
  }
  savingSettings.value = true
  try {
    project.value = await updateProject(projectId, payload)
    fillSettingsForm(project.value)
    ElMessage.success('设置已保存')
    await loadCredentials()
  } catch (error) {
    notifyError(error, '保存失败')
  } finally {
    savingSettings.value = false
  }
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
  await Promise.all([loadRevisions(), loadSpiders()])
  if (activeTab.value === 'settings') loadCredentials()
}

onMounted(async () => {
  await loadProject()
  await Promise.all([loadRevisions(), loadSpiders()])
  if (activeTab.value === 'settings') loadCredentials()
})

onBeforeUnmount(() => {
  stopSyncTimers()
})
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
.mb-12 {
  margin-bottom: 12px;
}
.mono {
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
}
.muted {
  color: var(--cp-text-secondary, #909399);
  font-size: 12px;
}
.sub-line {
  color: var(--cp-text-secondary, #909399);
  margin-top: 2px;
  font-size: 11px;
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
.guide-body {
  font-size: 13px;
  line-height: 1.7;
}
.guide-body code,
.dialog-tip code,
.form-tip code {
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
.rev-cell {
  display: flex;
  align-items: center;
  gap: 6px;
}
.rev-seq {
  font-weight: 600;
}
.settings-form {
  max-width: 100%;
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
.settings-save {
  margin: 4px 0 16px;
  display: flex;
  justify-content: flex-end;
}
.secret-card {
  margin-top: 8px;
}
.cred-option {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  align-items: center;
}
.dialog-tip {
  font-size: 12px;
  line-height: 1.7;
}
.job-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.job-progress {
  margin-bottom: 8px;
}
.job-log {
  margin: 0;
  padding: 12px;
  max-height: 320px;
  overflow: auto;
  background: #1e1e1e;
  color: #d4d4d4;
  border-radius: 6px;
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
}
.modal-summary {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.sync-stats {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--cp-text-regular, #606266);
  margin-bottom: 10px;
}
.list-line {
  font-size: 12px;
  line-height: 1.7;
}
</style>
