import request from './request'

// 运行统一入口（V3 P2，计划 6.3）

// body: { spider_id, target: {server_id}|{labels}|{any:true}|{node_id}, settings, spider_args, env,
//         timeout_seconds, resources: {memory, cpus}, use_latest_code, args }
export function createRun(data) {
  return request.post('/runs', data)
}

// 3.0.x：预览最终执行命令（输入同 createRun；不创建运行，密钥只显示 secret:<名称>）
// 返回 { merged, layers, argv, command, env, secrets, runtime, cluster, ... }
export function previewRun(data) {
  return request.post('/runs/preview', data)
}

// params: spider_id / project_id / schedule_id / server_id / status(逗号分隔) / trigger /
//         created_from / created_to / skip / limit
export function listRuns(params, config = {}) {
  return request.get('/runs', { params, ...config })
}

// 详情：含 metrics（结构化指标分组）、compare（与上次成功运行对比）、timeline
export function getRun(id, config = {}) {
  return request.get(`/runs/${id}`, config)
}

// 日志分页：params { worker, offset, direction: 'forward'|'backward', limit, q, level }
// 不传 offset = 从尾部读；offset 是不透明游标，原样回传
// 返回 { lines:[{text, level, offset, worker, ts}], start_offset, next_offset, bof, eof, workers, ... }
export function getRunLogs(id, params, config = {}) {
  return request.get(`/runs/${id}/logs`, { params, ...config })
}

/** 下载日志（服务端流式 gzip）。需要 Authorization 头，所以用 axios 拿 blob 再触发下载 */
export async function downloadRunLogs(id, params = {}) {
  const resp = await request.get(`/runs/${id}/logs/download`, {
    params,
    responseType: 'blob',
    timeout: 0,
    // 拦截器返回 response.data；这里需要响应头取文件名
    transformResponse: [(data, headers) => ({ data, headers })]
  })
  const blob = resp?.data instanceof Blob ? resp.data : new Blob([resp?.data || ''])
  const disposition = resp?.headers?.['content-disposition'] || ''
  let filename = `run_${id}.log.gz`
  const star = disposition.match(/filename\*=UTF-8''([^;]+)/i)
  const plain = disposition.match(/filename="?([^";]+)"?/i)
  if (star) filename = decodeURIComponent(star[1])
  else if (plain) filename = plain[1]
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

// 爬虫最近 N 次运行的条目数与时长序列（旧 → 新）
export function getSpiderRunTrend(spiderId, limit = 30, config = {}) {
  return request.get(`/spiders/${spiderId}/runs/trend`, { params: { limit }, ...config })
}

// SSE 地址（由 utils/sse.js 用 fetch 连接，鉴权走 Authorization 头）
export function runEventsUrl(id) {
  return `${request.defaults.baseURL}/runs/${id}/events`
}


// V3 P4：停止运行；keepCheckpoint=true 时"停止并保留断点"（Agent 发 SIGINT 优雅关闭）
export function stopRun(id, keepCheckpoint = false) {
  return request.post(`/runs/${id}/stop`, null, { params: { keep_checkpoint: !!keepCheckpoint } })
}

// V3 P4：从断点继续（新建 run，固定同服务器、同 revision；body: { use_latest_code: false }）
export function resumeRun(id, data = {}) {
  return request.post(`/runs/${id}/resume`, data)
}
