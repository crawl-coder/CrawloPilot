import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { effectScope, h, ref } from 'vue'
import { usePolling } from '@/composables/usePolling'

let visibility = 'visible'
const setVisibility = (state) => {
  visibility = state
  document.dispatchEvent(new Event('visibilitychange'))
}

// 等待回调里的 await 链完成（fake timers 下 Promise 微任务仍需手动冲刷）
const flush = async () => {
  for (let i = 0; i < 5; i++) await Promise.resolve()
}

describe('composables/usePolling', () => {
  let scope
  beforeEach(() => {
    vi.useFakeTimers()
    visibility = 'visible'
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility)
    scope = effectScope()
  })
  afterEach(() => {
    scope.stop()
    vi.useRealTimers()
  })

  const create = (cb, interval, opts) => scope.run(() => usePolling(cb, interval, opts))

  it('immediate=true：start 时立即执行，之后按间隔执行', async () => {
    const cb = vi.fn()
    create(cb, 1000)
    await flush()
    expect(cb).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(3000)
    expect(cb).toHaveBeenCalledTimes(5)
  })

  it('immediate=false：等待一个间隔后首次执行', async () => {
    const cb = vi.fn()
    create(cb, 1000, { immediate: false })
    await flush()
    expect(cb).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(1)
  })

  it('autoStart=false：需手动 start；stop 后不再执行', async () => {
    const cb = vi.fn()
    const p = create(cb, 500, { autoStart: false })
    await vi.advanceTimersByTimeAsync(2000)
    expect(cb).not.toHaveBeenCalled()
    p.start()
    await flush()
    expect(cb).toHaveBeenCalledTimes(1)
    expect(p.isActive.value).toBe(true)
    p.stop()
    expect(p.isActive.value).toBe(false)
    await vi.advanceTimersByTimeAsync(5000)
    expect(cb).toHaveBeenCalledTimes(1)
  })

  it('执行中不重入：慢回调期间定时与 refresh 都不会并发执行', async () => {
    let resolve
    let running = 0
    let maxRunning = 0
    const cb = vi.fn(() => {
      running++
      maxRunning = Math.max(maxRunning, running)
      return new Promise((r) => { resolve = () => { running--; r() } })
    })
    const p = create(cb, 100)
    await flush()
    expect(cb).toHaveBeenCalledTimes(1)
    expect(p.isRunning.value).toBe(true)
    // 回调未完成：时间推进与 refresh 都不触发新执行
    await vi.advanceTimersByTimeAsync(1000)
    const r1 = p.refresh()
    expect(cb).toHaveBeenCalledTimes(1)
    resolve()
    await r1
    expect(p.isRunning.value).toBe(false)
    // 完成后从结束时刻重新计时
    await vi.advanceTimersByTimeAsync(100)
    expect(cb).toHaveBeenCalledTimes(2)
    resolve()
    await flush()
    expect(maxRunning).toBe(1)
  })

  it('refresh：立即执行并重新计时', async () => {
    const cb = vi.fn()
    const p = create(cb, 1000, { immediate: false })
    await vi.advanceTimersByTimeAsync(600)
    await p.refresh()
    expect(cb).toHaveBeenCalledTimes(1)
    // 原定 400ms 后的执行被重置为 refresh 后 1000ms
    await vi.advanceTimersByTimeAsync(400)
    expect(cb).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(600)
    expect(cb).toHaveBeenCalledTimes(2)
  })

  it('页面不可见时暂停，恢复可见时立即执行一次并继续轮询', async () => {
    const cb = vi.fn()
    create(cb, 1000)
    await flush()
    expect(cb).toHaveBeenCalledTimes(1)
    setVisibility('hidden')
    await vi.advanceTimersByTimeAsync(5000)
    expect(cb).toHaveBeenCalledTimes(1)
    setVisibility('visible')
    await flush()
    expect(cb).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(3)
  })

  it('不可见时 start：不立即执行，恢复可见后执行', async () => {
    visibility = 'hidden'
    const cb = vi.fn()
    create(cb, 1000)
    await vi.advanceTimersByTimeAsync(3000)
    expect(cb).not.toHaveBeenCalled()
    setVisibility('visible')
    await flush()
    expect(cb).toHaveBeenCalledTimes(1)
  })

  it('已 stop 时可见性变化不会触发执行', async () => {
    const cb = vi.fn()
    const p = create(cb, 1000)
    await flush()
    p.stop()
    setVisibility('hidden')
    setVisibility('visible')
    await flush()
    expect(cb).toHaveBeenCalledTimes(1)
  })

  it('回调抛错不会中断轮询', async () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => {})
    const cb = vi.fn().mockRejectedValueOnce(new Error('boom')).mockResolvedValue()
    create(cb, 1000)
    await flush()
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(2)
    expect(err).toHaveBeenCalled()
  })

  it('interval 支持 ref，每次排期时读取', async () => {
    const cb = vi.fn()
    const interval = ref(1000)
    create(cb, interval, { immediate: false })
    interval.value = 200
    // 第一个定时器已按 1000 排期
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(200)
    expect(cb).toHaveBeenCalledTimes(2)
  })

  it('在组件中使用：挂载时开始，卸载自动清理定时器与监听', async () => {
    const cb = vi.fn()
    const removeSpy = vi.spyOn(document, 'removeEventListener')
    const wrapper = mount({
      setup() {
        usePolling(cb, 1000)
        return () => h('div')
      }
    })
    await flush()
    expect(cb).toHaveBeenCalledTimes(1)
    wrapper.unmount()
    expect(removeSpy).toHaveBeenCalledWith('visibilitychange', expect.any(Function))
    await vi.advanceTimersByTimeAsync(5000)
    setVisibility('hidden')
    setVisibility('visible')
    await flush()
    expect(cb).toHaveBeenCalledTimes(1)
  })
})
