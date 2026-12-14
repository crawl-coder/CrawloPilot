/**
 * 任务执行 API
 */

import request from './request'

/**
 * 创建并执行任务
 */
export function createAndExecuteTask(data) {
  return request({
    url: '/execution/tasks',
    method: 'post',
    data
  })
}

/**
 * 停止任务
 */
export function stopTask(taskId) {
  return request({
    url: `/execution/tasks/${taskId}/stop`,
    method: 'post'
  })
}

/**
 * 暂停任务
 */
export function pauseTask(taskId) {
  return request({
    url: `/execution/tasks/${taskId}/pause`,
    method: 'post'
  })
}

/**
 * 恢复任务
 */
export function resumeTask(taskId) {
  return request({
    url: `/execution/tasks/${taskId}/resume`,
    method: 'post'
  })
}

/**
 * 获取任务状态
 */
export function getTaskStatus(taskId, config = {}) {
  return request({
    url: `/execution/tasks/${taskId}/status`,
    method: 'get',
    ...config
  })
}

/**
 * 获取任务完整详情
 */
export function getTaskDetail(taskId) {
  return request({
    url: `/execution/tasks/${taskId}`,
    method: 'get'
  })
}

/**
 * 获取任务日志
 */
export function getTaskLogs(taskId, tail = 100, config = {}) {
  return request({
    url: `/execution/tasks/${taskId}/logs`,
    method: 'get',
    params: { tail },
    ...config
  })
}

/**
 * 查询任务列表
 */
export function listTasks(params) {
  return request({
    url: '/execution/tasks',
    method: 'get',
    params
  })
}

/**
 * 删除任务
 */
export function deleteTask(taskId) {
  return request({
    url: `/execution/tasks/${taskId}`,
    method: 'delete'
  })
}

/**
 * 任务统计概览
 */
export function getTaskStats(params) {
  return request({
    url: '/execution/tasks/stats/summary',
    method: 'get',
    params
  })
}

/**
 * 最近任务
 */
export function getRecentTasks(limit = 8) {
  return request({
    url: '/execution/tasks/recent',
    method: 'get',
    params: { limit }
  })
}

/**
 * 重试任务
 */
export function retryTask(taskId) {
  return request({
    url: `/execution/tasks/${taskId}/retry`,
    method: 'post'
  })
}
