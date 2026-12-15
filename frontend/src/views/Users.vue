<template>
  <div class="users-container">
    <div class="page-header">
      <div class="page-title">
        <h2>用户管理</h2>
        <span class="page-subtitle">账号、团队归属与审批</span>
      </div>
      <div class="header-actions">
        <el-button v-can="'platform:tokens'" @click="showTokens = true">全部 API Token</el-button>
        <el-button v-can="'platform:users'" type="primary" @click="showCreateDialog">
          <el-icon><Plus /></el-icon>
          创建用户
        </el-button>
      </div>
    </div>
    <AllTokensDialog v-model="showTokens" />

    <!-- 搜索栏 -->
    <el-card class="users-card cp-animate-in" shadow="never">
      <el-form :inline="true" :model="searchForm" class="search-form">
        <el-form-item label="用户名">
          <el-input v-model="searchForm.username" placeholder="请输入用户名" clearable style="width: 180px" />
        </el-form-item>
        <el-form-item label="团队">
          <el-select v-model="searchForm.team_id" placeholder="全部" clearable style="width: 150px">
            <el-option v-for="team in teams" :key="team.id" :label="team.name" :value="team.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="searchForm.status" placeholder="全部" clearable style="width: 120px">
            <el-option label="启用" value="active" />
            <el-option label="禁用" value="disabled" />
            <el-option label="待审批" value="pending" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="loadUsers({ page: 1 })">搜索</el-button>
          <el-button @click="resetSearch">重置</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <!-- 用户列表 -->
    <el-card class="users-card cp-animate-in" shadow="never">
      <el-table :data="users" v-loading="loading" style="width: 100%">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="username" label="用户名" min-width="130">
          <template #default="{ row }">
            <span class="username-cell">{{ row.username }}</span>
            <el-tag v-if="row.is_superuser" type="primary" size="small" effect="light" round style="margin-left: 6px">管理员</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="email" label="邮箱" min-width="170" show-overflow-tooltip>
          <template #default="{ row }">{{ row.email || '-' }}</template>
        </el-table-column>
        <el-table-column prop="full_name" label="姓名" width="110">
          <template #default="{ row }">{{ row.full_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="团队" min-width="200">
          <template #default="{ row }">
            <el-tag
              v-for="team in row.teams"
              :key="team.id"
              :type="team.role === 'owner' ? 'warning' : 'info'"
              effect="light"
              size="small"
              round
              style="margin-right: 5px"
            >
              {{ team.name }} · {{ team.role }}
            </el-tag>
            <span v-if="!row.teams || row.teams.length === 0" style="color: var(--cp-info)">无</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <span class="status-pill" :class="row.status === 'active' ? 'is-on' : 'is-off'">
              <span class="pill-dot"></span>{{ statusLabel(row.status) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="最近登录" width="170">
          <template #default="{ row }">{{ row.last_login_at ? formatDateTime(row.last_login_at) : '-' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="300" fixed="right">
          <template #default="{ row }">
            <template v-if="row.status === 'pending'">
              <el-button size="small" type="success" @click="showApproveDialog(row)">审批</el-button>
            </template>
            <template v-else>
              <el-button size="small" @click="showEditDialog(row)">编辑</el-button>
              <el-button size="small" type="warning" plain @click="showResetPasswordDialog(row)">重置密码</el-button>
              <el-button
                size="small"
                :type="row.status === 'active' ? 'warning' : 'success'"
                plain
                @click="handleToggleStatus(row)"
              >
                {{ row.status === 'active' ? '禁用' : '启用' }}
              </el-button>
            </template>
          </template>
        </el-table-column>
      </el-table>

      <!-- 分页 -->
      <Pagination
        v-model:current-page="currentPage"
        v-model:page-size="pageSize"
        :total="total"
        @change="loadUsers"
      />
    </el-card>

    <!-- 创建/编辑对话框 -->
    <el-dialog v-model="showUserDialog" :title="editingUser ? '编辑用户' : '创建用户'" width="560px">
      <el-form :model="userForm" :rules="rules" ref="formRef" label-width="100px">
        <el-form-item label="用户名" prop="username">
          <el-input v-model="userForm.username" :disabled="!!editingUser" />
        </el-form-item>

        <el-form-item label="邮箱" prop="email">
          <el-input v-model="userForm.email" placeholder="可选" />
        </el-form-item>

        <el-form-item label="姓名">
          <el-input v-model="userForm.full_name" />
        </el-form-item>

        <el-form-item label="平台管理员">
          <el-switch v-model="userForm.is_superuser" />
        </el-form-item>

        <el-form-item label="团队归属">
          <div class="team-rows">
            <div v-for="(item, idx) in userForm.teams" :key="idx" class="team-row">
              <el-select v-model="item.team_id" placeholder="团队" style="width: 180px">
                <el-option v-for="team in teams" :key="team.id" :label="team.name" :value="team.id" />
              </el-select>
              <el-select v-model="item.role" style="width: 170px">
                <el-option v-for="o in TEAM_ROLE_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
              </el-select>
              <el-button link type="danger" @click="userForm.teams.splice(idx, 1)">移除</el-button>
            </div>
            <el-button size="small" @click="userForm.teams.push({ team_id: null, role: 'developer' })">添加团队</el-button>
          </div>
        </el-form-item>

        <el-form-item v-if="!editingUser" label="密码" prop="password">
          <el-input v-model="userForm.password" type="password" show-password />
        </el-form-item>

        <el-form-item v-if="!editingUser" label="首次登录改密">
          <el-switch v-model="userForm.must_change_password" />
        </el-form-item>

        <el-form-item v-if="editingUser" label="启用">
          <el-switch v-model="userForm.active" />
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="showUserDialog = false">取消</el-button>
        <el-button type="primary" @click="handleSubmit">确定</el-button>
      </template>
    </el-dialog>

    <!-- 审批对话框 -->
    <el-dialog v-model="approveVisible" title="审批注册" width="420px">
      <p>通过 "{{ approveTarget?.username }}" 的注册申请，并可同时加入一个团队：</p>
      <el-form label-width="70px">
        <el-form-item label="团队">
          <el-select v-model="approveForm.team_id" clearable placeholder="暂不加入" style="width: 100%">
            <el-option v-for="team in teams" :key="team.id" :label="team.name" :value="team.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="角色">
          <el-select v-model="approveForm.role" :disabled="!approveForm.team_id" style="width: 100%">
            <el-option v-for="o in TEAM_ROLE_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="approveVisible = false">取消</el-button>
        <el-button type="primary" @click="handleApprove">通过</el-button>
      </template>
    </el-dialog>

    <!-- 重置密码对话框 -->
    <el-dialog v-model="showPasswordDialog" title="重置密码" width="400px">
      <el-form :model="passwordForm" :rules="passwordRules" ref="passwordFormRef" label-width="100px">
        <el-form-item label="新密码" prop="password">
          <el-input v-model="passwordForm.password" type="password" show-password placeholder="请输入新密码" />
        </el-form-item>
        <el-form-item label="确认密码" prop="confirmPassword">
          <el-input v-model="passwordForm.confirmPassword" type="password" show-password placeholder="请再次输入新密码" />
        </el-form-item>
        <el-alert title="重置后该用户所有已登录会话失效，下次登录必须先修改密码" type="warning" :closable="false" />
      </el-form>

      <template #footer>
        <el-button @click="showPasswordDialog = false">取消</el-button>
        <el-button type="primary" @click="handleResetPassword">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { notifyError } from '@/api/request'
import { Plus } from '@element-plus/icons-vue'
import { getUsers, createUser, updateUser, resetPassword, toggleUserStatus, approveUser } from '@/api/user'
import { getTeams, TEAM_ROLE_OPTIONS } from '@/api/team'
import { formatDateTime } from '@/utils/common'
import Pagination from '@/components/Pagination.vue'
import AllTokensDialog from '@/components/users/AllTokensDialog.vue'

const users = ref([])
const showTokens = ref(false)
const teams = ref([])
const loading = ref(false)
const showUserDialog = ref(false)
const showPasswordDialog = ref(false)
const editingUser = ref(null)
const formRef = ref(null)
const passwordFormRef = ref(null)
const total = ref(0)
const currentPage = ref(1)
const pageSize = ref(10)
const targetUser = ref(null)
const approveVisible = ref(false)
const approveTarget = ref(null)
const approveForm = reactive({ team_id: null, role: 'viewer' })

const searchForm = reactive({
  username: '',
  team_id: null,
  status: null
})

const emptyUserForm = () => ({
  username: '',
  email: '',
  full_name: '',
  password: '',
  is_superuser: false,
  must_change_password: true,
  teams: [],
  active: true
})
const userForm = reactive(emptyUserForm())

const passwordForm = reactive({
  password: '',
  confirmPassword: ''
})

const statusLabel = (s) => ({ active: '启用', disabled: '禁用', pending: '待审批' }[s] || s)

const rules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  email: [
    // 可选，但填写则需为合法邮箱
    { type: 'email', message: '请输入有效的邮箱地址', trigger: 'blur' }
  ],
  password: [{ required: true, message: '密码至少 8 位', trigger: 'blur', min: 8 }]
}

const passwordRules = {
  password: [{ required: true, message: '密码至少 8 位', trigger: 'blur', min: 8 }],
  confirmPassword: [
    { required: true, message: '请再次输入密码', trigger: 'blur' },
    {
      validator: (rule, value, callback) => {
        if (value !== passwordForm.password) {
          callback(new Error('两次输入的密码不一致'))
        } else {
          callback()
        }
      },
      trigger: 'blur'
    }
  ]
}

onMounted(() => {
  loadTeams()
  loadUsers()
})

const loadTeams = async () => {
  try {
    teams.value = await getTeams()
  } catch (error) {
    console.error('加载团队列表失败', error)
  }
}

const loadUsers = async ({ page, size } = {}) => {
  try {
    loading.value = true
    const currentPageNum = page || currentPage.value
    const pageSizeNum = size || pageSize.value
    const skip = (currentPageNum - 1) * pageSizeNum

    const params = { skip, limit: pageSizeNum }
    if (searchForm.username) params.username = searchForm.username
    if (searchForm.team_id) params.team_id = searchForm.team_id
    if (searchForm.status) params.status = searchForm.status
    const response = await getUsers(params)
    users.value = response.items || []
    total.value = response.total || 0

    currentPage.value = currentPageNum
    pageSize.value = pageSizeNum
  } catch (error) {
    notifyError(error, '加载用户列表失败')
  } finally {
    loading.value = false
  }
}

const resetSearch = () => {
  Object.assign(searchForm, { username: '', team_id: null, status: null })
  loadUsers({ page: 1 })
}

const showCreateDialog = () => {
  editingUser.value = null
  Object.assign(userForm, emptyUserForm())
  showUserDialog.value = true
}

const showEditDialog = (row) => {
  editingUser.value = row
  Object.assign(userForm, {
    ...emptyUserForm(),
    username: row.username,
    email: row.email,
    full_name: row.full_name,
    is_superuser: row.is_superuser,
    teams: (row.teams || []).map(t => ({ team_id: t.id, role: t.role })),
    active: row.status === 'active'
  })
  showUserDialog.value = true
}

const handleSubmit = async () => {
  try {
    await formRef.value.validate()

    // 邮箱可选：空串转 null，避免后端格式校验 422
    const email = userForm.email?.trim() || null
    const teamsPayload = userForm.teams.filter(t => t.team_id)

    if (editingUser.value) {
      await updateUser(editingUser.value.id, {
        email,
        full_name: userForm.full_name,
        status: userForm.active ? 'active' : 'disabled',
        is_superuser: userForm.is_superuser,
        teams: teamsPayload
      })
      ElMessage.success('更新成功')
    } else {
      await createUser({
        username: userForm.username,
        password: userForm.password,
        email,
        full_name: userForm.full_name,
        is_superuser: userForm.is_superuser,
        must_change_password: userForm.must_change_password,
        teams: teamsPayload
      })
      ElMessage.success('创建成功')
    }

    showUserDialog.value = false
    loadUsers()
  } catch (error) {
    if (error === false || error?.fields) return
    notifyError(error, '操作失败')
  }
}

const showApproveDialog = (row) => {
  approveTarget.value = row
  Object.assign(approveForm, { team_id: null, role: 'viewer' })
  approveVisible.value = true
}

const handleApprove = async () => {
  try {
    const body = approveForm.team_id ? { team_id: approveForm.team_id, role: approveForm.role } : {}
    await approveUser(approveTarget.value.id, body)
    ElMessage.success('已通过审批')
    approveVisible.value = false
    loadUsers()
  } catch (error) {
    notifyError(error, '审批失败')
  }
}

const showResetPasswordDialog = (row) => {
  targetUser.value = row
  passwordForm.password = ''
  passwordForm.confirmPassword = ''
  showPasswordDialog.value = true
}

const handleResetPassword = async () => {
  try {
    await passwordFormRef.value.validate()

    await resetPassword(targetUser.value.id, passwordForm.password)
    ElMessage.success('密码重置成功')
    showPasswordDialog.value = false
  } catch (error) {
    if (error === false || error?.fields) return
    notifyError(error, '密码重置失败')
  }
}

const handleToggleStatus = async (row) => {
  try {
    const action = row.status === 'active' ? '禁用' : '启用'
    await ElMessageBox.confirm(`确定要${action}用户 "${row.username}" 吗？`, '提示', {
      type: 'warning'
    })

    await toggleUserStatus(row.id)
    ElMessage.success(`${action}成功`)
    loadUsers()
  } catch (error) {
    if (error !== 'cancel') {
      notifyError(error, '操作失败')
    }
  }
}
</script>

<style scoped>
.team-rows {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
}

.team-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.header-actions {
  display: flex;
  gap: 8px;
}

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

.page-title h2 {
  font-size: 20px;
  font-weight: 600;
  color: var(--cp-text-primary);
}

.page-subtitle {
  font-size: 13px;
  color: var(--cp-text-secondary);
}

.users-card {
  margin-bottom: var(--cp-space-md);
  border-radius: var(--cp-radius-md);
  border: 1px solid var(--cp-border-light);
  box-shadow: var(--cp-shadow-1);
  transition: box-shadow var(--cp-motion-base) var(--cp-ease-out);
}

.users-card:hover {
  box-shadow: var(--cp-shadow-2);
}

.search-form :deep(.el-form-item) {
  margin-bottom: 0;
}

.username-cell {
  font-weight: 500;
  color: var(--cp-text-primary);
}

/* 状态 Pill（脉冲点，与 Profile 页一致） */
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  padding: 3px 10px;
  border-radius: 999px;
}

.status-pill.is-on {
  color: var(--cp-success);
  background: rgba(34, 197, 94, 0.1);
}

.status-pill.is-off {
  color: var(--cp-danger);
  background: rgba(239, 68, 68, 0.08);
}

.pill-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.status-pill.is-on .pill-dot {
  animation: pill-pulse 2s infinite;
}

@keyframes pill-pulse {
  0% { box-shadow: 0 0 0 0 rgba(34, 197, 94, 0.4); }
  70% { box-shadow: 0 0 0 6px rgba(34, 197, 94, 0); }
  100% { box-shadow: 0 0 0 0 rgba(34, 197, 94, 0); }
}
</style>
