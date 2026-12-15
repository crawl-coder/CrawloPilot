/**
 * 用户状态管理 Store
 * 集中管理登录态、用户信息、权限与"当前团队"
 *
 * V3 P1：权限来自 /auth/me 的 teams[].permissions（团队内权限码）与 platform_permissions（平台权限）。
 * - can(perm)            ：平台权限，或在"当前团队"里有该权限（未选团队时：任意团队有即可）
 * - can(perm, teamId)    ：在指定团队里有该权限
 * - canAny(perm)         ：在任意一个团队有该权限
 * - teamsWith(perm)      ：有该权限的团队列表（新建项目时的团队下拉等）
 */
import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { getCurrentUser } from '@/api/auth'

const CURRENT_TEAM_KEY = 'currentTeamId'

export const useUserStore = defineStore('user', () => {
  // state
  const token = ref(localStorage.getItem('token') || '')
  const user = ref(null)
  const storedTeam = Number(localStorage.getItem(CURRENT_TEAM_KEY)) || null
  const currentTeamId = ref(storedTeam)

  // getters
  const isLoggedIn = computed(() => !!token.value)
  const isAdmin = computed(() => !!user.value?.is_superuser)
  const mustChangePassword = computed(() => !!user.value?.must_change_password)
  const username = computed(() => user.value?.username || '')
  const teams = computed(() => user.value?.teams || [])
  const platformPermissions = computed(() => new Set(user.value?.platform_permissions || []))
  const currentTeam = computed(() => teams.value.find(t => t.id === currentTeamId.value) || null)

  function teamPermissions(teamId) {
    const team = teams.value.find(t => t.id === Number(teamId))
    return new Set(team?.permissions || [])
  }

  function canAny(perm) {
    if (!perm) return true
    if (platformPermissions.value.has(perm)) return true
    return teams.value.some(t => (t.permissions || []).includes(perm))
  }

  function can(perm, teamId) {
    if (!perm) return true
    if (perm.startsWith('platform:') || perm === 'metrics:read') return platformPermissions.value.has(perm)
    if (teamId !== undefined && teamId !== null) return teamPermissions(teamId).has(perm)
    if (currentTeamId.value) return teamPermissions(currentTeamId.value).has(perm)
    return canAny(perm)
  }

  function teamsWith(perm) {
    return teams.value.filter(t => (t.permissions || []).includes(perm))
  }

  // actions
  function setToken(newToken) {
    token.value = newToken
    if (newToken) {
      localStorage.setItem('token', newToken)
    } else {
      localStorage.removeItem('token')
    }
  }

  function setCurrentTeam(teamId) {
    currentTeamId.value = teamId ? Number(teamId) : null
    if (currentTeamId.value) localStorage.setItem(CURRENT_TEAM_KEY, String(currentTeamId.value))
    else localStorage.removeItem(CURRENT_TEAM_KEY)
  }

  function _normalizeCurrentTeam() {
    // 当前团队已不在列表里（被移出 / 归档）时回退：只有一个团队则选中它，否则"全部团队"
    if (currentTeamId.value && !teams.value.some(t => t.id === currentTeamId.value)) {
      setCurrentTeam(null)
    }
    if (!currentTeamId.value && teams.value.length === 1) {
      setCurrentTeam(teams.value[0].id)
    }
  }

  async function fetchUser() {
    if (!token.value) return null
    try {
      user.value = await getCurrentUser()
      _normalizeCurrentTeam()
      return user.value
    } catch (e) {
      // 仅在 401（token 失效）时登出；
      // 网络错误/5xx 属于临时故障，不应清空登录态
      if (e?.response?.status === 401) {
        logout()
      }
      throw e
    }
  }

  function logout() {
    token.value = ''
    user.value = null
    localStorage.removeItem('token')
  }

  return {
    token,
    user,
    currentTeamId,
    currentTeam,
    teams,
    isLoggedIn,
    isAdmin,
    mustChangePassword,
    username,
    can,
    canAny,
    teamsWith,
    setToken,
    setCurrentTeam,
    fetchUser,
    logout
  }
})
