/**
 * v-can：按权限码控制元素显示（无权限时隐藏）
 *
 *   <el-button v-can="'spider:write'">编辑</el-button>                 当前团队（未选团队时任意团队）
 *   <el-button v-can="{ perm: 'spider:delete', team: row.team_id }">  指定团队（资源所属团队）
 *   <el-button v-can="'platform:users'">                              平台权限
 *
 * 只是界面提示，真正的鉴权在后端。
 */
import { useUserStore } from '@/stores/user'

function allowed(value) {
  const store = useUserStore()
  if (!value) return true
  if (typeof value === 'string') return store.can(value)
  const team = value.team ?? value.teamId
  return store.can(value.perm, team === undefined ? undefined : team)
}

function apply(el, binding) {
  if (el.__cpDisplay === undefined) el.__cpDisplay = el.style.display
  el.style.display = allowed(binding.value) ? el.__cpDisplay : 'none'
}

export default {
  mounted: apply,
  updated: apply
}
