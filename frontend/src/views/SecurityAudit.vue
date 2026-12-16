<template>
  <div class="security-audit">
    <el-tabs v-model="tab" @tab-change="onTabChange">
      <el-tab-pane label="操作审计" name="audit" lazy>
        <AuditLogs />
      </el-tab-pane>
      <el-tab-pane v-if="canLoginLogs" label="登录日志" name="login" lazy>
        <LoginLogs />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup>
// 安全审计：操作审计与登录日志合为一页（登录日志仅 platform:users 可见）
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AuditLogs from '@/views/AuditLogs.vue'
import LoginLogs from '@/views/LoginLogs.vue'
import { useUserStore } from '@/stores/user'

const route = useRoute()
const router = useRouter()
const userStore = useUserStore()

const canLoginLogs = computed(() => userStore.canAny('platform:users'))
const pick = (q) => (q === 'login' && canLoginLogs.value ? 'login' : 'audit')
const tab = ref(pick(route.query.tab))

watch(() => route.query.tab, (q) => { tab.value = pick(q) })

const onTabChange = (name) => {
  router.replace({ query: { ...route.query, tab: name === 'audit' ? undefined : name } })
}
</script>
