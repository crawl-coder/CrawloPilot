import request from './request'

// 团队 API：GET 只返回我所在的团队（平台管理员看全部）
export function getTeams(params) {
  return request.get('/teams', { params })
}

export function getTeam(id) {
  return request.get(`/teams/${id}`)
}

// 新建团队（平台管理员）：{ name, slug?, description?, owner_id? }
export function createTeam(data) {
  return request.post('/teams', data)
}

export function updateTeam(id, data) {
  return request.patch(`/teams/${id}`, data)
}

// 归档团队（名下有项目时后端拒绝）
export function archiveTeam(id) {
  return request.delete(`/teams/${id}`)
}

export function getTeamMembers(id) {
  return request.get(`/teams/${id}/members`)
}

export function addTeamMember(id, data) {
  return request.post(`/teams/${id}/members`, data)
}

export function updateTeamMember(id, userId, role) {
  return request.patch(`/teams/${id}/members/${userId}`, { role })
}

export function removeTeamMember(id, userId) {
  return request.delete(`/teams/${id}/members/${userId}`)
}

// 角色预设与权限码说明
export function getTeamRoles() {
  return request.get('/teams/roles')
}

export const TEAM_ROLE_OPTIONS = [
  { value: 'viewer', label: '只读（viewer）' },
  { value: 'developer', label: '开发（developer）' },
  { value: 'maintainer', label: '维护（maintainer）' },
  { value: 'owner', label: '所有者（owner）' }
]

export function teamRoleLabel(role) {
  return TEAM_ROLE_OPTIONS.find(o => o.value === role)?.label || role || '—'
}
