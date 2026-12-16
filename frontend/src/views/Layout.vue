<template>
  <el-container class="layout-container">
    <el-aside :width="'var(--cp-sidebar-width)'">
      <div class="logo">
        <img src="@/assets/crawlopilot-logo.png" class="logo-img" alt="CrawloPilot" />
        <span class="logo-text">CrawloPilot</span>
      </div>
      <el-menu
        :default-active="activeMenu"
        :default-openeds="openedMenus"
        router
        background-color="var(--cp-sidebar-bg)"
        text-color="var(--cp-sidebar-text)"
        active-text-color="var(--cp-sidebar-active)"
      >
        <el-menu-item index="/dashboard">
          <el-icon><Odometer /></el-icon>
          <span>仪表盘</span>
        </el-menu-item>
        
        <el-menu-item index="/projects">
          <el-icon><Files /></el-icon>
          <span>项目管理</span>
        </el-menu-item>
        
        <el-menu-item index="/spiders">
          <el-icon><Aim /></el-icon>
          <span>爬虫管理</span>
        </el-menu-item>
        
        <el-sub-menu index="tasks-group">
          <template #title>
            <el-icon><List /></el-icon>
            <span>任务</span>
          </template>
          <el-menu-item index="/tasks">
            <el-icon><List /></el-icon>
            <span>任务管理</span>
          </el-menu-item>
          <el-menu-item index="/schedules">
            <el-icon><Clock /></el-icon>
            <span>定时任务</span>
          </el-menu-item>
          <!-- 死信只在分布式运行（Redis 集群连接）中产生 -->
          <el-menu-item v-if="userStore.canAny('task:read')" index="/dead-letters">
            <el-icon><Warning /></el-icon>
            <span>死信管理</span>
          </el-menu-item>
        </el-sub-menu>

        <el-menu-item v-if="userStore.canAny('platform:nodes')" index="/servers">
          <el-icon><Monitor /></el-icon>
          <span>服务器</span>
        </el-menu-item>

        <el-sub-menu v-if="userStore.canAny('alert:read')" index="alerts-group">
          <template #title>
            <el-icon><Bell /></el-icon>
            <span>告警</span>
          </template>
          <el-menu-item index="/alerts/records">
            <el-icon><Bell /></el-icon>
            <span>告警记录</span>
          </el-menu-item>
          <el-menu-item index="/alerts/rules">
            <el-icon><Bell /></el-icon>
            <span>告警规则</span>
          </el-menu-item>
          <el-menu-item index="/alerts/channels">
            <el-icon><Message /></el-icon>
            <span>通知渠道</span>
          </el-menu-item>
        </el-sub-menu>

        <el-menu-item index="/teams">
          <el-icon><UserFilled /></el-icon>
          <span>团队</span>
        </el-menu-item>

        <el-sub-menu v-if="showSystemMenu" index="system">
          <template #title>
            <el-icon><Setting /></el-icon>
            <span>系统管理</span>
          </template>
          <el-menu-item v-if="userStore.canAny('platform:users')" index="/users">
            <el-icon><User /></el-icon>
            <span>用户管理</span>
          </el-menu-item>
          <el-menu-item v-if="userStore.canAny('audit:read')" index="/audit">
            <el-icon><Document /></el-icon>
            <span>安全审计</span>
          </el-menu-item>
          <!-- V2 → V3 升级的过渡功能，3.1 随旧执行器一起删除 -->
          <el-menu-item v-if="canGovernance" index="/governance/todos">
            <el-icon><Warning /></el-icon>
            <span>升级待办</span>
          </el-menu-item>
        </el-sub-menu>
      </el-menu>
    </el-aside>
    
    <el-container>
      <el-header>
        <div class="header-content">
          <el-breadcrumb separator="/">
            <el-breadcrumb-item>{{ $route.meta.title || $route.name }}</el-breadcrumb-item>
          </el-breadcrumb>
          <div class="user-info">
            <el-select
              class="team-switcher"
              :model-value="userStore.currentTeamId"
              placeholder="全部团队"
              clearable
              size="small"
              @update:model-value="onTeamChange"
            >
              <el-option
                v-for="team in userStore.teams"
                :key="team.id"
                :label="team.role ? `${team.name}（${team.role}）` : team.name"
                :value="team.id"
              />
            </el-select>
            <el-tooltip :content="themeStore.isDark ? '切换到浅色模式' : '切换到暗色模式'" placement="bottom">
              <el-icon class="theme-toggle" @click="themeStore.toggle()">
                <Sunny v-if="themeStore.isDark" />
                <Moon v-else />
              </el-icon>
            </el-tooltip>
            <el-dropdown @command="handleCommand">
              <span class="user-name">
                {{ username }}
                <el-icon><ArrowDown /></el-icon>
              </span>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="profile">个人信息</el-dropdown-item>
                  <el-dropdown-item command="logout" divided>退出登录</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </div>
      </el-header>
      
      <el-main>
        <router-view v-slot="{ Component }">
          <transition name="cp-page" mode="out-in">
            <component :is="Component" :key="`${$route.fullPath}#team-${userStore.currentTeamId || 'all'}`" />
          </transition>
        </router-view>
      </el-main>
    </el-container>
  </el-container>
