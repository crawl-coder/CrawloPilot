import request from './request'

// 死信管理（V3 P4：按集群连接读写 Crawlo Redis Stream 死信流）
export function listDeadLetterStreams(params = {}) {
  return request.get('/dead-letter/streams', { params })
}

export function listDeadLetterMessages(params = {}) {
  return request.get('/dead-letter/messages', { params })
}

export function retryDeadLetters(data) {
  return request.post('/dead-letter/retry', data)
}

export function discardDeadLetters(data) {
  return request.delete('/dead-letter/messages', { data })
}
