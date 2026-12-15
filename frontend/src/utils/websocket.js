/**
 * 任务实时数据 WebSocket 客户端
 *
 * - 日志实时推送（目前只有本地执行器推送日志，远程任务需调用方继续轮询）
 * - 状态实时更新
 * - 控制命令发送
 *
 * 不再重连的情况：调用 disconnect()（组件卸载）、收到任务终态、服务端以 4401 拒绝（鉴权失败）、
 * 达到最大重连次数。重连间隔指数退避并有上限。
 */

const TERMINAL_STATUSES = ['success', 'failed', 'cancelled', 'timeout', 'lost']
const AUTH_FAILED_CODE = 4401

class TaskWebSocket {
  constructor(taskId, options = {}) {
    this.taskId = taskId
    this.ws = null
    this.connected = false
    this.manualClose = false
    this.reconnectTimer = null
    this.reconnectAttempts = 0
    this.maxReconnectAttempts = options.maxReconnectAttempts ?? 5
    this.baseDelay = 1000
    this.maxDelay = 15000
    this.callbacks = {
      onOpen: options.onOpen || (() => {}),
      onClose: options.onClose || (() => {}),
      onLog: options.onLog || (() => {}),
      onStatus: options.onStatus || (() => {}),
      onMetrics: options.onMetrics || (() => {}),
      onError: options.onError || (() => {}),
      onAuthFailed: options.onAuthFailed || (() => {}),
      onMessage: options.onMessage || (() => {})
    }
  }

  connect() {
    if (this.manualClose) return
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const token = localStorage.getItem('token') || ''
    // 注意：URL 带 token，不要打印到控制台
    const wsUrl = `${protocol}//${window.location.host}/ws/tasks/${this.taskId}?token=${encodeURIComponent(token)}`

    const ws = new WebSocket(wsUrl)
    this.ws = ws

    ws.onopen = () => {
      if (this.ws !== ws) return
      this.connected = true
      this.reconnectAttempts = 0
      this.callbacks.onOpen()
    }

    ws.onmessage = (event) => {
      if (this.ws !== ws) return
      try {
        this.handleMessage(JSON.parse(event.data))
      } catch (error) {
        console.error('WebSocket 消息解析失败:', error)
      }
    }

    ws.onerror = (error) => {
      if (this.ws !== ws) return
      this.callbacks.onError(error)
    }

    ws.onclose = (event) => {
      // 旧连接（已被替换或已手动断开）的 close 事件不处理
      if (this.ws !== ws) return
      this.ws = null
      this.connected = false
      this.callbacks.onClose(event)

      if (event.code === AUTH_FAILED_CODE) {
        this.manualClose = true
        this.callbacks.onAuthFailed(event)
        return
      }
      this.scheduleReconnect()
    }
  }

  handleMessage(message) {
    this.callbacks.onMessage(message)

    switch (message.type) {
      case 'log':
        this.callbacks.onLog(message.data)
        break
      case 'status':
        this.callbacks.onStatus(message.data)
        // 任务已结束：服务端推完剩余日志后会关闭连接，此后不再重连
        if (message.data && TERMINAL_STATUSES.includes(message.data.status)) {
          this.manualClose = true
        }
        break
      case 'metrics':
        this.callbacks.onMetrics(message.data)
        break
      case 'error':
        console.warn('WebSocket 操作失败:', message.message)
        break
    }
  }

  scheduleReconnect() {
    if (this.manualClose) return
    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      console.warn(`WebSocket 达到最大重连次数，停止重连: ${this.taskId}`)
      return
    }
    this.reconnectAttempts++
    const delay = Math.min(this.baseDelay * 2 ** (this.reconnectAttempts - 1), this.maxDelay)
    clearTimeout(this.reconnectTimer)
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null
      this.connect()
    }, delay)
  }

  sendCommand(command) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: command }))
      return true
    }
    return false
  }

  pause() {
    return this.sendCommand('pause')
  }

  resume() {
    return this.sendCommand('resume')
  }

  stop() {
    return this.sendCommand('stop')
  }

  /** 主动断开（组件卸载等），之后不再重连 */
  disconnect() {
    this.manualClose = true
    clearTimeout(this.reconnectTimer)
    this.reconnectTimer = null
    const ws = this.ws
    this.ws = null
    this.connected = false
    if (ws) ws.close()
  }
}

export default TaskWebSocket
