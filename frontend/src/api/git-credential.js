import request from './request'

/**
 * Git 凭据 API（V3 P3 单表：scope = platform / team / personal）
 * 列表脱敏（只返回 has_password / has_ssh_key / has_passphrase）；
 * 创建 / 更新 / 删除：platform 仅管理员；team 需团队 credential:write；personal 仅所有者。
 */

// 凭据列表（默认仅启用中的）；params: include_inactive / scope / team_id / host
export function getGitCredentials(params) {
  return request.get('/git-credentials', { params })
}

// 创建凭据：{ name, scope, team_id?, host?, auth_type, username?, password?, ssh_key?, passphrase?, default_branch?, description?, is_active? }
export function createGitCredential(data) {
  return request.post('/git-credentials', data)
}

// 更新凭据（秘密字段留空 = 保留原值）
export function updateGitCredential(id, data) {
  return request.patch(`/git-credentials/${id}`, data)
}

// 删除凭据（被引用时后端拒绝）
export function deleteGitCredential(id) {
  return request.delete(`/git-credentials/${id}`)
}
