<template>
  <div class="project-settings-tab">
    <el-form :model="settingsForm" label-width="150px" class="settings-form" v-loading="loading">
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
  </div>
</template>

<script setup>
// 项目工作台「设置」页签：基本信息、代码源（Git 凭据过滤）、默认运行参数 / 环境、密钥。
// 项目对象变化（加载 / 刷新）时回填表单；保存成功后通过 saved 事件把新项目对象交给父组件
import { ref, reactive, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { notifyError } from '@/api/request'
import { updateProject } from '@/api/project'
import { getGitCredentials } from '@/api/git-credential'
import { toRows, toObject } from '@/utils/serverState'
import KeyValueTable from '@/components/KeyValueTable.vue'
import RuntimeConfigForm from '@/components/RuntimeConfigForm.vue'
import SecretManager from '@/components/SecretManager.vue'
import { scopeLabel, useProjectCan } from './projectHelpers'

const props = defineProps({
  projectId: { type: [String, Number], required: true },
  project: { type: Object, default: null },
  loading: { type: Boolean, default: false }
})

const emit = defineEmits(['saved'])

const { can, userStore } = useProjectCan(() => props.project)

const teamName = (id) => userStore.teams.find((t) => t.id === id)?.name || (id ? `#${id}` : '-')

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

// 父组件每次加载项目都会替换 project 对象：与原先 loadProject 后回填表单的时机一致
watch(() => props.project, fillSettingsForm, { immediate: true })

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
  const team = props.project?.team_id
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
  } catch {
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
    const saved = await updateProject(props.projectId, payload)
    emit('saved', saved)
    fillSettingsForm(saved)
    ElMessage.success('设置已保存')
    await loadCredentials()
  } catch (error) {
    notifyError(error, '保存失败')
  } finally {
    savingSettings.value = false
  }
}

defineExpose({ loadCredentials })
</script>

<style scoped>
.muted {
  color: var(--cp-text-secondary, #909399);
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
.toolbar-hint {
  font-size: 12px;
  color: var(--cp-text-secondary, #909399);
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
.form-tip code {
  background: var(--cp-page-bg, #f5f7fa);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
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
</style>
