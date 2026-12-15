import request from './request'

// ==================== 告警规则 ====================

export function getAlertRules(params = {}) {
  return request.get('/alerts/rules', { params })
}

export function createAlertRule(data) {
  return request.post('/alerts/rules', data)
}

export function updateAlertRule(ruleId, data) {
  return request.patch(`/alerts/rules/${ruleId}`, data)
}

export function deleteAlertRule(ruleId) {
  return request.delete(`/alerts/rules/${ruleId}`)
}

export function silenceAlertRule(ruleId, data) {
  return request.post(`/alerts/rules/${ruleId}/silence`, data)
}

export function unsilenceAlertRule(ruleId) {
  return request.post(`/alerts/rules/${ruleId}/unsilence`)
}

// ==================== 告警记录 ====================

export function getAlertRecords(params = {}) {
  return request.get('/alerts/records', { params })
}

export function acknowledgeAlertRecord(recordId) {
  return request.post(`/alerts/records/${recordId}/ack`)
}

export function batchAcknowledgeAlertRecords(ids) {
  return request.post('/alerts/records/batch-ack', { ids })
}

export function resolveAlertRecord(recordId, data = {}) {
  return request.post(`/alerts/records/${recordId}/resolve`, data)
}

// ==================== 通知渠道 ====================

export function getAlertChannels(params = {}) {
  return request.get('/alerts/channels', { params })
}

export function createAlertChannel(data) {
  return request.post('/alerts/channels', data)
}

export function updateAlertChannel(channelId, data) {
  return request.patch(`/alerts/channels/${channelId}`, data)
}

export function deleteAlertChannel(channelId) {
  return request.delete(`/alerts/channels/${channelId}`)
}

export function testAlertChannel(channelId) {
  return request.post(`/alerts/channels/${channelId}/test`)
}
