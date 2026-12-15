<template>
  <div class="governance-todos">
    <div class="page-header">
      <h3>升级待办</h3>
      <span class="page-subtitle">
        {{ data?.scope === 'platform' ? '全平台' : '只显示你有 audit:read 的团队' }}
        <template v-if="data">· 旧执行器 {{ data.legacy_executors ? '已开启（LEGACY_EXECUTORS=true）' : '已关闭' }}</template>
      </span>
    </div>
    <div class="filters">
      <el-select v-model="teamId" clearable :placeholder="isPlatform ? '全平台' : '我的团队'" size="small"
                 style="width: 180px" @change="load">
        <el-option v-for="t in teamOptions" :key="t.id" :label="t.name" :value="t.id" />
      </el-select>
      <el-button size="small" @click="load">刷新</el-button>
      <span v-if="data" class="total">共 {{ data.total }} 项待处理</span>
    </div>

    <div v-loading="loading">
      <el-empty v-if="data && data.total === 0" description="没有待办，升级就绪" />
      <el-card v-for="item in visibleItems" :key="item.key" class="todo-card" shadow="never">
        <template #header>
          <div class="card-header">
            <span class="title">{{ item.title }}</span>
            <el-tag :type="item.count ? 'warning' : 'success'" size="small">{{ item.count }}</el-tag>
          </div>
          <div class="suggestion">建议：{{ item.suggestion }}</div>
        </template>
        <div v-if="item.key === 'user_passwords'" class="counts">
          必须改密的用户：<b>{{ item.must_change_password }}</b>
          <el-divider direction="vertical" />
          使用弱口令的管理员：<b>{{ item.weak_password_admins }}</b>
        </div>
        <el-table v-else-if="item.items.length" :data="item.items" size="small" stripe max-height="320">
          <el-table-column prop="id" label="ID" width="70" />
          <el-table-column label="名称" min-width="160" show-overflow-tooltip>
            <template #default="{ row }">
              <router-link v-if="linkOf(item.key, row)" :to="linkOf(item.key, row)">{{ row.name }}</router-link>
              <span v-else>{{ row.name }}</span>
              <el-tag v-if="row.kind === 'node'" size="small" type="info" class="kind">旧节点</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="团队" width="140">
            <template #default="{ row }">{{ row.team_name || (row.team_id ? `#${row.team_id}` : '平台') }}</template>
          </el-table-column>
          <el-table-column label="说明" min-width="220" show-overflow-tooltip>
            <template #default="{ row }">{{ row.reason || row.suggestion }}</template>
          </el-table-column>
        </el-table>
        <div v-else class="none">无</div>
      </el-card>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { getGovernanceTodos } from '@/api/governance'
import { useUserStore } from '@/stores/user'

const userStore = useUserStore()
const data = ref(null)
const loading = ref(false)
const teamId = ref(null)

const isPlatform = computed(() => userStore.canAny('platform:system'))
const teamOptions = computed(() => (isPlatform.value ? userStore.teams : userStore.teamsWith('audit:read')))
const visibleItems = computed(() => data.value?.items || [])

const linkOf = (key, row) => {
  if (key === 'paused_schedules') return '/schedules'
  if (key === 'servers_without_agent' && row.kind === 'server') return `/servers/${row.id}`
  if (key === 'projects_without_revision') return `/projects/${row.id}`
  if (key === 'alert_rules_without_channel') return '/alerts/rules'
  return null
}

const load = async () => {
  loading.value = true
  try {
    const params = teamId.value ? { team_id: teamId.value } : {}
    data.value = await getGovernanceTodos(params)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.page-header { display: flex; align-items: baseline; gap: 12px; margin-bottom: 12px; }
.page-header h3 { margin: 0; }
.page-subtitle { color: var(--el-text-color-secondary); font-size: 13px; }
.filters { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
.total { color: var(--el-text-color-secondary); font-size: 13px; }
.todo-card { margin-bottom: 12px; }
.card-header { display: flex; align-items: center; justify-content: space-between; }
.card-header .title { font-weight: 600; }
.suggestion { margin-top: 4px; color: var(--el-text-color-secondary); font-size: 12px; }
.counts { font-size: 14px; }
.none { color: var(--el-text-color-placeholder); font-size: 13px; }
.kind { margin-left: 6px; }
</style>
