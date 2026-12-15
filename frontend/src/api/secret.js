import request from './request'

/**
 * 运行参数密钥 API（V3 P3）
 * 值只写不读：列表 / 详情只返回 has_value。
 * 作用域：project_id 为空 = 团队级，否则为项目级。
 */

// 列表（裸数组）；可按 team_id（团队级）或 project_id（项目级）过滤
export function getSecrets(params = {}) {
  return request.get('/secrets', { params })
}

export function getSecret(id) {
  return request.get(`/secrets/${id}`)
}

// { name, value, description?, team_id? | project_id?, is_active? }
export function createSecret(data) {
  return request.post('/secrets', data)
}

// { name?, value?, description?, is_active? }（value 留空表示保持原值）
export function updateSecret(id, data) {
  return request.patch(`/secrets/${id}`, data)
}

export function deleteSecret(id) {
  return request.delete(`/secrets/${id}`)
}
