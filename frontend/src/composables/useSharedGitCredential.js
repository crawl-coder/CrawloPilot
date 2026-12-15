import { ref, reactive } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { notifyError } from '@/api/request'
import {
  getGitCredentials,
  createGitCredential,
  updateGitCredential,
  deleteGitCredential
} from '@/api/git-credential'
import { getTeams } from '@/api/team'

const emptyForm = () => ({
  name: '',
  description: '',
  scope: 'platform',
  team_id: null,
  host: '',
  auth_type: 'password',
  username: '',
  password: '',
  ssh_key: '',
  passphrase: '',
  default_branch: '',
  is_active: true
})

/**
 * 共享 Git 凭据（platform / team 作用域）管理
 * @param {{ scopedTeamId?: import('vue').Ref<number|string|null> }} options
 *        scopedTeamId 传入时固定管理该团队的 team 作用域凭据；不传为管理员模式（platform / team）。
 */
export function useSharedGitCredential(options = {}) {
  const scopedTeamId = options.scopedTeamId || ref(null)
  const list = ref([])
  const teams = ref([])
  const loading = ref(false)
  const dialogVisible = ref(false)
  const saving = ref(false)
  const editing = ref(null)
  const form = reactive(emptyForm())

  const allTeams = () => {
    // 合并 /teams 与当前用户 teams，用于显示团队名与下拉
    const map = new Map()
    for (const t of teams.value || []) map.set(t.id, t)
    for (const t of options.allTeams?.() || []) if (!map.has(t.id)) map.set(t.id, t)
    return [...map.values()]
  }

  const load = async () => {
    loading.value = true
    try {
      const params = { include_inactive: true }
      if (scopedTeamId.value) {
        params.scope = 'team'
        params.team_id = Number(scopedTeamId.value)
      }
      const res = await getGitCredentials(params)
      const items = Array.isArray(res) ? res : []
      list.value = items.filter((r) => {
        const scope = r.scope || 'platform'
        if (scopedTeamId.value) return scope === 'team'
        return scope === 'platform' || scope === 'team'
      })
    } catch (error) {
      notifyError(error, '加载共享凭据失败')
      list.value = []
    } finally {
      loading.value = false
    }
  }

  const loadTeams = async () => {
    if (scopedTeamId.value) return
    try {
      const res = await getTeams()
      teams.value = Array.isArray(res) ? res : (res?.items || [])
    } catch (error) {
      teams.value = []
    }
  }

  const resetForm = (values = emptyForm()) => {
    Object.assign(form, emptyForm(), values)
  }

  const openCreate = () => {
    editing.value = null
    resetForm({
      scope: scopedTeamId.value ? 'team' : 'platform',
      team_id: scopedTeamId.value ? Number(scopedTeamId.value) : null
    })
    dialogVisible.value = true
  }

  const openEdit = (row) => {
    editing.value = row
    resetForm({
      name: row.name,
      description: row.description || '',
      scope: row.scope || 'platform',
      team_id: row.team_id ?? null,
      host: row.host || '',
      auth_type: row.auth_type || 'password',
      username: row.username || '',
      password: '',
      ssh_key: '',
      passphrase: '',
      default_branch: row.default_branch || '',
      is_active: row.is_active !== false
    })
    dialogVisible.value = true
  }

  const save = async () => {
    saving.value = true
    try {
      const scope = scopedTeamId.value ? 'team' : (form.scope || 'platform')
      const payload = {
        name: form.name.trim(),
        description: form.description?.trim() || null,
        scope,
        host: form.host?.trim() || null,
        auth_type: form.auth_type,
        username: form.username?.trim() || null,
        default_branch: form.default_branch?.trim() || null,
        is_active: !!form.is_active
      }
      if (scope === 'team') {
        payload.team_id = scopedTeamId.value ? Number(scopedTeamId.value) : Number(form.team_id)
      }
      if (form.password) payload.password = form.password
      if (form.ssh_key) payload.ssh_key = form.ssh_key
      if (form.passphrase) payload.passphrase = form.passphrase
      if (editing.value) {
        await updateGitCredential(editing.value.id, payload)
        ElMessage.success('凭据已更新')
      } else {
        await createGitCredential(payload)
        ElMessage.success('凭据已创建')
      }
      dialogVisible.value = false
      await load()
      return true
    } catch (error) {
      notifyError(error, '保存失败')
      return false
    } finally {
      saving.value = false
    }
  }

  const toggle = async (row) => {
    const action = row.is_active ? '停用' : '启用'
    try {
      await ElMessageBox.confirm(`确定${action}共享凭据「${row.name}」？`, '确认', { type: 'warning' })
    } catch {
      return false
    }
    try {
      await updateGitCredential(row.id, { is_active: !row.is_active })
      ElMessage.success(`已${action}`)
      await load()
      return true
    } catch (error) {
      notifyError(error, `${action}失败`)
      return false
    }
  }

  const remove = async (row) => {
    try {
      await ElMessageBox.confirm(
        `确定删除共享凭据「${row.name}」？被引用的凭据将无法删除。`,
        '删除确认',
        { type: 'warning' }
      )
    } catch {
      return false
    }
    try {
      await deleteGitCredential(row.id)
      ElMessage.success('删除成功')
      await load()
      return true
    } catch (error) {
      notifyError(error, '删除失败')
      return false
    }
  }

  return {
    list,
    teams,
    loading,
    dialogVisible,
    saving,
    editing,
    form,
    allTeams,
    load,
    loadTeams,
    openCreate,
    openEdit,
    save,
    toggle,
    remove
  }
}
