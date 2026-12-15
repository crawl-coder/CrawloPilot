import request from './request'

// 运行统一入口（V3 P2，计划 6.3）

// body: { spider_id, target: {server_id}|{labels}|{any:true}|{node_id}, settings, spider_args, env,
//         timeout_seconds, resources: {memory, cpus}, use_latest_code, args }
export function createRun(data) {
  return request.post('/runs', data)
}

// params: spider_id / project_id / schedule_id / server_id / status(逗号分隔) / trigger /
//         created_from / created_to / skip / limit
export function listRuns(params) {
  return request.get('/runs', { params })
}

export function getRun(id) {
  return request.get(`/runs/${id}`)
}
