<template>
  <el-dialog v-model="visible" title="上传新版本" width="560px" :close-on-click-modal="false" @open="resetUpload" @closed="resetUpload">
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
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="uploading" :disabled="!uploadFile" @click="submitUpload">上传</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
// 上传新版本代码包（生成不可变版本，需在「版本」页发布）；成功后触发 uploaded(revision)
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { UploadFilled } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import { uploadRevision } from '@/api/revision'

const props = defineProps({
  projectId: { type: [String, Number], required: true }
})
const emit = defineEmits(['uploaded'])
const visible = defineModel({ type: Boolean, default: false })

const uploadFile = ref(null)
const uploadFileList = ref([])
const uploadMessage = ref('')
const uploadProgress = ref(0)
const uploading = ref(false)
const acceptExts = ['.zip', '.tar', '.tar.gz', '.tgz', '.tar.bz2']
const MAX_UPLOAD_BYTES = 100 * 1024 * 1024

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
    const res = await uploadRevision(props.projectId, {
      file: uploadFile.value,
      message: uploadMessage.value.trim() || undefined,
      onProgress: (p) => { uploadProgress.value = p }
    })
    const rev = res?.revision || res
    ElMessage.success(`上传成功${rev?.seq ? `，生成版本 #${rev.seq}` : ''}；请在「版本」页发布为当前版本`)
    visible.value = false
    emit('uploaded', rev)
  } catch (error) {
    notifyError(error, '上传失败')
  } finally {
    uploading.value = false
  }
}
</script>

<style scoped>
.dialog-tip {
  font-size: 12px;
  line-height: 1.7;
}
.dialog-tip code {
  background: var(--cp-page-bg, #f5f7fa);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}
</style>