</template>

<script setup>
import { computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Odometer, Files, User, UserFilled, ArrowDown, Monitor, List, Aim, Setting, Moon, Sunny, Clock, Document, Bell, Message, Warning } from '@element-plus/icons-vue'
import { logout as apiLogout } from '@/api/auth'
import { useUserStore } from '@/stores/user'
import { useThemeStore } from '@/stores/theme'

const router = useRouter()
const userStore = useUserStore()
const route = useRoute()

// 详情页高亮对应的列表菜单（/servers/3 → /servers）
const MENU_ROOTS = ['/projects', '/spiders', '/tasks', '/schedules', '/dead-letters', '/servers',
  '/alerts/records', '/alerts/rules', '/alerts/channels', '/teams', '/users', '/audit', '/governance/todos']
const activeMenu = computed(() => MENU_ROOTS.find((r) => route.path === r || route.path.startsWith(`${r}/`)) || route.path)

// 当前页面所在的子菜单默认展开
const MENU_GROUPS = {
  'tasks-group': ['/tasks', '/schedules', '/dead-letters'],
  'alerts-group': ['/alerts/'],
  system: ['/users', '/audit', '/governance/'],
}
const openedMenus = computed(() => Object.entries(MENU_GROUPS)
  .filter(([, prefixes]) => prefixes.some((p) => route.path.startsWith(p)))
  .map(([name]) => name))

const canGovernance = computed(() => userStore.canAny('platform:system') || userStore.canAny('audit:read'))
const showSystemMenu = computed(() => userStore.canAny('platform:users') || userStore.canAny('audit:read') || canGovernance.value)
const themeStore = useThemeStore()

const username = computed(() => userStore.username || '用户')

onMounted(async () => {
  // 路由守卫可能已获取过用户（如访问需权限页面），避免重复请求
  if (userStore.user) return
  try {
    await userStore.fetchUser()
  } catch (error) {
    // token 失效（401）时 store 已自动 logout 并由拦截器跳转，不重复处理
  }
})

// 切换"当前团队"：列表页默认按当前团队过滤，按钮权限按当前团队判断
// （router-view 的 key 含 currentTeamId，切换后当前页面重新挂载并按新团队加载）
const onTeamChange = (teamId) => {
  userStore.setCurrentTeam(teamId || null)
}

const handleCommand = async (command) => {
  if (command === 'logout') {
    // 服务端吊销本账号已签发的登录 token（失败也照常退出）
    try { await apiLogout() } catch (e) { /* 忽略 */ }
    userStore.logout()
    ElMessage.success('已退出登录')
    router.push('/login')
  } else if (command === 'profile') {
    router.push('/profile')
  }
}
</script>

<style scoped>
.layout-container {
  min-height: 100vh;
}

.el-aside {
  background-color: var(--cp-sidebar-bg);
  color: #fff;
}

.logo {
  height: 60px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: #fff;
  background-color: var(--cp-sidebar-logo-bg);
}

.logo-img {
  width: 32px;
  height: 32px;
  padding: 2px;
  object-fit: contain;
  background: #fff;
  border-radius: 8px;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.25);
}

.logo-text {
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 0.5px;
  white-space: nowrap;
}

.el-header {
  background-color: var(--cp-header-bg);
  box-shadow: var(--cp-header-shadow);
  padding: 0 20px;
}

.header-content {
  display: flex;
  justify-content: space-between;
  align-items: center;
  height: 100%;
}

.user-info {
  display: flex;
  align-items: center;
  gap: var(--cp-space-md);
}

.team-switcher {
  width: 200px;
}

.theme-toggle {
  font-size: 18px;
  cursor: pointer;
  color: var(--cp-text-regular);
  transition: color var(--cp-motion-fast) var(--cp-ease-out),
              transform var(--cp-motion-base) var(--cp-ease-out);
}

.theme-toggle:hover {
  color: var(--cp-primary);
  transform: rotate(15deg);
}

.user-name {
  cursor: pointer;
  color: var(--cp-text-regular);
}

.el-header {
  transition: background-color var(--cp-motion-base) var(--cp-ease-out);
}

.el-main {
  background-color: var(--cp-page-bg);
  padding: var(--cp-space-lg);
  transition: background-color var(--cp-motion-base) var(--cp-ease-out);
}
</style>
