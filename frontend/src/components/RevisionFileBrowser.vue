<template>
  <div class="revision-file-browser" v-loading="loading" :style="{ height }">
    <el-row :gutter="16" class="browser-row">
      <!-- 只读文件树 -->
      <el-col :xs="24" :sm="8" :md="6" class="tree-col">
        <div class="file-tree-container">
          <div class="tree-header">
            <span class="tree-title">版本文件（只读）</span>
            <el-button size="small" text :icon="Refresh" :loading="loading" @click="loadTree">刷新</el-button>
          </div>
          <div class="tree-scroll">
            <el-tree
              v-if="treeData.length"
              :data="treeData"
              :props="treeProps"
              node-key="path"
              :expand-on-click-node="false"
              @node-click="handleNodeClick"
            >
              <template #default="{ node, data }">
                <span class="custom-tree-node">
                  <el-icon v-if="data.type === 'directory'"><Folder /></el-icon>
                  <el-icon v-else><Document /></el-icon>
                  <span class="node-name" :title="data.path">{{ node.label }}</span>
                  <span v-if="data.type === 'file' && data.size != null" class="node-size">{{ fmtBytes(data.size) }}</span>
                </span>
              </template>
            </el-tree>
            <el-empty v-else-if="!loading" description="空代码包" :image-size="56" />
          </div>
        </div>
      </el-col>

      <!-- 文件内容（只读 + 语法高亮） -->
      <el-col :xs="24" :sm="16" :md="18" class="content-col">
        <div class="file-content-container" v-loading="contentLoading">
          <div class="content-header" v-if="currentFile">
            <div class="file-meta">
              <span class="file-name">{{ currentFile.path }}</span>
              <el-tag size="small" type="info">{{ languageLabel(currentFile.name) }}</el-tag>
              <span v-if="fileMeta.size != null" class="file-size">{{ fmtBytes(fileMeta.size) }}</span>
              <el-tag v-if="fileMeta.encoding && fileMeta.encoding !== 'utf-8'" size="small" type="warning">
                {{ fileMeta.encoding }}
              </el-tag>
            </div>
          </div>
          <div v-if="currentFile && !isBinary" class="code-preview">
            <div class="line-numbers">
              <span v-for="(_, index) in lineNumbers" :key="index">{{ index + 1 }}</span>
            </div>
            <div class="code-scroll">
              <!-- highlightedCode 为 highlight.js 输出（已转义）或 escapeHtml 回退，见 utils/codeHighlight.js -->
              <!-- eslint-disable-next-line vue/no-v-html -->
              <pre class="code-content"><code :class="'language-' + language(currentFile.name)" v-html="highlightedCode"></code></pre>
            </div>
          </div>
          <div v-else-if="currentFile && isBinary" class="binary-file">
            <el-empty :description="`二进制文件，无法预览（${fmtBytes(fileMeta.size || 0)}）`" />
          </div>
          <div v-else class="empty-content">
            <el-empty description="从左侧选择一个文件查看内容" :image-size="72" />
          </div>
        </div>
      </el-col>
    </el-row>
  </div>
</template>

<script setup>
import { computed, ref, watch, onMounted } from 'vue'
import { Refresh, Folder, Document } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import { getRevisionTree, getRevisionContent } from '@/api/revision'
import { highlightCode, getLanguage } from '@/utils/codeHighlight'
import { fmtBytes } from '@/utils/run'

const props = defineProps({
  projectId: { type: [Number, String], required: true },
  revisionId: { type: [Number, String], required: true },
  height: { type: String, default: '560px' }
})

const loading = ref(false)
const contentLoading = ref(false)
const treeData = ref([])
const currentFile = ref(null)
const fileContent = ref('')
const isBinary = ref(false)
const fileMeta = ref({ size: null, encoding: null })

const treeProps = { children: 'children', label: 'name' }

const language = (name) => getLanguage(name)
const languageLabel = (name) => {
  const lang = getLanguage(name)
  return lang === 'plaintext' ? '纯文本' : lang
}

const highlightedCode = computed(() => {
  if (!fileContent.value || !currentFile.value) return ''
  return highlightCode(fileContent.value, currentFile.value.name)
})

const lineNumbers = computed(() => {
  if (!fileContent.value) return []
  return fileContent.value.split('\n')
})

const loadTree = async () => {
  loading.value = true
  currentFile.value = null
  fileContent.value = ''
  try {
    const res = await getRevisionTree(props.projectId, props.revisionId)
    if (Array.isArray(res)) treeData.value = res
    else if (Array.isArray(res?.children)) treeData.value = res.children
    else treeData.value = []
  } catch (error) {
    treeData.value = []
    notifyError(error, '加载文件树失败')
  } finally {
    loading.value = false
  }
}

