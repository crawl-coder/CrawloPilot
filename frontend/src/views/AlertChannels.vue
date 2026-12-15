<template>
  <div class="alert-channels">
    <div class="page-header">
      <h3>通知渠道</h3>
      <div class="filters">
        <el-select v-model="filters.team_id" clearable placeholder="全部团队" size="small" style="width: 150px" @change="loadChannels">
          <el-option v-for="t in teamOptions" :key="t.id" :label="t.name" :value="t.id" />
        </el-select>
        <el-button size="small" @click="loadChannels">刷新</el-button>
        <el-button v-if="canWrite" type="primary" size="small" @click="openCreate">新建渠道</el-button>
      </div>
    </div>

    <el-table v-loading="loading" :data="channels" stripe>
      <el-table-column prop="name" label="名称" min-width="140" />
      <el-table-column label="类型" width="110">
        <template #default="{ row }">
          <el-tag size="small">{{ typeLabel(row.channel_type) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="归属" width="140">
        <template #default="{ row }">
          {{ row.team_id ? teamName(row.team_id) : '平台级' }}
        </template>
      </el-table-column>
      <el-table-column label="配置摘要" min-width="220" show-overflow-tooltip>
        <template #default="{ row }">{{ configSummary(row) }}</template>
      </el-table-column>
      <el-table-column label="密钥" width="130">
        <template #default="{ row }">
          <el-tag v-if="row.has_secret" type="warning" size="small">已设加签密钥</el-tag>
          <el-tag v-if="row.has_password" type="warning" size="small">已设 SMTP 密码</el-tag>
          <span v-if="!row.has_secret && !row.has_password" class="muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="启用" width="80">
        <template #default="{ row }">
          <el-switch :model-value="row.enabled" :disabled="!canEdit(row)" @change="toggleChannel(row)" />
        </template>
      </el-table-column>
      <el-table-column label="操作" width="220" fixed="right">
        <template #default="{ row }">
          <template v-if="canEdit(row)">
            <el-button size="small" type="success" plain :loading="testingId === row.id" @click="handleTest(row)">测试发送</el-button>
            <el-button size="small" @click="openEdit(row)">编辑</el-button>
            <el-button size="small" type="danger" @click="handleDelete(row)">删除</el-button>
          </template>
          <span v-else class="muted">只读</span>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="dialogVisible" :title="editingId ? '编辑通知渠道' : '新建通知渠道'" width="560px">
      <el-form :model="form" label-width="110px">
        <el-form-item label="渠道名称" required>
          <el-input v-model="form.name" />
        </el-form-item>
        <el-form-item label="渠道类型" required>
          <el-select v-model="form.channel_type" style="width: 100%" @change="onTypeChange">
            <el-option v-for="t in channelTypes" :key="t.value" :label="t.label" :value="t.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="归属" required>
          <el-select v-model="form.team_id" style="width: 100%">
            <el-option v-for="t in formTeamOptions" :key="t.id" :label="t.name" :value="t.id" />
          </el-select>
          <div class="form-hint">平台级渠道仅管理员可创建和使用</div>
        </el-form-item>

        <template v-if="['dingtalk', 'feishu', 'wecom'].includes(form.channel_type)">
          <el-form-item label="Webhook URL" :required="!editingId">
            <el-input v-model="form.webhook_url" :placeholder="urlPlaceholder" clearable />
            <div v-if="editingId" class="form-hint">当前：{{ editingHint }}（留空保持不变）</div>
          </el-form-item>
          <el-form-item v-if="form.channel_type !== 'wecom'" label="加签密钥">
            <el-input v-model="form.secret" type="password" show-password :placeholder="secretPlaceholder" clearable />
            <div class="form-hint">只写不读；编辑时留空保持原密钥</div>
          </el-form-item>
        </template>

        <template v-if="form.channel_type === 'webhook'">
          <el-form-item label="Webhook URL" :required="!editingId">
            <el-input v-model="form.url" :placeholder="urlPlaceholder" clearable />
            <div v-if="editingId" class="form-hint">当前：{{ editingHint }}（留空保持不变）</div>
          </el-form-item>
          <el-form-item label="HMAC 密钥">
            <el-input v-model="form.secret" type="password" show-password :placeholder="secretPlaceholder" clearable />
            <div class="form-hint">请求头 X-CrawloPilot-Signature: sha256=&lt;HMAC-SHA256(body, secret)&gt;</div>
          </el-form-item>
        </template>

        <template v-if="form.channel_type === 'email'">
          <el-form-item label="SMTP 主机" required>
            <el-input v-model="form.host" placeholder="smtp.example.com" />
          </el-form-item>
          <el-form-item label="SMTP 端口">
            <el-input-number v-model="form.port" :min="1" :max="65535" />
          </el-form-item>
          <el-form-item label="用户名">
            <el-input v-model="form.username" autocomplete="off" />
          </el-form-item>
          <el-form-item label="SMTP 密码">
            <el-input v-model="form.password" type="password" show-password :placeholder="passwordPlaceholder" clearable />
            <div class="form-hint">只写不读；编辑时留空保持原密码</div>
          </el-form-item>
          <el-form-item label="发件人" required>
            <el-input v-model="form.from_addr" placeholder="from@example.com" />
          </el-form-item>
          <el-form-item label="收件人" required>
            <el-input v-model="form.to_addrs" placeholder="a@example.com, b@example.com" />
            <div class="form-hint">多个收件人用逗号分隔</div>
          </el-form-item>
          <el-form-item label="加密方式">
            <el-checkbox v-model="form.use_starttls">STARTTLS</el-checkbox>
            <el-checkbox v-model="form.use_ssl">SSL/TLS</el-checkbox>
          </el-form-item>
        </template>

        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="handleSubmit">{{ editingId ? '保存' : '创建' }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { notifyError } from '@/api/request'
import { useUserStore } from '@/stores/user'
import {
  getAlertChannels, createAlertChannel, updateAlertChannel,
  deleteAlertChannel, testAlertChannel,
} from '@/api/alert'

const userStore = useUserStore()
const canWrite = computed(() => userStore.canAny('alert:write'))
const teamOptions = computed(() => userStore.teams || [])
const channelTypes = [
  { value: 'dingtalk', label: '钉钉' },
  { value: 'feishu', label: '飞书' },
  { value: 'wecom', label: '企业微信' },
  { value: 'email', label: '邮件' },
  { value: 'webhook', label: '通用 Webhook' },
]

const channels = ref([])
const loading = ref(false)
const saving = ref(false)
const testingId = ref(null)
const filters = reactive({ team_id: userStore.currentTeamId || null })

const teamName = (id) => teamOptions.value.find(t => Number(t.id) === Number(id))?.name || `团队#${id}`
const typeLabel = (v) => channelTypes.find(t => t.value === v)?.label || v

const configSummary = (row) => {
  const c = row.config || {}
  if (row.channel_type === 'email') {
    const to = Array.isArray(c.to_addrs) ? c.to_addrs.join(', ') : (c.to_addrs || '')
    return `${c.host || '-'}:${c.port || '-'}${c.use_ssl ? ' (SSL)' : c.use_starttls ? ' (STARTTLS)' : ''} → ${to}`
  }
  return c.webhook_url || c.url || row.webhook_url || '-'
}

const canEdit = (row) => (row?.team_id ? userStore.can('alert:write', row.team_id) : userStore.can('platform:alerts'))

const loadChannels = async () => {
  loading.value = true
  try {
    const params = {}
    if (filters.team_id) params.team_id = filters.team_id
    const res = await getAlertChannels(params)
    channels.value = Array.isArray(res) ? res : (res.items || [])
  } catch (e) {
    notifyError(e, '加载通知渠道失败')
  } finally {
    loading.value = false
  }
}

const defaultForm = () => {
  const tid = userStore.currentTeamId || teamOptions.value[0]?.id || (userStore.isAdmin ? 0 : null)
  return {
    name: '',
    channel_type: 'dingtalk',
    team_id: tid,
    webhook_url: '',
    url: '',
    secret: '',
    host: '',
    port: 587,
    username: '',
    password: '',
    from_addr: '',
    to_addrs: '',
    use_ssl: false,
    use_starttls: false,
    enabled: true,
  }
}
const form = reactive(defaultForm())
const dialogVisible = ref(false)
const editingId = ref(null)
const editingRow = ref(null)

const formTeamOptions = computed(() => {
  const opts = [...teamOptions.value]
  if (userStore.isAdmin) opts.push({ id: 0, name: '平台级（管理员）' })
  return opts
})
const editingHint = computed(() => {
  if (!editingRow.value) return ''
  const c = editingRow.value.config || {}
  return c.webhook_url || c.url || editingRow.value.webhook_url || '-'
})
const urlPlaceholder = computed(() => editingId.value ? '留空保持不变' : 'https://...')
const secretPlaceholder = computed(() => {
  if (!editingId.value) return '可选：加签 / HMAC 密钥'
  return editingRow.value?.has_secret ? '已设置，留空保持不变' : '未设置（可选）'
})
const passwordPlaceholder = computed(() => {
  if (!editingId.value) return 'SMTP 密码（若需要登录）'
  return editingRow.value?.has_password ? '已设置，留空保持不变' : '未设置'
})

const onTypeChange = () => {
  form.webhook_url = ''
  form.url = ''
  form.secret = ''
  if (form.channel_type === 'email' && !form.port) form.port = 587
}

const openCreate = () => {
  editingId.value = null
  editingRow.value = null
  Object.assign(form, defaultForm())
  dialogVisible.value = true
}

const openEdit = (row) => {
  editingId.value = row.id
  editingRow.value = row
  const c = row.config || {}
  Object.assign(form, defaultForm(), {
    name: row.name,
    channel_type: row.channel_type,
    team_id: row.team_id === null ? 0 : row.team_id,
    webhook_url: '',
    url: '',
    secret: '',
    host: c.host || '',
    port: c.port || (c.use_ssl ? 465 : 587),
    username: c.username || '',
    password: '',
    from_addr: c.from_addr || '',
    to_addrs: Array.isArray(c.to_addrs) ? c.to_addrs.join(', ') : (c.to_addrs || ''),
    use_ssl: !!c.use_ssl,
    use_starttls: !!c.use_starttls,
    enabled: !!row.enabled,
  })
  dialogVisible.value = true
}

const buildConfig = () => {
  const config = {}
  if (['dingtalk', 'feishu', 'wecom'].includes(form.channel_type)) {
    if (form.webhook_url) config.webhook_url = form.webhook_url
    if (form.channel_type !== 'wecom' && form.secret) config.secret = form.secret
  } else if (form.channel_type === 'webhook') {
    if (form.url) config.url = form.url
    if (form.secret) config.secret = form.secret
  } else if (form.channel_type === 'email') {
    config.host = form.host
    config.port = Number(form.port) || 25
    config.username = form.username || null
    config.from_addr = form.from_addr
    config.to_addrs = (form.to_addrs || '').split(',').map(s => s.trim()).filter(Boolean)
    config.use_ssl = !!form.use_ssl
    config.use_starttls = !!form.use_starttls
    if (form.password) config.password = form.password
  }
  return config
}

const handleSubmit = async () => {
  if (!form.name) { ElMessage.warning('请填写渠道名称'); return }
  if (form.team_id === null || form.team_id === undefined) { ElMessage.warning('请选择归属团队'); return }
  if (!editingId.value) {
    if (['dingtalk', 'feishu', 'wecom'].includes(form.channel_type) && !form.webhook_url) {
      ElMessage.warning('请填写 Webhook URL'); return
    }
    if (form.channel_type === 'webhook' && !form.url) { ElMessage.warning('请填写 Webhook URL'); return }
    if (form.channel_type === 'email' && (!form.host || !form.from_addr || !form.to_addrs)) {
      ElMessage.warning('请填写 SMTP 主机、发件人与收件人'); return
    }
  }
  saving.value = true
  try {
    const payload = {
      name: form.name,
      channel_type: form.channel_type,
      team_id: form.team_id === 0 ? null : form.team_id,
      config: buildConfig(),
      enabled: form.enabled,
    }
    if (editingId.value) {
      await updateAlertChannel(editingId.value, payload)
      ElMessage.success('渠道已更新')
    } else {
      await createAlertChannel(payload)
      ElMessage.success('渠道已创建')
    }
    dialogVisible.value = false
    loadChannels()
  } catch (e) {
    notifyError(e, '保存渠道失败')
  } finally {
    saving.value = false
  }
}

const toggleChannel = async (row) => {
  const next = !row.enabled
  try {
    await updateAlertChannel(row.id, { enabled: next })
    row.enabled = next
  } catch (e) {
    notifyError(e, '切换启用状态失败')
  }
}

const handleTest = async (row) => {
  testingId.value = row.id
  try {
    const res = await testAlertChannel(row.id)
    if (res.success) ElMessage.success(res.detail || '测试通知已发送')
    else ElMessage.error(`测试发送失败：${res.detail || '未知错误'}`)
  } catch (e) {
    notifyError(e, '测试发送失败')
  } finally {
    testingId.value = null
  }
}

const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(`确认删除渠道「${row.name}」？规则上的绑定也会移除。`, '提示', { type: 'warning' })
  } catch { return }
  try {
    await deleteAlertChannel(row.id)
    ElMessage.success('渠道已删除')
    loadChannels()
  } catch (e) { notifyError(e, '删除失败') }
}

onMounted(async () => {
  if (!userStore.user) {
    try { await userStore.fetchUser() } catch (e) { /* 拦截器处理 */ }
  }
  await loadChannels()
})
</script>

<style scoped>
.alert-channels { padding: 4px; }
.page-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; flex-wrap: wrap; gap: 8px; }
.filters { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.form-hint { margin-left: 8px; color: #999; font-size: 12px; }
.muted { color: #999; }
</style>
