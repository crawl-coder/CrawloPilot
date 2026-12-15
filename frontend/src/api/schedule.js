import request from './request'

/**
 * 定时任务调度 API
 */

// 调度列表（可按项目/爬虫/状态筛选）
export function getSchedules(params) {
  return request.get('/schedules', { params })
}

// 创建调度
export function createSchedule(data) {
  return request.post('/schedules', data)
}

// 更新调度
export function updateSchedule(scheduleId, data) {
  return request.put(`/schedules/${scheduleId}`, data)
}

// 删除调度
export function deleteSchedule(scheduleId) {
  return request.delete(`/schedules/${scheduleId}`)
}

// 启用/停用
export function enableSchedule(scheduleId) {
  return request.post(`/schedules/${scheduleId}/enable`)
}

export function disableSchedule(scheduleId) {
  return request.post(`/schedules/${scheduleId}/disable`)
}

// 立即执行一次
export function runScheduleNow(scheduleId, config) {
  return request.post(`/schedules/${scheduleId}/run-now`, null, config)
}

// 预览下次运行时间（表单参数）
export function previewSchedule(params) {
  return request.get('/schedules/preview', { params })
}

// 按已保存调度预览下次运行时间（新引擎）
export function previewScheduleById(scheduleId, params) {
  return request.post(`/schedules/${scheduleId}/preview`, params || {})
}

// 调度触发记录（分页）
export function getScheduleFires(scheduleId, params) {
  return request.get(`/schedules/${scheduleId}/fires`, { params })
}

// 调度运行历史
export function getScheduleHistory(scheduleId, params) {
  return request.get(`/schedules/${scheduleId}/history`, { params })
}
