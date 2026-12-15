import request from './request'

/**
 * 节点管理 API
 */

// 获取节点列表
export function getNodes(params) {
  return request.get('/nodes', { params })
}

// 获取节点详情
export function getNode(nodeId) {
  return request.get(`/nodes/${nodeId}`)
}

// 更新节点
export function updateNode(nodeId, data) {
  return request.put(`/nodes/${nodeId}`, data)
}

// 测试节点连接
export function testNodeConnection(nodeId) {
  return request.post(`/nodes/${nodeId}/test`)
}

// 删除节点
export function deleteNode(nodeId) {
  return request.delete(`/nodes/${nodeId}`)
}

// 健康检查
export function checkNodesHealth() {
  return request.post('/nodes/health-check')
}

// 激活节点
export function activateNode(nodeId) {
  return request.post(`/nodes/${nodeId}/activate`)
}

// 轮换旧 Agent 令牌（库里只存哈希，新令牌只在本次响应返回一次，旧令牌立即失效）
export function rotateAgentToken(nodeId) {
  return request.post(`/nodes/${nodeId}/agent-token/rotate`)
}
