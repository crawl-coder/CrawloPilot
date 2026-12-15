<template>
  <!-- 触发记录抽屉（运行 / 跳过 / 失败及原因，分页） -->
  <el-drawer
    v-model="visible"
    :title="`触发记录 - ${schedule?.spider_name || ''}`"
    size="680px"
  >
    <div class="fires-toolbar">
      <el-select v-model="firesOutcome" clearable placeholder="全部结果" style="width: 160px" @change="onFiresFilterChange">
        <el-option v-for="(meta, key) in outcomeMeta" :key="key" :label="meta.label" :value="key" />
      </el-select>
      <el-button @click="loadFires">刷新</el-button>
    </div>
    <el-table v-loading="firesLoading" :data="fires" empty-text="暂无触发记录">
      <el-table-column label="记录时间" width="165">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="计划时刻" width="165">
        <template #default="{ row }">{{ formatDateTime(row.scheduled_for) }}</template>
      </el-table-column>
      <el-table-column label="结果" width="110">
        <template #default="{ row }">
          <el-tag :type="outcomeMeta[row.outcome]?.type || 'info'" size="small">
            {{ outcomeMeta[row.outcome]?.label || row.outcome }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="尝试" width="70">
        <template #default="{ row }">{{ row.attempt ?? '-' }}</template>
      </el-table-column>
      <el-table-column label="运行ID" width="80">
        <template #default="{ row }">{{ row.run_id ?? '-' }}</template>
      </el-table-column>
      <el-table-column label="说明 / 原因" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ row.message || '-' }}</template>
      </el-table-column>
    </el-table>
    <Pagination
      v-model:current-page="firesPage"
      v-model:page-size="firesPageSize"
      :total="firesTotal"
      :page-sizes="[10, 20, 50]"
      @change="loadFires"
    />
  </el-drawer>
</template>

<script setup>
// 调度触发记录抽屉：打开时（或切换调度时）重置筛选与分页并加载
import { ref, watch } from 'vue'
import { notifyError } from '@/api/request'
import { getScheduleFires } from '@/api/schedule'
import { formatDateTime } from '@/utils/common'
import Pagination from '@/components/Pagination.vue'

const props = defineProps({
  schedule: { type: Object, default: null }
})
const visible = defineModel({ type: Boolean, default: false })

const outcomeMeta = {
  pending: { label: '触发中', type: 'info' },
  created: { label: '已触发', type: 'success' },
  retry: { label: '自动重试', type: 'warning' },
  skipped_overlap: { label: '重叠跳过', type: 'info' },
  skipped_misfire: { label: '错过跳过', type: 'info' },
  skipped_retry: { label: '放弃重试', type: 'warning' },
  failed: { label: '失败', type: 'danger' }
}

const firesLoading = ref(false)
const fires = ref([])
const firesTotal = ref(0)
const firesPage = ref(1)
const firesPageSize = ref(20)
const firesOutcome = ref('')

const loadFires = async () => {
  if (!props.schedule) return
  firesLoading.value = true
  try {
    const params = {
      skip: (firesPage.value - 1) * firesPageSize.value,
      limit: firesPageSize.value
    }
    if (firesOutcome.value) params.outcome = firesOutcome.value
    const resp = await getScheduleFires(props.schedule.id, params)
    fires.value = Array.isArray(resp?.items) ? resp.items : []
    firesTotal.value = resp?.total || 0
  } catch (error) {
    notifyError(error, '加载触发记录失败')
    fires.value = []
    firesTotal.value = 0
  } finally {
    firesLoading.value = false
  }
}

const onFiresFilterChange = () => {
  firesPage.value = 1
  loadFires()
}

const reset = () => {
  firesOutcome.value = ''
  firesPage.value = 1
  fires.value = []
  firesTotal.value = 0
  loadFires()
}

// 打开抽屉、或抽屉开着时切换到另一条调度：重置并重新加载
watch([visible, () => props.schedule], ([open, sched], [wasOpen, prevSched]) => {
  if (open && (!wasOpen || sched !== prevSched)) reset()
})
</script>

<style scoped>
.fires-toolbar {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
}
</style>
