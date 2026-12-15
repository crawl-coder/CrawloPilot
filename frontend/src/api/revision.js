import request from './request'

/**
 * 项目代码版本 API（V3 P3）
 * 项目 = 代码源；版本不可变；发布 = 切换项目 current_revision_id，回滚 = 指回旧版本。
 */

// 上传代码包生成新版本（multipart，字段名 file；只能 upload 项目？git 项目也可上传新版本）
export function uploadRevision(projectId, { file, message, onProgress } = {}) {
  const form = new FormData()
  form.append('file', file)
  if (message) form.append('message', message)
  return request.post(`/projects/${projectId}/revisions`, form, {
    timeout: 0,
    onUploadProgress: (evt) => {
      if (onProgress && evt.total) {
        onProgress(Math.min(100, Math.round((evt.loaded / evt.total) * 100)))
      }
    }
  })
}

// 版本列表（分页）-> { total, items, skip, limit, current_revision_id }
export function listRevisions(projectId, params = {}) {
  return request.get(`/projects/${projectId}/revisions`, { params })
}

// 版本详情（含 spiders 数组、check_result、events）
export function getRevision(projectId, revisionId, config = {}) {
  return request.get(`/projects/${projectId}/revisions/${revisionId}`, config)
}

// 版本事件记录 -> { total, items }
export function getRevisionEvents(projectId, revisionId) {
  return request.get(`/projects/${projectId}/revisions/${revisionId}/events`)
}

// 只读文件树（path 为空 = 根；max_depth 1..10）
export function getRevisionTree(projectId, revisionId, path = '', params = {}) {
  return request.get(`/projects/${projectId}/revisions/${revisionId}/tree`, {
    params: { path, ...params }
  })
}

// 只读文件内容（<= 1MB）
export function getRevisionContent(projectId, revisionId, path) {
  return request.get(`/projects/${projectId}/revisions/${revisionId}/content`, {
    params: { path }
  })
}

// 发布 / 回滚（action: 'publish' | 'rollback'，可省略由后端推断）
export function publishRevision(projectId, revisionId, action) {
  const body = action ? { action } : {}
  return request.post(`/projects/${projectId}/revisions/${revisionId}/publish`, body)
}

// 立即发现（可指定版本，默认当前版本 / 最新就绪版本）
export function discoverProject(projectId, revisionId) {
  const body = revisionId ? { revision_id: revisionId } : {}
  return request.post(`/projects/${projectId}/discover`, body)
}

// 从 Git 同步（202 返回作业）；ref 可覆盖项目 git_ref
export function syncProject(projectId, ref) {
  const body = ref ? { ref } : {}
  return request.post(`/projects/${projectId}/sync`, body)
}

// 项目作业列表
export function listProjectJobs(projectId, params = {}) {
  return request.get(`/projects/${projectId}/jobs`, { params })
}

// 项目作业详情（含 log）
export function getProjectJob(projectId, jobId, config = {}) {
  return request.get(`/projects/${projectId}/jobs/${jobId}`, config)
}
