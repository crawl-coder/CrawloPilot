import request from './request'

// 监控数据 API
// 仪表盘（V3 P5）：{ team_id?, range: '24h' | '7d' | '30d' }，字段见 backend/app/services/dashboard_service.py
export function getDashboardData(params) {
  return request.get('/monitoring/dashboard', { params })
}
