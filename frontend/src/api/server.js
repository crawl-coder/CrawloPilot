import request from './request'

// 服务器 API（V3 P2：服务器与节点合并；Agent v1、管理通道、后台作业）

export function getServers(params, config = {}) {
  return request.get('/servers', { params, ...config })
}

export function getServer(id) {
  return request.get(`/servers/${id}`)
}

export function createServer(data) {
  return request.post('/servers', data)
}

export function updateServer(id, data) {
  return request.put(`/servers/${id}`, data)
}

// 人设字段：admin_state / slots_total / labels / team_id（team_id: null = 全平台共享）
export function updateServerAdmin(id, data) {
  return request.patch(`/servers/${id}/admin`, data)
}

export function deleteServer(id) {
  return request.delete(`/servers/${id}`)
}

export function probeServer(id) {
  return request.post(`/servers/${id}/probe`)
}

export function enterMaintenance(id) {
  return request.post(`/servers/${id}/maintenance`)
}

export function recoverServer(id) {
  return request.post(`/servers/${id}/recover`)
}

// 批量安装 Agent v1：每台创建一个后台作业，立即返回作业 ID
export function batchDeployAgent(data) {
  return request.post('/servers/batch-deploy-agent', data)
}

export function createEnrollToken(id, data) {
  return request.post(`/servers/${id}/enroll-token`, data || {})
}

// ---- 管理通道（SSH，只用于安装 / 升级 / 诊断 Agent） ----
export function getServerAccess(id) {
  return request.get(`/servers/${id}/access`)
}

export function saveServerAccess(id, data) {
  return request.put(`/servers/${id}/access`, data)
}

export function deleteServerAccess(id) {
  return request.delete(`/servers/${id}/access`)
}

// ---- Agent v1 后台作业 ----
export function runAgentJob(id, type, data) {
  // type: install | upgrade | diagnose
  return request.post(`/servers/${id}/agent/${type}`, data || {})
}

export function getInstallCommand(id, data) {
  return request.post(`/servers/${id}/agent/install-command`, data || {})
}

export function getServerJobs(id, params) {
  return request.get(`/servers/${id}/jobs`, { params })
}

export function getServerJob(id, jobId) {
  return request.get(`/servers/${id}/jobs/${jobId}`)
}

// ---- 旧通道（弃用） ----
export function getServerNodes(id) {
  return request.get(`/servers/${id}/nodes`)
}

export function createServerNode(id, data) {
  return request.post(`/servers/${id}/nodes`, data)
}
