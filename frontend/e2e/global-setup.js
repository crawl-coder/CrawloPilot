// 启动 E2E 栈并把连接信息写入状态文件（测试进程通过 E2E_STACK_STATE 读取）。
// 设置 E2E_STACK_STATE 且文件存在时复用已在运行的栈（`node e2e/stack/stack.js up` 启动），不重新启动。
import fs from 'node:fs'
import path from 'node:path'
import { DEFAULT_STATE_FILE, E2E_ROOT, startStack } from './stack/stack.js'

export default async function globalSetup() {
  const reuse = process.env.E2E_STACK_STATE
  if (reuse && fs.existsSync(reuse)) {
    console.log(`[e2e] 复用已运行的栈：${reuse}`)
    process.env.E2E_STACK_OWNED = ''
    return
  }
  const state = await startStack()
  const file = reuse || path.join(E2E_ROOT, `stack-state-${process.pid}.json`)
  fs.writeFileSync(file, JSON.stringify(state, null, 2), { mode: 0o600 })
  process.env.E2E_STACK_STATE = file
  process.env.E2E_STACK_OWNED = '1'
  if (file !== DEFAULT_STATE_FILE) console.log(`[e2e] 状态文件：${file}`)
}
