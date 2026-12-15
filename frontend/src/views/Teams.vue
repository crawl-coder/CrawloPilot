<template>
  <div class="teams-page">
    <div class="page-header">
      <div class="page-title">
        <h2>团队</h2>
        <span class="page-subtitle">我所在的团队与成员（平台管理员可见全部团队）</span>
      </div>
      <el-button v-if="userStore.canAny('platform:teams')" type="primary" @click="openTeamDialog()">
        <el-icon><Plus /></el-icon>
        新建团队
      </el-button>
    </div>

    <el-row :gutter="16">
      <el-col :xs="24" :md="8">
        <el-card shadow="never" v-loading="loadingTeams">
          <el-table :data="teams" highlight-current-row size="small" @current-change="selectTeam"
                    :row-key="row => row.id" ref="teamTable" empty-text="你还不属于任何团队">
            <el-table-column prop="name" label="团队" min-width="120" />
            <el-table-column label="我的角色" width="110">
              <template #default="{ row }">{{ row.my_role || (userStore.isAdmin ? '管理员' : '—') }}</template>
            </el-table-column>
            <el-table-column prop="member_count" label="成员" width="60" />
          </el-table>
        </el-card>
      </el-col>

      <el-col :xs="24" :md="16">
        <el-card shadow="never" v-if="current">
          <template #header>
            <div class="detail-header">
              <div>
                <span class="team-name">{{ current.name }}</span>
                <span class="team-slug">{{ current.slug }}</span>
                <div class="team-desc">{{ current.description || '暂无描述' }}</div>
              </div>
              <div class="detail-actions">
                <el-button v-if="canTeam('team:write')" size="small" @click="openTeamDialog(current)">编辑</el-button>
                <el-button v-if="canTeam('team:write')" size="small" type="danger" plain @click="handleArchive">归档</el-button>
              </div>
            </div>
          </template>

          <el-tabs v-model="tab" @tab-change="onTabChange">
            <!-- 成员 -->
            <el-tab-pane :label="`成员 (${members.length})`" name="members">
              <div v-loading="loadingMembers">
                <div class="members-toolbar" v-if="canTeam('team:members')">
                  <el-select v-model="newMember.user_id" filterable remote :remote-method="searchUsers"
                             placeholder="输入用户名搜索（需要管理员）或填写用户 ID" style="width: 240px"
                             :loading="searchingUsers" allow-create default-first-option>
                    <el-option v-for="u in userOptions" :key="u.id" :label="`${u.username}（#${u.id}）`" :value="u.id" />
                  </el-select>
                  <el-select v-model="newMember.role" style="width: 170px">
                    <el-option v-for="o in assignableRoles" :key="o.value" :label="o.label" :value="o.value" />
                  </el-select>
                  <el-button type="primary" :disabled="!newMember.user_id" @click="handleAddMember">添加成员</el-button>
                </div>

                <el-table :data="members" size="small">
                  <el-table-column prop="username" label="用户名" min-width="120" />
                  <el-table-column prop="full_name" label="姓名" width="110">
                    <template #default="{ row }">{{ row.full_name || '-' }}</template>
                  </el-table-column>
                  <el-table-column label="角色" width="200">
                    <template #default="{ row }">
                      <el-select v-if="canEditMember(row)" :model-value="row.role" size="small"
                                 @update:model-value="role => handleRoleChange(row, role)">
                        <el-option v-for="o in assignableRoles" :key="o.value" :label="o.label" :value="o.value" />
                      </el-select>
                      <span v-else>{{ teamRoleLabel(row.role) }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="加入时间" width="160">
                    <template #default="{ row }">{{ formatDateTime(row.joined_at) }}</template>
                  </el-table-column>
                  <el-table-column label="操作" width="80">
                    <template #default="{ row }">
                      <el-button v-if="canEditMember(row)" link type="danger" size="small" @click="handleRemove(row)">移出</el-button>
                    </template>
                  </el-table-column>
                </el-table>

                <div class="role-help">
                  <div v-for="o in TEAM_ROLE_OPTIONS" :key="o.value"><b>{{ o.label }}</b>：{{ roleHelp[o.value] }}</div>
                </div>
              </div>
            </el-tab-pane>

            <!-- 资源概览 -->
            <el-tab-pane label="资源概览" name="resources">
              <div v-loading="loadingResources">
                <div class="res-grid">
                  <div class="res-item clickable" @click="router.push('/projects')">
                    <b>{{ resources.projects ?? '-' }}</b><span>项目</span>
                  </div>
                  <div class="res-item clickable" @click="router.push('/spiders')">
                    <b>{{ resources.spiders ?? '-' }}</b><span>爬虫</span>
                  </div>
                  <div class="res-item clickable" @click="router.push('/schedules')">
                    <b>{{ dash?.schedules ? `${dash.schedules.enabled} / ${dash.schedules.total}` : '-' }}</b>
                    <span>调度（启用 / 全部）</span>
                  </div>
                  <div class="res-item">
                    <b>{{ dash?.summary?.total ?? '-' }}</b><span>24 小时运行</span>
                  </div>
                  <div class="res-item">
                    <b>{{ dash?.summary?.success_rate != null ? `${dash.summary.success_rate}%` : '-' }}</b>
                    <span>24 小时成功率</span>
                  </div>
                  <div class="res-item">
                    <b :class="{ bad: dash?.alerts?.firing }">{{ dash?.alerts?.firing ?? '-' }}</b>
                    <span>触发中告警</span>
                  </div>
                </div>
                <h4 class="sub-title">团队服务器</h4>
                <div v-if="!resources.servers?.length" class="muted">
                  没有归属本团队的服务器{{ dash?.servers ? `（含全平台共享，可用 ${dash.servers.total} 台）` : '' }}
                </div>
                <el-table v-else :data="resources.servers" size="small">
                  <el-table-column prop="name" label="服务器" min-width="120" />
                  <el-table-column label="Agent" width="100">
                    <template #default="{ row }">
                      <el-tag :type="agentStateMeta(row.agent_state).type" size="small">{{ agentStateMeta(row.agent_state).label }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="标签" min-width="180">
                    <template #default="{ row }">
                      <el-tag v-for="(v, k) in row.labels || {}" :key="k" size="small" effect="plain" class="label-tag">
                        {{ v ? `${k}=${v}` : k }}
                      </el-tag>
                      <span v-if="!Object.keys(row.labels || {}).length" class="muted">-</span>
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </el-tab-pane>

            <!-- 密钥 -->
            <el-tab-pane v-if="canTeam('credential:read') || userStore.isAdmin" label="密钥" name="secrets" lazy>
              <SecretManager :key="`secret-${current.id}`" :team-id="current.id" />
            </el-tab-pane>

            <!-- Git 凭据（P3 嵌入） -->
            <el-tab-pane v-if="canTeam('credential:write') || userStore.isAdmin" label="Git 凭据" name="git" lazy>
              <SharedGitCredentialCard :key="`team-cred-${current.id}`" :scoped-team-id="current.id" />
            </el-tab-pane>

            <!-- 告警渠道：只列出团队级渠道，增删改在通知渠道页 -->
            <el-tab-pane v-if="canTeam('alert:read')" label="告警渠道" name="channels">
              <div v-loading="loadingChannels">
                <div class="channels-toolbar">
                  <span class="muted">团队级通知渠道；新建、编辑与测试在"通知渠道"页面完成</span>
                  <el-button size="small" type="primary" link @click="router.push('/alerts/channels')">前往通知渠道</el-button>
                </div>
                <el-table :data="channels" size="small" empty-text="该团队还没有通知渠道">
                  <el-table-column prop="name" label="名称" min-width="140" />
                  <el-table-column prop="channel_type" label="类型" width="110" />
                  <el-table-column label="状态" width="90">
                    <template #default="{ row }">
                      <el-tag :type="row.enabled ? 'success' : 'info'" size="small">{{ row.enabled ? '启用' : '停用' }}</el-tag>
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </el-tab-pane>
          </el-tabs>
        </el-card>

        <el-empty v-if="!current" description="选择左侧的团队查看详情" />
      </el-col>
    </el-row>

    <el-dialog v-model="teamDialogVisible" :title="editingTeam ? '编辑团队' : '新建团队'" width="460px">
      <el-form :model="teamForm" label-width="80px">
        <el-form-item label="名称" required>
          <el-input v-model="teamForm.name" maxlength="128" />
        </el-form-item>
        <el-form-item label="标识">
          <el-input v-model="teamForm.slug" placeholder="留空自动生成（字母、数字、连字符）" maxlength="64" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="teamForm.description" type="textarea" :rows="3" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="teamDialogVisible = false">取消</el-button>
        <el-button type="primary" :disabled="!teamForm.name" @click="handleSaveTeam">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import {
  addTeamMember, archiveTeam, createTeam, getTeamMembers, getTeams, removeTeamMember, updateTeam,
  updateTeamMember, TEAM_ROLE_OPTIONS, teamRoleLabel
} from '@/api/team'
import { getUsers } from '@/api/user'
import { getProjects } from '@/api/project'
import { getSpiders } from '@/api/spider'
import { getServers } from '@/api/server'
import { getAlertChannels } from '@/api/alert'
import { getDashboardData } from '@/api/monitoring'
import { useUserStore } from '@/stores/user'
import { formatDateTime } from '@/utils/common'
import { agentStateMeta } from '@/utils/serverState'
import SecretManager from '@/components/SecretManager.vue'
import SharedGitCredentialCard from '@/components/profile/SharedGitCredentialCard.vue'

const userStore = useUserStore()
const router = useRouter()
const teams = ref([])
const current = ref(null)
const members = ref([])
const loadingTeams = ref(false)
const loadingMembers = ref(false)
const teamDialogVisible = ref(false)
const editingTeam = ref(null)
const teamForm = reactive({ name: '', slug: '', description: '' })
const newMember = reactive({ user_id: null, role: 'developer' })
const userOptions = ref([])
const searchingUsers = ref(false)
const tab = ref('members')
const resources = ref({})
const loadingResources = ref(false)
const channels = ref([])
const loadingChannels = ref(false)
const dash = computed(() => resources.value.dashboard)

const roleHelp = {
  viewer: '只读',
  developer: '改爬虫设置、同步代码、运行和停止任务、管理调度',
  maintainer: '增删项目和爬虫、删除任务、管理成员、查看审计',
  owner: '管理团队本身（改名、归档）与任免 owner'
}

const canTeam = (perm) => !!current.value && (current.value.permissions || []).includes(perm)
const isOwnerHere = computed(() => userStore.isAdmin || current.value?.my_role === 'owner')
// maintainer 不能任免 owner
const assignableRoles = computed(() => TEAM_ROLE_OPTIONS.filter(o => o.value !== 'owner' || isOwnerHere.value))
const canEditMember = (row) => canTeam('team:members') && (row.role !== 'owner' || isOwnerHere.value)

async function loadTeams(keepId) {
  loadingTeams.value = true
  try {
    teams.value = await getTeams()
    const target = teams.value.find(t => t.id === (keepId ?? userStore.currentTeamId)) || teams.value[0] || null
    selectTeam(target)
  } catch (e) {
    // 错误提示由请求拦截器统一给出
  } finally {
    loadingTeams.value = false
  }
}

async function selectTeam(team) {
  current.value = team
  members.value = []
  resources.value = {}
  channels.value = []
  if (!team) return
  // 切换团队后，权限不同可能看不到当前页签：回到成员；资源 / 渠道页签则重新加载
  if (tab.value === 'resources') loadResources()
  else if (tab.value === 'channels' && canTeam('alert:read')) loadChannels()
  else if (tab.value !== 'members') tab.value = 'members'
  loadingMembers.value = true
  try {
    members.value = await getTeamMembers(team.id)
  } catch (e) {
    // 错误提示由请求拦截器统一给出
  } finally {
    loadingMembers.value = false
  }
}

function onTabChange(name) {
  if (name === 'resources' && !resources.value.loaded) loadResources()
  if (name === 'channels') loadChannels()
}

// 资源概览：由现有列表接口按 team_id 过滤计算（各接口按自己的权限，无权的项显示 "-"）
async function loadResources() {
  const team = current.value
  if (!team) return
  loadingResources.value = true
  const [projects, spiders, dashboard, servers] = await Promise.allSettled([
    getProjects({ team_id: team.id, limit: 1 }),
    getSpiders({ team_id: team.id, limit: 1 }),
    getDashboardData({ team_id: team.id, range: '24h' }),
    userStore.can('node:read', team.id) ? getServers({ limit: 200 }, { silent: true }) : Promise.resolve({ items: [] })
  ])
  loadingResources.value = false
  if (current.value?.id !== team.id) return
  const val = (r) => (r.status === 'fulfilled' ? r.value : null)
  resources.value = {
    loaded: true,
    projects: val(projects)?.total,
    spiders: val(spiders)?.total,
    dashboard: val(dashboard),
    servers: (val(servers)?.items || []).filter(sv => sv.team_id === team.id)
  }
}

async function loadChannels() {
  const team = current.value
  if (!team) return
  loadingChannels.value = true
  try {
    const list = await getAlertChannels({ team_id: team.id })
    if (current.value?.id === team.id) channels.value = list
  } catch (e) {
    channels.value = []
  } finally {
    loadingChannels.value = false
  }
}

async function searchUsers(query) {
  if (!userStore.canAny('platform:users') || !query) return
  searchingUsers.value = true
  try {
    const res = await getUsers({ username: query, status: 'active', limit: 20 })
    userOptions.value = res.items || []
  } catch (e) {
    userOptions.value = []
  } finally {
    searchingUsers.value = false
  }
}

async function handleAddMember() {
  const userId = Number(newMember.user_id)
  if (!userId) {
    ElMessage.warning('请选择用户或填写用户 ID')
    return
  }
  try {
    await addTeamMember(current.value.id, { user_id: userId, role: newMember.role })
    ElMessage.success('已添加')
    newMember.user_id = null
    await refreshAfterChange()
  } catch (e) {
    notifyError(e, '添加失败')
  }
}

async function handleRoleChange(row, role) {
  try {
    await updateTeamMember(current.value.id, row.user_id, role)
    ElMessage.success('角色已更新')
    await refreshAfterChange()
  } catch (e) {
    notifyError(e, '更新失败')
    selectTeam(current.value)
  }
}

async function handleRemove(row) {
  try {
    await ElMessageBox.confirm(`确定把 "${row.username}" 移出团队吗？其限定在该团队的 API Token 会立即失效。`, '移出成员', { type: 'warning' })
    await removeTeamMember(current.value.id, row.user_id)
    ElMessage.success('已移出')
    await refreshAfterChange()
  } catch (e) {
    notifyError(e, '移出失败')
  }
}

async function refreshAfterChange(selectId) {
  const id = selectId ?? current.value?.id
  await loadTeams(id)
  // 自己的角色可能变了：刷新权限
  try { await userStore.fetchUser() } catch (e) { /* 忽略 */ }
}

function openTeamDialog(team) {
  editingTeam.value = team || null
  Object.assign(teamForm, { name: team?.name || '', slug: team?.slug || '', description: team?.description || '' })
  teamDialogVisible.value = true
}

async function handleSaveTeam() {
  try {
    const payload = { name: teamForm.name, description: teamForm.description }
    if (teamForm.slug) payload.slug = teamForm.slug
    let selectId
    if (editingTeam.value) {
      await updateTeam(editingTeam.value.id, payload)
      ElMessage.success('已保存')
    } else {
      const created = await createTeam(payload)
      // 新建后直接选中新团队（此前刷新后仍停留在原来选中的团队，需要再去列表里找）
      selectId = created?.id
      ElMessage.success('团队已创建')
    }
    teamDialogVisible.value = false
    await refreshAfterChange(selectId)
  } catch (e) {
    notifyError(e, '保存失败')
  }
}

async function handleArchive() {
  try {
    await ElMessageBox.confirm(`归档团队 "${current.value.name}"？团队下还有项目时无法归档。`, '归档团队', { type: 'warning' })
    await archiveTeam(current.value.id)
    ElMessage.success('团队已归档')
    current.value = null
    await refreshAfterChange()
  } catch (e) {
    notifyError(e, '归档失败')
  }
}

onMounted(() => loadTeams())
</script>

<style scoped>
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--cp-space-lg);
}

