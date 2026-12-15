import request from './request'

// 集群连接（V3 P4：分布式运行使用的 Redis 连接，接口只返回脱敏信息）
export function listClusterConnections(params = {}) {
  return request.get('/cluster-connections', { params })
}

export function getClusterConnection(id) {
  return request.get(`/cluster-connections/${id}`)
}

export function createClusterConnection(data) {
  return request.post('/cluster-connections', data)
}

export function updateClusterConnection(id, data) {
  return request.patch(`/cluster-connections/${id}`, data)
}

export function deleteClusterConnection(id) {
  return request.delete(`/cluster-connections/${id}`)
}
