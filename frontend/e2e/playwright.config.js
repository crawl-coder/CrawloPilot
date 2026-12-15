// Playwright E2E 配置：真实启动 后端 + 前端 + 本机 Agent v1 + Crawlo 演示站点（见 e2e/stack/stack.js 与 e2e/README.md）
import { defineConfig, devices } from '@playwright/test'
import path from 'node:path'
import { E2E_ROOT } from './stack/stack.js'

const frontendPort = Number(process.env.E2E_FRONTEND_PORT) || 3100

export default defineConfig({
  testDir: '.',
  testMatch: ['specs/**/*.spec.js', 'flows/**/*.spec.js'],
  // 所有用例共用一套栈与一台本机服务器（服务器维护等用例会影响派发），串行运行最稳定
  fullyParallel: false,
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  retries: 0,
  // 截图 / trace 等测试产物放在临时目录（不进仓库）；并行跑多组用例时可用 E2E_OUTPUT_DIR 分开
  outputDir: process.env.E2E_OUTPUT_DIR || path.join(E2E_ROOT, 'test-results'),
  reporter: [
    ['list'],
    ['html', { outputFolder: path.join(E2E_ROOT, 'report'), open: 'never' }]
  ],
  globalSetup: './global-setup.js',
  globalTeardown: './global-teardown.js',
  use: {
    baseURL: `http://127.0.0.1:${frontendPort}`,
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    viewport: { width: 1440, height: 900 },
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure'
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } }]
})