const handleNodeClick = async (data) => {
  if (data.type !== 'file') return
  currentFile.value = data
  contentLoading.value = true
  isBinary.value = false
  fileMeta.value = { size: data.size ?? null, encoding: null }
  try {
    const res = await getRevisionContent(props.projectId, props.revisionId, data.path)
    fileContent.value = res?.content ?? ''
    isBinary.value = !!res?.is_binary
    fileMeta.value = {
      size: res?.size ?? data.size ?? null,
      encoding: res?.encoding ?? null
    }
  } catch (error) {
    fileContent.value = ''
    notifyError(error, '加载文件内容失败')
  } finally {
    contentLoading.value = false
  }
}

watch(() => [props.projectId, props.revisionId], () => {
  loadTree()
})

onMounted(loadTree)

defineExpose({ loadTree })
</script>

<style scoped>
.revision-file-browser {
  min-height: 360px;
}

.browser-row {
  height: 100%;
}

.browser-row :deep(.el-col) {
  height: 100%;
}

.browser-row :deep(.el-col) + :deep(.el-col) {
  margin-top: 0;
}

@media (max-width: 768px) {
  .browser-row :deep(.el-col) {
    height: auto;
  }
  .tree-col {
    margin-bottom: 12px;
  }
  .file-content-container {
    min-height: 360px;
  }
}

.file-tree-container {
  height: 100%;
  border: 1px solid var(--cp-border-light, #e4e7ed);
  border-radius: 6px;
  overflow: hidden;
  background: var(--cp-card-bg, #fafafa);
  display: flex;
  flex-direction: column;
}

.tree-header {
  padding: 10px 12px;
  background: var(--cp-page-bg, #f5f7fa);
  border-bottom: 1px solid var(--cp-border-light, #e4e7ed);
  display: flex;
  align-items: center;
  justify-content: space-between;
  user-select: none;
  flex-shrink: 0;
}

.tree-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--cp-text-regular, #606266);
}

.tree-scroll {
  flex: 1;
  overflow: auto;
  padding: 4px 0;
}

.custom-tree-node {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 6px;
  padding-right: 8px;
  min-width: 0;
  font-size: 13px;
  color: var(--cp-text-primary, #303133);
}

.node-name {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.node-size {
  margin-left: auto;
  flex-shrink: 0;
  font-size: 11px;
  color: var(--cp-text-secondary, #909399);
}

.file-content-container {
  height: 100%;
  border: 1px solid var(--cp-border-light, #e4e7ed);
  border-radius: 6px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  background: var(--cp-card-bg, #fafafa);
}

.content-header {
  padding: 10px 14px;
  background: var(--cp-page-bg, #f5f7fa);
  border-bottom: 1px solid var(--cp-border-light, #e4e7ed);
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-shrink: 0;
}

.file-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-wrap: wrap;
}

.file-name {
  font-weight: 600;
  font-size: 13px;
  color: var(--cp-text-primary, #303133);
  word-break: break-all;
}

.file-size {
  font-size: 12px;
  color: var(--cp-text-secondary, #909399);
}

.code-preview {
  display: flex;
  flex: 1;
  overflow: auto;
  background: var(--cp-card-bg, #fafafa);
}

.line-numbers {
  padding: 16px 8px 16px 16px;
  background: var(--cp-page-bg, #f5f7fa);
  border-right: 1px solid var(--cp-border-light, #e4e7ed);
  user-select: none;
  text-align: right;
  flex-shrink: 0;
  align-self: flex-start;
  min-width: 36px;
  position: sticky;
  left: 0;
  z-index: 1;
}

.line-numbers span {
  display: block;
  color: #c0c4cc;
  font-family: 'Consolas', 'Monaco', 'Courier New', monospace;
  font-size: 13px;
  line-height: 1.6;
  min-height: 20.8px;
}

.code-scroll {
  flex: 1;
  min-width: 0;
  align-self: flex-start;
  overflow-x: auto;
  padding: 16px 20px;
}

.code-content {
  margin: 0;
  white-space: pre;
  background: transparent;
}

.code-content code {
  font-family: 'Consolas', 'Monaco', 'Courier New', monospace;
  font-size: 13px;
  line-height: 1.6;
  background: transparent;
  padding: 0;
}

.code-content :deep(.hljs) {
  background: transparent !important;
  padding: 0 !important;
  color: #303133;
}

.binary-file,
.empty-content {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
}
</style>