.page-title {
  display: flex;
  align-items: center;
  gap: var(--cp-space-sm);
}

.page-subtitle {
  font-size: 13px;
  color: var(--cp-text-secondary);
}

.detail-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
}

.team-name {
  font-size: 16px;
  font-weight: 600;
}

.team-slug {
  margin-left: 8px;
  font-size: 12px;
  color: var(--cp-text-secondary);
}

.team-desc {
  margin-top: 4px;
  font-size: 13px;
  color: var(--cp-text-secondary);
}

.members-toolbar {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.role-help {
  margin-top: 16px;
  font-size: 12px;
  line-height: 1.8;
  color: var(--cp-text-secondary);
}

.res-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
}

.res-item {
  padding: 12px;
  border: 1px solid var(--cp-border-light);
  border-radius: var(--cp-radius-sm);
  text-align: center;
}

.res-item.clickable {
  cursor: pointer;
}

.res-item b {
  display: block;
  font-size: 20px;
  font-variant-numeric: tabular-nums;
}

.res-item span,
.muted {
  font-size: 12px;
  color: var(--cp-text-secondary);
}

.bad {
  color: var(--cp-danger);
}

.sub-title {
  margin: 16px 0 8px;
  font-size: 14px;
  font-weight: 600;
}

.label-tag {
  margin-right: 4px;
}

.channels-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}
</style>
