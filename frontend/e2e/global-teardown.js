// 停止 global-setup 启动的栈（复用的外部栈不停止）并删除临时目录
import fs from 'node:fs'
import { E2E_ROOT, stopStack } from './stack/stack.js'

export default async function globalTeardown() {
  const file = process.env.E2E_STACK_STATE
  if (!file || process.env.E2E_STACK_OWNED !== '1' || !fs.existsSync(file)) return
  const state = JSON.parse(fs.readFileSync(file, 'utf8'))
  await stopStack(state)
  fs.rmSync(file, { force: true })
  // 生成的项目压缩包（proj-*）一并清理；test-results / report 保留供查看
  for (const name of fs.readdirSync(E2E_ROOT)) {
    if (name.startsWith('proj-')) fs.rmSync(`${E2E_ROOT}/${name}`, { recursive: true, force: true })
  }
}
