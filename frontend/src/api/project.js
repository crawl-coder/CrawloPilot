import request from './request'

export function getProjects(params) {
  return request.get('/projects', { params })
}

export function createProject(data) {
  return request.post('/projects', data)
}

export function getProject(id, config) {
  return request.get(`/projects/${id}`, config)
}

// V3 P3：PATCH 支持代码源（source_type / git_url / git_ref / git_credential_id / subdir / auto_sync）
// 与项目默认运行参数（default_settings / default_env）
export function updateProject(id, data) {
  return request.patch(`/projects/${id}`, data)
}

export function deleteProject(id) {
  return request.delete(`/projects/${id}`)
}
