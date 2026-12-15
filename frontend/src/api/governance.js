import request from './request'

// 升级待办（V3 P5）：platform:system 看全平台；团队 maintainer（audit:read）看本团队
export function getGovernanceTodos(params = {}) {
  return request.get('/governance/todos', { params })
}
