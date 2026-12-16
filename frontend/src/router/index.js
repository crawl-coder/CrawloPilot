import { createRouter, createWebHistory } from 'vue-router'
import { useUserStore } from '@/stores/user'

const routes = [
  {
    path: '/login',
    name: 'Login',
    component: () => import('@/views/Login.vue')
  },
  {
    // 首次登录 / 管理员重置后必须先改密（must_change_password）
    path: '/change-password',
    name: 'ChangePassword',
    meta: { title: '修改密码', allowWhenMustChangePassword: true },
    component: () => import('@/views/ChangePassword.vue')
  },
  {
    path: '/',
    component: () => import('@/views/Layout.vue'),
    redirect: '/dashboard',
    children: [
      {
        path: 'dashboard',
        name: 'Dashboard',
        meta: { title: '仪表盘' },
        component: () => import('@/views/Dashboard.vue')
      },
      {
        path: 'projects',
        name: 'Projects',
        meta: { title: '项目管理' },
        component: () => import('@/views/Projects.vue')
      },
      {
        path: 'projects/:id',
        name: 'ProjectDetail',
        meta: { title: '项目详情' },
        component: () => import('@/views/ProjectDetail.vue')
      },
      {
        path: 'spiders',
        name: 'Spiders',
        meta: { title: '爬虫管理' },
        component: () => import('@/views/Spiders.vue')
      },
      {
        path: 'spiders/:id',
        name: 'SpiderDetail',
        meta: { title: '爬虫详情' },
        component: () => import('@/views/SpiderDetail.vue')
      },
      {
        path: 'nodes',
        redirect: '/servers'
      },
      {
        path: 'servers',
        name: 'Servers',
        meta: { title: '服务器', perm: 'platform:nodes' },
        component: () => import('@/views/Nodes.vue')
      },
      {
        path: 'servers/:id',
        name: 'ServerDetail',
        meta: { title: '服务器详情', perm: 'platform:nodes' },
        component: () => import('@/views/ServerDetail.vue')
      },
      {
        path: 'tasks',
        name: 'Tasks',
        meta: { title: '任务管理' },
        component: () => import('@/views/Tasks.vue')
      },
      {
        path: 'tasks/:id',
        name: 'TaskDetail',
        meta: { title: '任务详情' },
        component: () => import('@/views/TaskDetail.vue')
      },
      {
        path: 'schedules',
        name: 'Schedules',
        meta: { title: '定时任务' },
        component: () => import('@/views/Schedules.vue')
      },
      {
        path: 'dead-letters',
        name: 'DeadLetters',
        meta: { title: '死信管理', perm: 'task:read' },
        component: () => import('@/views/DeadLetters.vue')
      },
      {
        path: 'users',
        name: 'Users',
        meta: { title: '用户管理', perm: 'platform:users' },
        component: () => import('@/views/Users.vue')
      },
      {
        // 登录日志并入安全审计页（页签）
        path: 'login-logs',
        redirect: { path: '/audit', query: { tab: 'login' } }
      },
      {
        path: 'alerts/rules',
        name: 'AlertRules',
        meta: { title: '告警规则', perm: 'alert:read' },
        component: () => import('@/views/AlertRules.vue')
      },
      {
        path: 'alerts/records',
        name: 'AlertRecords',
        meta: { title: '告警记录', perm: 'alert:read' },
        component: () => import('@/views/AlertRecords.vue')
      },
      {
        path: 'alerts/channels',
        name: 'AlertChannels',
        meta: { title: '通知渠道', perm: 'alert:read' },
        component: () => import('@/views/AlertChannels.vue')
      },
      {
        path: 'audit',
        name: 'SecurityAudit',
        meta: { title: '安全审计', perm: 'audit:read' },
        component: () => import('@/views/SecurityAudit.vue')
      },
      {
        // V3 P5 升级待办：平台管理员看全平台，团队 maintainer（audit:read）看本团队
        path: 'governance/todos',
        name: 'GovernanceTodos',
        meta: { title: '升级待办', perm: 'audit:read' },
        component: () => import('@/views/GovernanceTodos.vue')
      },
      {
        path: 'teams',
        name: 'Teams',
        meta: { title: '团队' },
        component: () => import('@/views/Teams.vue')
      },
      {
        path: 'profile',
        name: 'Profile',
        meta: { title: '个人中心' },
        component: () => import('@/views/Profile.vue')
      }
    ]
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

// 路由守卫
router.beforeEach(async (to, from, next) => {
  const token = localStorage.getItem('token')

  if (to.path === '/login') {
    if (token) next('/')
    else next()
    return
  }

  if (!token) {
    next('/login')
    return
  }

  const userStore = useUserStore()
  if (!userStore.user) {
    try {
      await userStore.fetchUser()
    } catch (e) {
      if (e?.response?.status === 401) {
        next('/login')
        return
      }
      // 网络错误等临时故障：放行，由页面自己处理
      next()
      return
    }
  }

  // 必须先改密：除改密页外一律跳转
  if (userStore.mustChangePassword && !to.meta?.allowWhenMustChangePassword) {
    next({ path: '/change-password', query: { redirect: to.fullPath } })
    return
  }

  // 路由权限：meta.perm 为平台权限或"任意团队有该权限"
  if (to.meta?.perm && !userStore.canAny(to.meta.perm)) {
    next('/dashboard')
    return
  }

  next()
})

export default router
