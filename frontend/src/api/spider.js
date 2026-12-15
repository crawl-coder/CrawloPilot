import request from './request'

/**
 * 爬虫管理 API（V3 P3：代码源在项目上，爬虫由版本静态发现；手工只需登记 name）
 * 代码文件只读浏览已迁移到项目版本接口（api/revision.js）；
 * 原在线编辑 / 文件写操作 / Git 写操作接口后端已下线，不再提供。
 */

// 获取爬虫列表
export function getSpiders(params) {
  return request.get('/spiders', { params })
}

// 获取爬虫详情
export function getSpider(spiderId) {
  return request.get(`/spiders/${spiderId}`)
}

// 手工登记爬虫（name / project_id / description / 默认参数）
export function createSpider(data) {
  return request.post('/spiders', data)
}

// 更新爬虫设置（默认参数 / timeout_seconds / enabled / max_concurrent 等）
export function updateSpider(spiderId, data) {
  return request.patch(`/spiders/${spiderId}`, data)
}

// 删除爬虫
export function deleteSpider(spiderId) {
  return request.delete(`/spiders/${spiderId}`)
}

// 运行爬虫（统一转调 /runs 的兼容入口）
export function runSpider(spiderId, data = {}) {
  return request.post(`/spiders/${spiderId}/run`, data)
}
