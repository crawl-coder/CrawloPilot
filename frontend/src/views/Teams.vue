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
      <el-col :xs="24" :md="9">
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

      <el-col :xs="24" :md="15">
        <el-card shadow="never" v-if="current" v-loading="loadingMembers">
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
        </el-card>

        <template v-if="current">
          <el-card shadow="never" class="team-section-card" v-if="canTeam('credential:read') || userStore.isAdmin">
            <SecretManager :team-id="current.id" />
          </el-card>

          <SharedGitCredentialCard
            v-if="canTeam('credential:write') || userStore.isAdmin"
            :key="`team-cred-${current.id}`"
            :scoped-team-id="current.id"
          />
        </template>

        <el-empty v-if="!current" description="选择左侧的团队查看成员" />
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
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import {
  addTeamMember, archiveTeam, createTeam, getTeamMembers, getTeams, removeTeamMember, updateTeam,
  updateTeamMember, TEAM_ROLE_OPTIONS, teamRoleLabel
} from '@/api/team'
import { getUsers } from '@/api/user'
import { useUserStore } from '@/stores/user'
import { formatDateTime } from '@/utils/common'
import SecretManager from '@/components/SecretManager.vue'
import SharedGitCredentialCard from '@/components/profile/SharedGitCredentialCard.vue'

const userStore = useUserStore()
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
  if (!team) return
  loadingMembers.value = true
  try {
    members.value = await getTeamMembers(team.id)
  } catch (e) {
    // 错误提示由请求拦截器统一给出
  } finally {
    loadingMembers.value = false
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

async function refreshAfterChange() {
  const id = current.value?.id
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
    if (editingTeam.value) {
      await updateTeam(editingTeam.value.id, payload)
      ElMessage.success('已保存')
    } else {
      const created = await createTeam(payload)
      editingTeam.value = created
      ElMessage.success('团队已创建')
    }
    teamDialogVisible.value = false
    await refreshAfterChange()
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

.team-section-card {
  margin-top: 16px;
  border-radius: var(--cp-radius-md);
}
</style>
