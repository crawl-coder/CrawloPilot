import axios from 'axios'
import { ElMessage } from 'element-plus'

// 注意：不在模块顶层静态导入 @/router 或 @/stores/user，
// 避免 request -> router -> stores/user -> api/auth -> request 的循环依赖。
// 在 401 处理中通过动态 import 延迟获取。
//
// 错误提示约定：拦截器统一用 ElMessage 提示一次，页面不要再对同一错误重复提示。
// 需要自己处理（或完全不提示，例如后台轮询）时，在请求 config 里传 { silent: true }。

const LOGIN_URL = '/auth/login'

const request = axios.create({
  baseURL: '/api/v1',
  timeout: 30000
})

// 已登录态 401 只处理一次（多个并发请求同时 401 时不重复提示、不重复跳转）
let sessionExpiredHandling = false

const isLoginRequest = (config) => (config?.url || '').replace(/\?.*$/, '').endsWith(LOGIN_URL)

/** 从后端错误响应中取可读文案（兼容 FastAPI 422 的数组形式） */
export function errorDetail(error, fallback = '请求失败') {
  const detail = error?.response?.data?.detail
  if (!detail) return fallback
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail.map(d => d?.msg || JSON.stringify(d)).join('；') || fallback
  }
  return fallback
}

/**
 * 页面 catch 中使用：接口错误已由拦截器提示过的不再重复提示；
 * 其他错误（非接口错误、silent 请求的错误）才用 fallback 文案提示。
 * 对话框取消（'cancel' / 'close'）不提示。
 */
export function notifyError(error, fallback = '操作失败') {
  if (error === 'cancel' || error === 'close') return
  if (error?.isAxiosError && !error.config?.silent) return
  ElMessage.error(errorDetail(error, fallback))
}

export function handleSessionExpired() {
  if (sessionExpiredHandling) return
  sessionExpiredHandling = true
  ElMessage.warning('登录已过期，请重新登录')
  Promise.all([import('@/router'), import('@/stores/user')])
    .then(([{ default: router }, { useUserStore }]) => {
      useUserStore().logout()
      const current = router.currentRoute.value
      if (current.path !== '/login') {
        return router.push({ path: '/login', query: { redirect: current.fullPath } })
      }
    })
    .finally(() => {
      // 跳转完成后允许下一次登录会话再次触发
      setTimeout(() => { sessionExpiredHandling = false }, 1000)
    })
}

// 请求拦截器
request.interceptors.request.use(
  config => {
    const token = localStorage.getItem('token')
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    return config
  },
  error => Promise.reject(error)
)

// 响应拦截器
request.interceptors.response.use(
  response => response.data,
  error => {
    const config = error.config || {}
    const silent = !!config.silent

    if (error.response) {
      const status = error.response.status

      if (status === 401) {
        if (isLoginRequest(config)) {
          // 登录接口的 401：用户名或密码错误，不清理、不跳转
          if (!silent) ElMessage.error('用户名或密码错误')
        } else if (localStorage.getItem('token')) {
          // 已登录态的 401：token 失效，统一清理并跳转（静默请求同样要处理登录态）
          handleSessionExpired()
        }
        // 未登录时的 401（如登录页上的公开请求）不提示、不跳转
        return Promise.reject(error)
      }

      // 必须先改密：跳转改密页（不重复提示）
      if (status === 403 && error.response.data?.code === 'password_change_required') {
        import('@/router').then(({ default: router }) => {
          const current = router.currentRoute.value
          if (current.path !== '/change-password') {
            router.push({ path: '/change-password', query: { redirect: current.fullPath } })
          }
        })
        return Promise.reject(error)
      }

      if (!silent) {
        switch (status) {
          case 403:
            ElMessage.error(errorDetail(error, '权限不足'))
            break
          case 404:
            ElMessage.error(errorDetail(error, '请求的资源不存在'))
            break
          case 500:
            ElMessage.error('服务器错误: ' + errorDetail(error, '未知错误'))
            break
          default:
            ElMessage.error(errorDetail(error, '请求失败'))
        }
      }
    } else if (error.request && !silent && !axios.isCancel(error)) {
      ElMessage.error('网络错误，请检查连接')
    }
    return Promise.reject(error)
  }
)

export default request
