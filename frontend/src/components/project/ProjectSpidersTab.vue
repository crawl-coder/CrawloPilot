<template>
  <div class="project-spiders-tab">
    <div class="tab-toolbar">
      <div class="toolbar-left">
        <el-button :icon="Refresh" :loading="spidersLoading" @click="loadSpiders">刷新</el-button>
        <el-button
          v-can="{ perm: 'code:write', team: project?.team_id }"
          :loading="discovering"
          @click="handleDiscover"
        >
          立即发现
        </el-button>
        <el-button
          v-can="{ perm: 'spider:create', team: project?.team_id }"
          type="primary"
          @click="spiderDialogVisible = true"
        >
          <el-icon><Plus /></el-icon>登记爬虫
        </el-button>
      </div>
      <span class="toolbar-hint">爬虫由当前版本的静态发现产生；手工登记只需名称</span>
    </div>

    <el-card shadow="never">
      <el-table :data="spiders" v-loading="spidersLoading" border size="small" empty-text="暂无爬虫，点击「立即发现」扫描当前版本">
        <el-table-column label="名称" min-width="160">
          <template #default="{ row }">
            <el-link type="primary" @click="$router.push(`/spiders/${row.id}`)">{{ row.name }}</el-link>
            <div v-if="row.module" class="sub-line mono">{{ row.module }}{{ row.class_name ? '.' + row.class_name : '' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="170">
          <template #default="{ row }">
            <el-tag v-if="row.missing" size="small" type="danger">版本中已不存在</el-tag>
            <el-tag v-else-if="row.enabled === false || row.status === 'disabled'" size="small" type="warning">已禁用</el-tag>
            <el-tag v-else size="small" type="success">启用</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="最近运行" width="180">
          <template #default="{ row }">
            <template v-if="row.last_run_at">
              <div>{{ formatDateTime(row.last_run_at) }}</div>
              <el-tag size="small" :type="row.last_run_status === 'success' ? 'success' : 'danger'">
                {{ row.last_run_status || '-' }}
              </el-tag>
            </template>
            <span v-else class="muted">未运行</span>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="80" align="center">
          <template #default="{ row }">
            <el-switch
              :model-value="row.enabled !== false"
              :disabled="!can('spider:write') || row.missing"
              :loading="togglingSpiderId === row.id"
              @change="(val) => toggleSpiderEnabled(row, val)"
            />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="190" fixed="right">
          <template #default="{ row }">
            <el-button size="small" @click="$router.push(`/spiders/${row.id}`)">详情</el-button>
            <el-tooltip
              :disabled="spiderRunnable(row)"
              :content="row.missing ? '爬虫在当前版本中已不存在，请先发现 / 发布包含它的版本' : '爬虫已禁用，请先启用'"
            >
              <span>
                <el-button
                  v-can="{ perm: 'task:run', team: project?.team_id }"
                  size="small"
                  type="success"
                  :disabled="!spiderRunnable(row)"
                  @click="openRun(row)"
                >
                  运行
                </el-button>
              </span>
            </el-tooltip>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 项目爬虫发现结果 -->
    <el-dialog v-model="discoverVisible" title="发现结果" width="780px">
      <template v-if="discoverResult">
        <div class="modal-summary">
          <el-tag size="small" type="info">版本 #{{ discoverResult.seq }}</el-tag>
          <el-tag size="small">发现爬虫 {{ discoverResult.spiders_count }} 个</el-tag>
          <el-tag size="small" :type="discoverResult.synced ? 'success' : 'info'">
            {{ discoverResult.synced ? '已同步爬虫表' : '非当前版本，未同步爬虫表' }}
          </el-tag>
        </div>
        <div v-if="discoverResult.synced" class="sync-stats">
          <span>新增：{{ (discoverResult.created || []).join(', ') || '无' }}</span>
          <span>更新：{{ (discoverResult.updated || []).join(', ') || '无' }}</span>
          <span>缺失：{{ (discoverResult.missing || []).join(', ') || '无' }}</span>
        </div>
        <el-alert v-if="(discoverResult.warnings || []).length" type="warning" :closable="false" style="margin-bottom: 8px">
          <template #title>警告</template>
          <div v-for="(w, i) in discoverResult.warnings" :key="i" class="list-line">{{ w }}</div>
        </el-alert>
        <el-alert v-if="(discoverResult.errors || []).length" type="error" :closable="false" style="margin-bottom: 8px">
          <template #title>错误</template>
          <div v-for="(e, i) in discoverResult.errors" :key="i" class="list-line">{{ e }}</div>
        </el-alert>
        <el-alert v-if="(discoverResult.duplicates || []).length" type="warning" :closable="false" style="margin-bottom: 8px"
                  :title="`同名爬虫冲突：${discoverResult.duplicates.map(d => d.name).join(', ')}`" />
        <DiscoveredSpidersTable :spiders="discoverResult.spiders || []" empty-text="未发现爬虫" />
      </template>
    </el-dialog>

    <!-- 运行爬虫 -->
    <RunDialog v-model="runDialogVisible" :spider="runningSpider" @started="loadSpiders" />

    <!-- 登记爬虫 -->
    <SpiderFormDialog
      v-model="spiderDialogVisible"
      :default-project-id="Number(projectId)"
      @saved="loadSpiders"
    />
  </div>
</template>

<script setup>
// 项目工作台「爬虫」页签：项目下的爬虫列表、启用开关、立即发现、运行与手工登记
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh, Plus } from '@element-plus/icons-vue'
import { notifyError } from '@/api/request'
import { getSpiders, updateSpider } from '@/api/spider'
import { discoverProject } from '@/api/revision'
import { fetchAllPages } from '@/utils/pagination'
import { formatDateTime } from '@/utils/common'
import RunDialog from '@/components/RunDialog.vue'
import SpiderFormDialog from '@/components/SpiderFormDialog.vue'
import DiscoveredSpidersTable from './DiscoveredSpidersTable.vue'
import { useProjectCan } from './projectHelpers'

const props = defineProps({
  projectId: { type: [String, Number], required: true },
  project: { type: Object, default: null }
})

// discovered：发现会生成 / 更新版本信息，父组件据此刷新项目与版本列表
const emit = defineEmits(['discovered'])

const { can } = useProjectCan(() => props.project)

const spiders = ref([])
const spidersLoading = ref(false)
const discovering = ref(false)
const togglingSpiderId = ref(null)
const discoverVisible = ref(false)
const discoverResult = ref(null)
const spiderDialogVisible = ref(false)
const runDialogVisible = ref(false)
const runningSpider = ref(null)

const loadSpiders = async () => {
  spidersLoading.value = true
  try {
    const res = await fetchAllPages(getSpiders, { project_id: props.projectId })
    spiders.value = Array.isArray(res) ? res : (res.items || [])
  } catch (error) {
    notifyError(error, '加载爬虫列表失败')
  } finally {
    spidersLoading.value = false
  }
}

const spiderRunnable = (row) => !row.missing && row.enabled !== false && row.status !== 'disabled'

const toggleSpiderEnabled = async (row, val) => {
  togglingSpiderId.value = row.id
  try {
    await updateSpider(row.id, { enabled: !!val, status: val ? 'active' : 'disabled' })
    ElMessage.success(val ? '已启用' : '已禁用')
    await loadSpiders()
  } catch (error) {
    notifyError(error, '更新失败')
  } finally {
    togglingSpiderId.value = null
  }
}

const handleDiscover = async () => {
  discovering.value = true
  try {
    const res = await discoverProject(props.projectId)
    discoverResult.value = res
    discoverVisible.value = true
    emit('discovered')
    await loadSpiders()
  } catch (error) {
    notifyError(error, '发现失败')
  } finally {
    discovering.value = false
  }
}

const openRun = (row) => {
  if (!spiderRunnable(row)) {
    ElMessage.warning(row.missing ? '爬虫在当前版本中已不存在，请先发现 / 发布包含它的版本' : '爬虫已禁用，请先启用')
    return
  }
  runningSpider.value = row
  runDialogVisible.value = true
}

defineExpose({ load: loadSpiders })
</script>

<style scoped>
.mono {
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
}
.muted {
  color: var(--cp-text-secondary, #909399);
  font-size: 12px;
}
.sub-line {
  color: var(--cp-text-secondary, #909399);
  margin-top: 2px;
  font-size: 11px;
}
.tab-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.toolbar-left {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.toolbar-hint {
  font-size: 12px;
  color: var(--cp-text-secondary, #909399);
}
.modal-summary {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.sync-stats {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--cp-text-regular, #606266);
  margin-bottom: 10px;
}
.list-line {
  font-size: 12px;
  line-height: 1.7;
}
</style>
