<template>
  <el-dialog v-model="visible" title="批量安装 Agent v1" width="680px" :close-on-click-modal="false" @open="onOpen">
    <template v-if="!results.length">
      <el-alert type="info" :closable="false" show-icon style="margin-bottom: 12px"
                title="经各服务器的管理通道（SSH）在后台安装：专用用户 crawlo-agent、systemd 托管、令牌文件 0600。每台一个作业，进度在服务器详情里查看。" />
      <el-form label-width="110px">
        <el-form-item label="服务器">
          <el-select v-model="selected" multiple filterable placeholder="选择服务器（需已配置管理通道）" style="width: 100%">
            <el-option v-for="s in servers" :key="s.id" :value="s.id" :disabled="!s.has_access || s.admin_state === 'disabled'"
                       :label="`${s.name}（${s.host}）${s.has_access ? '' : ' - 未配置管理通道'}`" />
          </el-select>
        </el-form-item>
        <el-form-item label="控制面地址">
          <el-input v-model="serverUrl" placeholder="Agent 连接的地址，如 https://pilot.example.com" />
        </el-form-item>
        <el-form-item label="停用旧 Agent">
          <el-switch v-model="stopLegacy" />
          <span class="hint">安装成功后执行 systemctl disable --now crawlo-agent</span>
        </el-form-item>
      </el-form>
    </template>
    <el-table v-else :data="results" border size="small">
      <el-table-column prop="server_name" label="服务器" min-width="140" />
      <el-table-column label="结果" width="90">
        <template #default="{ row }">
          <el-tag size="small" :type="row.success ? 'success' : 'danger'">{{ row.success ? '已创建' : '失败' }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="message" label="说明" min-width="220" show-overflow-tooltip />
    </el-table>
    <template #footer>
      <el-button @click="visible = false">关闭</el-button>
      <el-button v-if="!results.length" type="primary" :loading="submitting" :disabled="!selected.length" @click="submit">
        开始安装（{{ selected.length }}）
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { notifyError } from '@/api/request'
import { batchDeployAgent } from '@/api/server'

const visible = defineModel({ type: Boolean, default: false })
defineProps({ servers: { type: Array, default: () => [] } })
const emit = defineEmits(['done'])

const selected = ref([])
const serverUrl = ref('')
const stopLegacy = ref(false)
const results = ref([])
const submitting = ref(false)

const onOpen = () => {
  selected.value = []
  results.value = []
  stopLegacy.value = false
  serverUrl.value = window.location.origin
}

const submit = async () => {
  submitting.value = true
  try {
    const res = await batchDeployAgent({ server_ids: selected.value, server_url: serverUrl.value })
    results.value = res.results || []
    ElMessage.success('安装作业已创建，在服务器详情查看进度')
    emit('done')
  } catch (error) {
    notifyError(error, '创建安装作业失败')
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.hint {
  margin-left: 10px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>
