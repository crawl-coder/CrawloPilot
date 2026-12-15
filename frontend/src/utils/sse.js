/**
 * 基于 fetch + ReadableStream 的 SSE 客户端（取代旧的 WebSocket 客户端）
 *
 * 为什么不用 EventSource：EventSource 不能带 Authorization 头，而运行事件流
 * GET /api/v1/runs/{id}/events 走普通的 Bearer 鉴权。
 *
 * - 解析 event: / data:（多行拼接）/ id: / retry: / 以 ":" 开头的注释行（心跳，忽略）；
 * - close() 通过 AbortController 断开，之后不再重连；
 * - 断线按指数退避自动重连，重连时通过 getParams() 带上最新的日志游标（offset），避免重复；
 * - 401：不重连，走全局登录失效处理；403 / 404：不重连，回调 onError；
 * - 收到 end 事件：服务端随后关闭连接，客户端不再重连。
 */
import { handleSessionExpired } from '@/api/request'

export class SSEClient {
  /**
   * @param {string} url  不含查询串的地址
   * @param {object} options
   *   - getParams(): 每次（重）连时调用，返回查询参数对象（值为 null/undefined/'' 的会被忽略）
   *   - onEvent(type, data, rawEvent)：收到事件（data 已尝试 JSON.parse）
   *   - onOpen() / onClose() / onError(err)
   *   - maxDelay：最大重连间隔（毫秒）
   */
  constructor(url, options = {}) {
    this.url = url
    this.options = options
    this.controller = null
    this.closed = false
    this.ended = false
    this.connected = false
    this.attempts = 0
    this.retryTimer = null
    this.baseDelay = 1000
    this.maxDelay = options.maxDelay ?? 15000
    this.lastEventId = null
  }

  _buildUrl() {
    const params = (this.options.getParams && this.options.getParams()) || {}
    const qs = new URLSearchParams()
    for (const [k, v] of Object.entries(params)) {
      if (v !== null && v !== undefined && v !== '') qs.append(k, String(v))
    }
    const s = qs.toString()
    return s ? `${this.url}?${s}` : this.url
  }

  connect() {
    if (this.closed || this.ended) return
    clearTimeout(this.retryTimer)
    this.retryTimer = null
    const controller = new AbortController()
    this.controller = controller
    this._run(controller).catch(() => {})
  }

  async _run(controller) {
    const headers = { Accept: 'text/event-stream', 'Cache-Control': 'no-cache' }
    const token = localStorage.getItem('token')
    if (token) headers.Authorization = `Bearer ${token}`
    if (this.lastEventId) headers['Last-Event-ID'] = this.lastEventId

    let resp
    try {
      resp = await fetch(this._buildUrl(), { headers, signal: controller.signal, cache: 'no-store' })
    } catch (e) {
      if (controller.signal.aborted) return
      this._dropped(e)
      return
    }

    if (resp.status === 401) {
      this.closed = true
      if (localStorage.getItem('token')) handleSessionExpired()
      this.options.onError?.(Object.assign(new Error('未授权'), { status: 401 }))
      return
    }
    if (!resp.ok || !resp.body) {
      const fatal = [400, 403, 404, 422].includes(resp.status)
      const err = Object.assign(new Error(`事件流连接失败（HTTP ${resp.status}）`), { status: resp.status })
      if (fatal) {
        this.closed = true
        this.options.onError?.(err)
        return
      }
      this._dropped(err)
      return
    }

    this.connected = true
    this.attempts = 0
    this.options.onOpen?.()

    const reader = resp.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buffer = ''
    let event = { type: '', data: [], id: null }

    const dispatch = () => {
      if (!event.data.length && !event.type) return
      const type = event.type || 'message'
      const raw = event.data.join('\n')
      if (event.id !== null) this.lastEventId = event.id
      event = { type: '', data: [], id: null }
      let data = raw
      try { data = raw ? JSON.parse(raw) : null } catch { /* 非 JSON 原样交出 */ }
      if (type === 'end') this.ended = true
      try {
        this.options.onEvent?.(type, data, raw)
      } catch (e) {
        console.error('SSE 事件处理失败:', e)
      }
    }

    const handleLine = (line) => {
      if (line === '') { dispatch(); return }
      if (line.startsWith(':')) return // 注释（心跳）
      const idx = line.indexOf(':')
      const field = idx === -1 ? line : line.slice(0, idx)
      let value = idx === -1 ? '' : line.slice(idx + 1)
      if (value.startsWith(' ')) value = value.slice(1)
      if (field === 'event') event.type = value
      else if (field === 'data') event.data.push(value)
      else if (field === 'id') event.id = value
      else if (field === 'retry') {
        const n = parseInt(value, 10)
        if (!Number.isNaN(n)) this.baseDelay = Math.max(500, n)
      }
    }

    try {
      for (;;) {
        const { value, done } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        let nl
        while ((nl = buffer.search(/\r\n|\r|\n/)) !== -1) {
          const line = buffer.slice(0, nl)
          const sepLen = buffer[nl] === '\r' && buffer[nl + 1] === '\n' ? 2 : 1
          buffer = buffer.slice(nl + sepLen)
          handleLine(line)
        }
      }
      if (buffer) handleLine(buffer)
      dispatch()
    } catch (e) {
      if (controller.signal.aborted) return
      this._dropped(e)
      return
    }
    this._dropped(null)
  }

  _dropped(err) {
    const wasConnected = this.connected
    this.connected = false
    if (wasConnected) this.options.onClose?.()
    if (err) this.options.onError?.(err)
    if (this.closed || this.ended) return
    this.attempts += 1
    const delay = Math.min(this.baseDelay * 2 ** Math.min(this.attempts - 1, 6), this.maxDelay)
    clearTimeout(this.retryTimer)
    this.retryTimer = setTimeout(() => this.connect(), delay)
  }

  /** 主动关闭（组件卸载等），之后不再重连 */
  close() {
    this.closed = true
    clearTimeout(this.retryTimer)
    this.retryTimer = null
    const c = this.controller
    this.controller = null
    if (c) c.abort()
    if (this.connected) {
      this.connected = false
      this.options.onClose?.()
    }
  }
}

export default SSEClient
