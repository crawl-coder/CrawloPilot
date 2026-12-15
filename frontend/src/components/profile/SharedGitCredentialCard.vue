<template>
  <el-card class="profile-card cp-animate-in" shadow="never" v-loading="loading">
    <template #header>
      <div class="panel-header">
        <div class="panel-title">
          <span class="panel-icon icon-team"><el-icon><Connection /></el-icon></span>
          <h3>{{ scopedTeamId ? '团队 Git 凭据' : 'Git 凭据管理' }}</h3>
          <span class="panel-sub">
            {{ scopedTeamId ? '团队机器人账号 / Deploy Key（team 作用域）' : '平台 / 团队共享凭据（platform / team 作用域）' }}
          </span>
        </div>
        <el-button v-if="canWrite" type="primary" size="small" @click="openCreate">
          <el-icon><Plus /></el-icon>
          新建凭据
        </el-button>
      </div>
    </template>

    <div class="card-tip">
      凭据绑定 host 后只能用于该主机的仓库；创建项目时在代码源设置中选择可用凭据。凭据加密存储，密文不回显。
    </div>

    <div class="table-wrap">
      <el-table :data="list" style="min-width: 860px">
        <el-table-column prop="name" label="名称" min-width="140">
          <template #default="{ row }">
            <span class="cred-name">{{ row.name }}</span>
          </template>
        </el-table-column>
        <el-table-column label="作用域" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="row.scope === 'platform' ? 'primary' : 'success'" effect="plain">
              {{ scopeLabel(row.scope) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="!scopedTeamId" label="团队" width="120">
          <template #default="{ row }">{{ row.scope === 'team' ? teamName(row.team_id) : '-' }}</template>
        </el-table-column>
        <el-table-column prop="host" label="Host" min-width="130">
          <template #default="{ row }">
            <span v-if="row.host">{{ row.host }}</span>
            <span v-else class="muted">未绑定（仅管理员可用）</span>
          </template>
        </el-table-column>
        <el-table-column label="认证方式" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="row.auth_type === 'ssh' ? 'warning' : 'primary'" effect="plain">
              {{ row.auth_type === 'ssh' ? 'SSH密钥' : '密码/Token' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="username" label="用户名" min-width="110">
          <template #default="{ row }">{{ row.username || '-' }}</template>
        </el-table-column>
        <el-table-column prop="default_branch" label="默认分支" width="100">
          <template #default="{ row }">{{ row.default_branch || '-' }}</template>
        </el-table-column>
        <el-table-column label="状态" width="85">
          <template #default="{ row }">
            <el-tag size="small" :type="row.is_active ? 'success' : 'info'">
              {{ row.is_active ? '启用' : '停用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="canWrite" label="操作" width="220" fixed="right">
          <template #default="{ row }">
            <el-button size="small" @click="openEdit(row)">编辑</el-button>
            <el-button
              size="small"
              :type="row.is_active ? 'warning' : 'success'"
              plain
              @click="toggle(row)"
            >
              {{ row.is_active ? '停用' : '启用' }}
            </el-button>
            <el-button size="small" type="danger" plain @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无共享凭据" :image-size="80" />
        </template>
      </el-table>
    </div>

    <el-dialog
      v-model="dialogVisible"
      :title="editing ? '编辑 Git 凭据' : '新建 Git 凭据'"
      width="600px"
      :close-on-click-modal="false"
      @closed="handleDialogClosed"
    >
      <el-form ref="formRef" :model="form" :rules="rules" label-width="110px">
        <el-form-item label="名称" prop="name">
          <el-input v-model="form.name" placeholder="如：GitLab 只读机器人" maxlength="128" />
        </el-form-item>

        <el-form-item label="作用域" prop="scope">
          <el-radio-group v-model="form.scope" :disabled="!!scopedTeamId">
            <el-radio value="platform">平台（仅管理员可用）</el-radio>
            <el-radio value="team">团队</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="form.scope === 'team'" label="所属团队" prop="team_id">
          <el-select v-model="form.team_id" placeholder="选择团队" style="width: 100%"
                     :disabled="!!scopedTeamId" filterable>
            <el-option v-for="t in allTeams()" :key="t.id" :label="t.name" :value="t.id" />
          </el-select>
        </el-form-item>

        <el-form-item label="Host" prop="host">
          <el-input v-model="form.host" placeholder="如 github.com / git.example.com（只填主机名）" />
          <div class="form-tip">凭据只能用于该主机的仓库（host 必须与仓库主机一致）；留空仅平台管理员可用。</div>
        </el-form-item>

        <el-form-item label="认证方式" prop="auth_type">
          <el-radio-group v-model="form.auth_type">
            <el-radio value="password">密码/Token</el-radio>
            <el-radio value="ssh">SSH密钥</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item label="用户名">
          <el-input v-model="form.username" placeholder="Git 用户名" />
        </el-form-item>

        <template v-if="form.auth_type === 'password'">
          <el-form-item label="密码/Token" prop="password">
            <el-input
              v-model="form.password"
              type="password"
              show-password
              autocomplete="new-password"
              :placeholder="editing?.has_password ? '已配置，留空保持不变' : '请输入密码或访问令牌'"
            />
          </el-form-item>
        </template>

        <template v-if="form.auth_type === 'ssh'">
          <el-form-item label="SSH私钥" prop="ssh_key">
            <SecureTextarea
              v-model="form.ssh_key"
              :rows="4"
              :placeholder="editing?.has_ssh_key ? '已配置，留空保持不变' : '-----BEGIN OPENSSH PRIVATE KEY-----'"
            />
          </el-form-item>
          <el-form-item label="私钥口令">
            <el-input
              v-model="form.passphrase"
              type="password"
              show-password
              autocomplete="new-password"
              :placeholder="editing?.has_passphrase ? '已配置，留空保持不变' : '可选'"
            />
          </el-form-item>
        </template>

        <el-form-item label="默认分支">
          <el-input v-model="form.default_branch" placeholder="可选，如 main" />
        </el-form-item>

        <el-form-item label="描述">
          <el-input v-model="form.description" placeholder="用途说明，可选" />
        </el-form-item>

        <el-form-item label="启用">
          <el-switch v-model="form.is_active" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="handleSave">保存</el-button>
      </template>
    </el-dialog>
  </el-card>
</template>

<script setup>
import { ref, reactive, computed, onMounted, watch } from 'vue'
import { Plus, Connection } from '@element-plus/icons-vue'
import { useSharedGitCredential } from '@/composables/useSharedGitCredential'
import { useUserStore } from '@/stores/user'
import SecureTextarea from './SecureTextarea.vue'

const props = defineProps({
  scopedTeamId: { type: [Number, String], default: null }
})

const userStore = useUserStore()
const scopedTeamId = computed(() => (props.scopedTeamId ? Number(props.scopedTeamId) : null))

const {
  list, teams, loading, dialogVisible, saving, editing, form,
  allTeams, load, loadTeams, openCreate, openEdit, save, toggle, remove
} = useSharedGitCredential({
  scopedTeamId,
  allTeams: () => userStore.teams
})

const formRef = ref(null)

const canWrite = computed(() => {
  if (scopedTeamId.value) return userStore.can('credential:write', scopedTeamId.value) || userStore.can('platform:credentials')
  return userStore.isAdmin && userStore.can('platform:credentials')
})

const scopeLabel = (scope) => ({ platform: '平台', team: '团队', personal: '个人' }[scope || 'platform'] || scope)
const teamName = (id) => {
  const found = allTeams().find((t) => t.id === id) ||
    userStore.teams.find((t) => t.id === id)
  return found?.name || (id ? `#${id}` : '-')
}

const rules = computed(() => ({
  name: [{ required: true, message: '请输入凭据名称', trigger: 'blur' }],
  scope: [{ required: true, message: '请选择作用域', trigger: 'change' }],
  team_id: [{
    validator: (rule, value, callback) => {
      if (form.scope === 'team' && !value) return callback(new Error('请选择团队'))
      callback()
    },
    trigger: 'change'
  }],
  auth_type: [{ required: true, message: '请选择认证方式', trigger: 'change' }],
  password: [{
    validator: (rule, value, callback) => {
      if (form.auth_type !== 'password') return callback()
      if (!value && !editing.value?.has_password) {
        return callback(new Error('请输入密码或访问令牌'))
      }
      callback()
    },
    trigger: 'blur'
  }],
  ssh_key: [{
    validator: (rule, value, callback) => {
      if (form.auth_type !== 'ssh') return callback()
      if (!value && !editing.value?.has_ssh_key) {
        return callback(new Error('请输入 SSH 私钥'))
      }
      callback()
    },
    trigger: 'blur'
  }]
}))

onMounted(async () => {
  await Promise.all([load(), loadTeams()])
})

watch(() => props.scopedTeamId, () => {
  load()
})

const handleSave = async () => {
  if (!canWrite.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return
  await save()
}

const handleDialogClosed = () => {
  formRef.value?.resetFields()
}
</script>

<style scoped>
@import './profile-shared.css';

.form-tip {
  margin-top: 4px;
  font-size: 12px;
  color: var(--cp-text-secondary);
  line-height: 1.5;
}

.muted {
  color: var(--cp-text-secondary);
  font-size: 12px;
}
</style>
