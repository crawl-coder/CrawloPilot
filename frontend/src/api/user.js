import request from './request'

/**
 * 用户管理 API（平台管理员）
 */

// 获取用户列表：params 支持 username / status(active|disabled|pending) / team_id / is_superuser
export function getUsers(params) {
  return request.get('/users', { params })
}

// 获取用户详情
export function getUser(id) {
  return request.get(`/users/${id}`)
}

// 创建用户：{ username, password, email?, full_name?, is_superuser?, must_change_password?, teams?: [{team_id, role}] }
export function createUser(data) {
  return request.post('/users', data)
}

// 更新用户：{ email?, full_name?, status?, is_superuser?, teams?: [{team_id, role}]（整体替换） }
export function updateUser(id, data) {
  return request.put(`/users/${id}`, data)
}

// 停用用户（不物理删除）
export function deleteUser(id) {
  return request.delete(`/users/${id}`)
}

// 重置密码（新密码放请求体）；该用户下次登录必须改密
export function resetPassword(id, newPassword) {
  return request.post(`/users/${id}/reset-password`, { new_password: newPassword })
}

// 切换用户启用 / 停用
export function toggleUserStatus(id) {
  return request.post(`/users/${id}/toggle-status`)
}

// 审批注册：{ team_id?, role? }
export function approveUser(id, data = {}) {
  return request.post(`/users/${id}/approve`, data)
}

// 全部 API Token（平台管理员）
export function getAllTokens(params) {
  return request.get('/tokens', { params })
}

export function revokeToken(id) {
  return request.delete(`/tokens/${id}`)
}
