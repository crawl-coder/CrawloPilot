/**
 * 任务执行 API
 */

import request from './request'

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
 * 重试任务
 */
export function retryTask(taskId) {
  return request({
    url: `/execution/tasks/${taskId}/retry`,
    method: 'post'
  })
}
