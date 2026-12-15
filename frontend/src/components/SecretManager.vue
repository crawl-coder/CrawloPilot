<template>
  <div class="secret-manager">
    <div class="sm-header">
      <div class="sm-title-wrap">
        <span class="sm-title">运行参数密钥</span>
        <span class="sm-sub">值加密存储、只写不读；在 env 中用 <code>secret:&lt;名称&gt;</code> 引用</span>
      </div>
      <div class="sm-actions">
        <el-radio-group v-if="projectId && teamId" v-model="viewScope" size="small" @change="load">
          <el-radio-button value="project">项目级</el-radio-button>
          <el-radio-button value="team">团队级</el-radio-button>
        </el-radio-group>
        <el-button size="small" :loading="loading" @click="load">刷新</el-button>
        <el-button v-if="canWriteCurrent" size="small" type="primary" @click="openCreate">
          <el-icon><Plus /></el-icon>新建密钥
        </el-button>
      </div>
    </div>

    <div class="sm-tip">
      <span v-if="viewScope === 'project'">当前显示项目级密钥；项目级同名密钥优先于团队级（引用 <code>secret:&lt;名称&gt;</code>）。</span>
      <span v-else>当前显示团队级密钥，团队内项目均可引用（引用 <code>secret:&lt;名称&gt;</code>）。</span>
    </div>

    <el-alert v-if="!canReadCurrent" type="warning" :closable="false" show-icon
              title="没有查看密钥的权限（需要 credential:read）" />

    <el-table v-else :data="list" v-loading="loading" size="small" border
              :empty-text="`暂无${viewScope === 'project' ? '项目级' : '团队级'}密钥`">
      <el-table-column prop="name" label="名称" min-width="150" />
      <el-table-column label="作用域" width="90">
        <template #default="{ row }">
          <el-tag size="small" :type="row.project_id ? 'primary' : 'info'" effect="plain">
            {{ row.project_id ? '项目级' : '团队级' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="值" width="100">
        <template #default="{ row }">
          <el-tag size="small" :type="row.has_value ? 'success' : 'warning'" effect="plain">
            {{ row.has_value ? '已设置' : '未设置' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="80">
        <template #default="{ row }">
          <el-tag size="small" :type="row.is_active ? 'success' : 'info'">
            {{ row.is_active ? '启用' : '停用' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="description" label="描述" min-width="150" show-overflow-tooltip>
        <template #default="{ row }">{{ row.description || '-' }}</template>
      </el-table-column>
      <el-table-column label="更新时间" width="175">
        <template #default="{ row }">{{ formatDateTime(row.updated_at || row.created_at) }}</template>
      </el-table-column>
      <el-table-column v-if="canWriteCurrent" label="操作" width="210" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openEdit(row)">编辑/改值</el-button>
          <el-button size="small" :type="row.is_active ? 'warning' : 'success'" plain @click="toggle(row)">
            {{ row.is_active ? '停用' : '启用' }}
          </el-button>
          <el-button size="small" type="danger" plain @click="remove(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="dialogVisible" :title="editing ? '编辑密钥' : '新建密钥'" width="500px"
               :close-on-click-modal="false" @closed="formRef?.resetFields()">
      <el-form ref="formRef" :model="form" :rules="rules" label-width="96px">
        <el-form-item label="名称" prop="name">
          <el-input v-model="form.name" placeholder="如 WEBSITE_PASSWORD（不含空白与冒号）" maxlength="128" />
        </el-form-item>
        <el-form-item :label="editing ? '新值' : '值'" prop="value">
          <el-input
            v-model="form.value"
            type="password"
            show-password
            autocomplete="new-password"
            :placeholder="editing ? '留空保持原值（只写不读，不会回显）' : '请输入密钥值（只写不读）'"
          />
          <div class="sm-form-tip">密钥值只写不读，保存后不会回显；env 中写 <code>secret:{{ form.name || '名称' }}</code> 引用。</div>
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="form.description" type="textarea" :rows="2" placeholder="用途说明，可选" />
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.is_active" />
        </el-form-item>
        <el-form-item v-if="!editing" label="作用域">
          <el-tag size="small" effect="plain">{{ viewScope === 'project' ? '项目级' : '团队级' }}</el-tag>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="handleSave">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, ref, reactive, onMounted, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import { getSecrets, createSecret, updateSecret, deleteSecret } from '@/api/secret'
import { useUserStore } from '@/stores/user'
import { formatDateTime } from '@/utils/common'

const props = defineProps({
  teamId: { type: [Number, String], default: null },
  projectId: { type: [Number, String], default: null }
})

const userStore = useUserStore()
const loading = ref(false)
const saving = ref(false)
const list = ref([])
const viewScope = ref(props.projectId ? 'project' : 'team')
const dialogVisible = ref(false)
const editing = ref(null)
const formRef = ref(null)
const form = reactive({ name: '', value: '', description: '', is_active: true })

const numericTeamId = computed(() => (props.teamId ? Number(props.teamId) : null))

const canReadCurrent = computed(() => {
  if (numericTeamId.value) return userStore.can('credential:read', numericTeamId.value)
  return userStore.canAny('credential:read')
})

const canWriteCurrent = computed(() => {
  if (numericTeamId.value) return userStore.can('credential:write', numericTeamId.value)
  return userStore.canAny('credential:write')
})

const rules = {
  name: [
    { required: true, message: '请输入密钥名称', trigger: 'blur' },
    {
      validator: (rule, value, callback) => {
        const v = (value || '').trim()
        if (!v) return callback()
        if (/[\s:]/.test(v)) return callback(new Error('密钥名称不能包含空白或冒号'))
        callback()
      },
      trigger: 'blur'
    }
  ],
  value: [
    {
      validator: (rule, value, callback) => {
        if (!editing.value && !value) return callback(new Error('请输入密钥值'))
        callback()
      },
      trigger: 'blur'
    }
  ]
}

const load = async () => {
  if (!canReadCurrent.value) {
    list.value = []
    return
  }
  loading.value = true
  try {
    const params = { include_inactive: true }
    if (viewScope.value === 'project' && props.projectId) params.project_id = props.projectId
    else params.team_id = props.teamId
    const res = await getSecrets(params)
    list.value = Array.isArray(res) ? res : (res?.items || [])
  } catch (error) {
    list.value = []
    notifyError(error, '加载密钥失败')
  } finally {
    loading.value = false
  }
}

const openCreate = () => {
  editing.value = null
  Object.assign(form, { name: '', value: '', description: '', is_active: true })
  dialogVisible.value = true
}

const openEdit = (row) => {
  editing.value = row
  Object.assign(form, {
    name: row.name,
    value: '',
    description: row.description || '',
    is_active: !!row.is_active
  })
  dialogVisible.value = true
}

const handleSave = async () => {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return
  saving.value = true
  try {
    const name = form.name.trim()
    if (editing.value) {
      const payload = {
        name,
        description: form.description?.trim() ? form.description.trim() : null,
        is_active: !!form.is_active
      }
      if (form.value) payload.value = form.value
      await updateSecret(editing.value.id, payload)
      ElMessage.success('密钥已更新')
    } else {
      const payload = {
        name,
        value: form.value,
        description: form.description?.trim() || null,
        is_active: !!form.is_active
      }
      if (viewScope.value === 'project') payload.project_id = Number(props.projectId)
      else payload.team_id = Number(props.teamId)
      await createSecret(payload)
      ElMessage.success('密钥已创建')
    }
    dialogVisible.value = false
    await load()
  } catch (error) {
    notifyError(error, '保存失败')
  } finally {
    saving.value = false
  }
}

const toggle = async (row) => {
  const action = row.is_active ? '停用' : '启用'
  try {
    await ElMessageBox.confirm(`确定${action}密钥「${row.name}」？`, '确认', { type: 'warning' })
  } catch {
    return
  }
  try {
    await updateSecret(row.id, { is_active: !row.is_active })
    ElMessage.success(`已${action}`)
    await load()
  } catch (error) {
    notifyError(error, `${action}失败`)
  }
}

const remove = async (row) => {
  try {
    await ElMessageBox.confirm(`确定删除密钥「${row.name}」？删除后引用它的 env 将无法解析。`, '删除确认', { type: 'warning' })
  } catch {
    return
  }
  try {
    await deleteSecret(row.id)
    ElMessage.success('删除成功')
    await load()
  } catch (error) {
    notifyError(error, '删除失败')
  }
}

watch(() => props.projectId, (val) => {
  viewScope.value = val ? 'project' : 'team'
  load()
})
watch(() => props.teamId, load)

onMounted(load)

defineExpose({ reload: load })
</script>

<style scoped>
.secret-manager {
  width: 100%;
}
.sm-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}
.sm-title-wrap {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}
.sm-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--cp-text-primary, #303133);
}
.sm-sub {
  font-size: 12px;
  color: var(--cp-text-secondary, #909399);
}
.sm-sub code,
.sm-tip code,
.sm-form-tip code {
  background: var(--cp-page-bg, #f5f7fa);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}
.sm-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.sm-tip {
  font-size: 12px;
  color: var(--cp-text-secondary, #909399);
  margin-bottom: 12px;
}
.sm-form-tip {
  margin-top: 4px;
  font-size: 12px;
  color: var(--cp-text-secondary, #909399);
  line-height: 1.5;
}
</style>
