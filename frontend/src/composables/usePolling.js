/**
 * 统一轮询
 *
 *   const { start, stop, refresh, isActive, isRunning } = usePolling(load, 15000)
 *
 * - callback：轮询回调，可返回 Promise；执行中不重入（定时触发跳过，refresh() 复用进行中的 Promise）
 * - interval：毫秒；可传数字、ref 或 getter（每次排期时读取）
 * - options.immediate：start() 时是否立即执行一次（默认 true；为 false 时等待一个间隔后首次执行）
 * - options.autoStart：是否自动开始（默认 true；在组件 setup 中于 onMounted 时开始，否则立即开始）
 * - options.pauseWhenHidden：页面不可见（document.visibilityState === 'hidden'）时暂停，
 *   恢复可见时立即执行一次并重新计时（默认 true）
 *
 * 用 setTimeout 链（而不是固定周期的重复定时器）：上一次执行结束后才排下一次，慢请求不会堆积。
 * 在组件（或 effectScope）内使用时，卸载 / scope 销毁时自动 stop 并移除 visibilitychange 监听。
 */
import { ref, toValue, getCurrentInstance, getCurrentScope, onMounted, onScopeDispose } from 'vue'

const isHidden = () => typeof document !== 'undefined' && document.visibilityState === 'hidden'

export function usePolling(callback, interval, options = {}) {
  const { immediate = true, autoStart = true, pauseWhenHidden = true } = options

  const isActive = ref(false)
  const isRunning = ref(false)
  let timer = null
  let inflight = null
  let disposed = false

  const clearTimer = () => {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  const schedule = () => {
    clearTimer()
    if (!isActive.value || disposed) return
    if (pauseWhenHidden && isHidden()) return // 不可见：暂停，等 visibilitychange 恢复
    const ms = Number(toValue(interval)) || 0
    if (ms <= 0) return
    timer = setTimeout(tick, ms)
  }

  // 执行一次回调；执行中再次调用时返回同一个 Promise（不重入）
  const run = () => {
    if (inflight) return inflight
    isRunning.value = true
    inflight = (async () => {
      try {
        await callback()
      } catch (e) {
        // 回调自身负责提示错误；这里只保证轮询不中断
        console.error('[usePolling]', e)
      } finally {
        isRunning.value = false
        inflight = null
      }
    })()
    return inflight
  }

  async function tick() {
    timer = null
    await run()
    schedule()
  }

  const start = () => {
    if (disposed) return
    isActive.value = true
    clearTimer()
    if (immediate && !(pauseWhenHidden && isHidden())) {
      tick()
    } else {
      schedule()
    }
  }

  const stop = () => {
    isActive.value = false
    clearTimer()
  }

  // 立即执行一次并重新计时（未启动时只执行，不开始轮询）
  const refresh = async () => {
    clearTimer()
    await run()
    schedule()
  }

  const onVisibilityChange = () => {
    if (!isActive.value) return
    if (isHidden()) {
      clearTimer()
    } else {
      tick()
    }
  }

  if (pauseWhenHidden && typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', onVisibilityChange)
  }

  const dispose = () => {
    disposed = true
    stop()
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }

  if (getCurrentScope()) onScopeDispose(dispose)

  if (autoStart) {
    if (getCurrentInstance()) onMounted(start)
    else start()
  }

  return { start, stop, refresh, isActive, isRunning, dispose }
}

export default usePolling
