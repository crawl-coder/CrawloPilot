<template>
  <el-card shadow="hover">
    <template #header>
      <div class="head">
        <span>管理通道（SSH）</span>
        <span class="sub">只用于安装 / 升级 / 诊断 Agent，不执行任务</span>
      </div>
    </template>
    <el-form :model="form" label-width="90px" size="small">
      <el-form-item label="主机">
        <el-input v-model="form.host" :placeholder="`留空 = ${serverHost}`" />
      </el-form-item>
      <el-form-item label="端口 / 用户">
        <el-input-number v-model="form.port" :min="1" :max="65535" controls-position="right" style="width: 120px" />
        <el-input v-model="form.user" placeholder="root；非 root 需免密 sudo" style="width: 200px; margin-left: 8px" />
      </el-form-item>
      <el-form-item label="认证">
        <el-radio-group v-model="form.auth_type">
          <el-radio value="key">私钥</el-radio>
          <el-radio value="password">口令</el-radio>
        </el-radio-group>
        <el-tag v-if="access?.has_secret" size="small" type="success" effect="plain" style="margin-left: 10px">已保存{{ access.auth_type === 'key' ? '私钥' : '口令' }}</el-tag>
      </el-form-item>
      <el-form-item :label="form.auth_type === 'key' ? '私钥' : '口令'">
        <el-input v-if="form.auth_type === 'key'" v-model="form.secret" type="textarea" :rows="3"
                  :placeholder="access?.has_secret ? '留空 = 不修改（已保存的内容不会回显）' : '-----BEGIN OPENSSH PRIVATE KEY-----'" />
        <el-input v-else v-model="form.secret" type="password" show-password
                  :placeholder="access?.has_secret ? '留空 = 不修改' : '口令'" />
      </el-form-item>
      <el-form-item label="主机指纹">
        <span class="mono">{{ access?.host_key_fingerprint || '未记录（首次连接时记录）' }}</span>
        <el-checkbox v-if="access?.host_key_fingerprint" v-model="form.reset_fingerprint" style="margin-left: 10px">重新记录</el-checkbox>
      </el-form-item>
      <el-form-item>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
        <el-button v-if="access?.configured" type="danger" plain @click="remove">删除</el-button>
      </el-form-item>
    </el-form>
  </el-card>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { notifyError } from '@/api/request'
import { deleteServerAccess, getServerAccess, saveServerAccess } from '@/api/server'

const props = defineProps({
  serverId: { type: [String, Number], required: true },
  serverHost: { type: String, default: '' }
})
const emit = defineEmits(['changed'])

const access = ref(null)
const saving = ref(false)
const form = reactive({ host: '', port: 22, user: 'root', auth_type: 'key', secret: '', reset_fingerprint: false })

const load = async () => {
  try {
    access.value = await getServerAccess(props.serverId)
    Object.assign(form, {
      host: access.value.host || '', port: access.value.port || 22, user: access.value.user || 'root',
      auth_type: access.value.auth_type || 'key', secret: '', reset_fingerprint: false
    })
  } catch (error) {
    notifyError(error, '加载管理通道失败')
  }
}

const save = async () => {
  saving.value = true
  try {
    const body = { host: form.host || null, port: form.port, user: form.user, auth_type: form.auth_type,
      reset_fingerprint: form.reset_fingerprint }
    if (form.secret) body.secret = form.secret
    await saveServerAccess(props.serverId, body)
    ElMessage.success('管理通道已保存')
    await load()
    emit('changed')
  } catch (error) {
    notifyError(error, '保存失败')
  } finally {
    saving.value = false
  }
}

const remove = async () => {
  try {
    await ElMessageBox.confirm('删除管理通道？之后只能用一行安装命令安装 Agent。', '删除', { type: 'warning' })
    await deleteServerAccess(props.serverId)
    ElMessage.success('已删除')
    await load()
    emit('changed')
  } catch (error) {
    if (error !== 'cancel') notifyError(error, '删除失败')
  }
}

onMounted(load)
</script>

<style scoped>
.head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.sub {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.mono {
  font-family: var(--el-font-family-mono, monospace);
  font-size: 12px;
}
</style>
