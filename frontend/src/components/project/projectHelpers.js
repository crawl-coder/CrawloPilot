/**
 * 项目工作台（views/ProjectDetail.vue 及 components/project/*）共用的展示辅助函数
 */
import { computed, toValue } from 'vue'
import { useUserStore } from '@/stores/user'

const SOURCE_LABELS = { git: 'Git', upload: '上传', template: '模板' }
const SCOPE_LABELS = { platform: '平台', team: '团队', personal: '个人' }

export const sourceLabel = (v) => SOURCE_LABELS[v] || v || '-'
export const scopeLabel = (v) => SCOPE_LABELS[v || 'platform'] || v
export const shortDigest = (rev) => (rev?.digest_short || rev?.digest || '').slice(0, 12) || '-'
export const shortCommit = (c) => (c ? String(c).slice(0, 12) : '-')

export const spiderCountOf = (rev) => {
  if (!rev) return 0
  if (typeof rev.spiders_count === 'number') return rev.spiders_count
  if (typeof rev.spiders === 'number') return rev.spiders
  if (Array.isArray(rev.spiders)) return rev.spiders.length
  return 0
}

/**
 * 版本事件"从版本 / 到版本"的显示：事件里只有版本 ID，按已加载的版本列表换成版本序号 #seq
 * （与版本列表"版本"列一致）；不在列表里（其他页）时显示"ID n"，避免把 ID 误当成序号
 */
export const revisionRefLabel = (id, revisions = []) => {
  if (id == null || id === '') return '-'
  const rev = (revisions || []).find((r) => Number(r.id) === Number(id))
  return rev ? `#${rev.seq}` : `ID ${id}`
}

export const jobStatusMeta = (status) => ({
  pending: { label: '排队', type: 'info' },
  running: { label: '同步中', type: 'warning' },
  succeeded: { label: '成功', type: 'success' },
  failed: { label: '失败', type: 'danger' }
}[status] || { label: status || '-', type: 'info' })

export const isJobActive = (job) => job?.status === 'pending' || job?.status === 'running'

/**
 * 当前项目所属团队内的权限判断：can(perm) 等价于 userStore.can(perm, project.team_id)
 * project 可以是 ref、getter 或普通对象
 */
export function useProjectCan(project) {
  const userStore = useUserStore()
  const teamId = computed(() => {
    const p = toValue(project)
    return p?.team_id != null ? Number(p.team_id) : null
  })
  const can = (perm) => userStore.can(perm, teamId.value ?? undefined)
  return { can, teamId, userStore }
}
