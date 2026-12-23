// E2E 测试栈：在临时目录里启动 后端（SQLite）+ 前端（vite build + preview）+ 本机 Agent v1 + Crawlo 演示站点
// + mock webhook / mock SMTP（可选：专用 Redis 实例，用于分布式运行 / 死信 / 集群连接；本地 HTTPS Git 服务器，
// 用于 Git 型项目同步）。另导出 startExtraBackend：为个别用例单独起第二个后端（例如开放注册）。
//
// 用法：
//   - Playwright global-setup / global-teardown 自动调用 startStack / stopStack；
//   - 手动调试：`node e2e/stack/stack.js up` 启动并保持运行（Ctrl+C 停止），状态写到 E2E_STACK_STATE 指定的文件；
//     之后 `E2E_STACK_STATE=<文件> npx playwright test ...` 会复用该栈而不重新启动。
//
// 环境变量（端口均可覆盖，默认值避开开发环境常用端口）：
//   CRAWLOPILOT_PYTHON   运行后端与 Agent 的 Python（需装好 backend/requirements.txt），默认 python3
//   CRAWLO_TEST_PYTHON   必填：装有 crawlo 的 Python，作为 Agent 的任务解释器（--python）与演示站点解释器
//   CRAWLO_DEMO_SERVER   必填：Crawlo 演示站点脚本（examples/simple_quickstart/demo_server.py）
//   E2E_BACKEND_PORT=18100 E2E_FRONTEND_PORT=3100 E2E_DEMO_PORT=9150 E2E_WEBHOOK_PORT=9151 E2E_REDIS_PORT=9152
//   E2E_SMTP_PORT=9153 E2E_GIT_PORT=9154 E2E_EXTRA_BACKEND_PORT=18101
//   E2E_REDIS_SERVER     redis-server 可执行文件（默认在 PATH 中查找；找不到则不起 Redis，分布式 / 死信用例跳过）
//   E2E_OPENSSL          openssl 可执行文件（默认在 PATH 中查找；找不到则不起 HTTPS Git 服务器，Git 同步用例跳过）
//   E2E_KEEP_TMP=1       结束时保留临时目录（排查用）
import { spawn, execFileSync } from 'node:child_process'
import crypto from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
export const FRONTEND_DIR = path.resolve(here, '../..')
export const REPO_ROOT = path.resolve(FRONTEND_DIR, '..')
// 临时目录根：默认 /tmp/pilot_e2e（Windows 用系统临时目录）；E2E_TMP_ROOT 可覆盖
export const E2E_ROOT = process.env.E2E_TMP_ROOT ||
  path.join(process.platform === 'win32' ? os.tmpdir() : '/tmp', 'pilot_e2e')
export const DEFAULT_STATE_FILE = path.join(E2E_ROOT, 'stack-state.json')

const port = (name, dflt) => Number(process.env[name]) || dflt

function log(...args) {
  console.log('[e2e-stack]', ...args)
}

function which(bin) {
  try {
    return execFileSync('/usr/bin/env', ['which', bin], { encoding: 'utf8' }).trim() || null
  } catch {
    return null
  }
}

async function portInUse(p) {
  const net = await import('node:net')
  return new Promise((resolve) => {
    const sock = net.connect({ host: '127.0.0.1', port: p })
    sock.once('connect', () => { sock.destroy(); resolve(true) })
    sock.once('error', () => resolve(false))
  })
}

async function waitFor(check, { timeout = 60000, interval = 500, what = 'condition' } = {}) {
  const deadline = Date.now() + timeout
  let lastErr
  while (Date.now() < deadline) {
    try {
      const v = await check()
      if (v) return v
    } catch (e) {
      lastErr = e
    }
    await new Promise((r) => setTimeout(r, interval))
  }
  throw new Error(`等待超时：${what}${lastErr ? `（${lastErr.message}）` : ''}`)
}

async function httpOk(url) {
  const res = await fetch(url)
  return res.status < 500
}

function startProc(state, name, cmd, args, opts = {}) {
  const logFile = path.join(state.tmp, 'logs', `${name}.log`)
  const out = fs.openSync(logFile, 'a')
  const child = spawn(cmd, args, {
    cwd: opts.cwd || state.tmp,
    env: { ...process.env, ...(opts.env || {}) },
    stdio: ['ignore', out, out],
    detached: true // 独立进程组：停止时连同子进程（uvicorn、vite、爬虫）一起结束
  })
  fs.closeSync(out)
  child.unref()
  state.procs.push({ name, pid: child.pid, log: logFile })
  log(`启动 ${name}（pid ${child.pid}，日志 ${logFile}）`)
  return child
}

function writeEnvFile(state, { dir = state.tmp, overrides = {} } = {}) {
  const lines = {
    DEBUG: 'false',
    DATABASE_TYPE: 'sqlite',
    SQLITE_PATH: path.join(dir, 'crawlopilot.db'),
    JWT_SECRET_KEY: crypto.randomBytes(32).toString('hex'),
    CREDENTIAL_ENCRYPTION_KEY: crypto.randomBytes(32).toString('hex'),
    INITIAL_ADMIN_PASSWORD: state.adminPassword,
    ALLOW_OPEN_REGISTER: 'false',
    UPLOAD_DIR: path.join(dir, 'uploads'),
    RUN_LOG_DIR: path.join(dir, 'run-logs'),
    PROCESS_ROLE: 'all',
    LOCAL_EXECUTOR_ENABLED: 'false',
    AGENT_PUBLIC_URL: state.backendUrl,
    CORS_ORIGINS: JSON.stringify([state.frontendUrl]),
    // 缩短各后台循环周期，让 E2E 不必久等（不影响语义）
    ALERT_ENGINE_INTERVAL_SECONDS: '2',
    SCHEDULER_SYNC_INTERVAL_SECONDS: '2',
    SCHEDULER_TICK_INTERVAL_SECONDS: '1',
    JOB_POLL_INTERVAL_SECONDS: '1',
    RUN_REAPER_INTERVAL_SECONDS: '5',
    AGENT_HEARTBEAT_INTERVAL_SECONDS: '3',
    AGENT_CLAIM_MAX_WAIT_SECONDS: '5',
    AGENT_CLAIM_POLL_INTERVAL_SECONDS: '0.5',
    // 栈里只有一台本机服务器：分布式 worker 不打散（否则第二个 worker 要等打散窗口）
    DISTRIBUTED_SPREAD_WAIT_SECONDS: '0',
    RUN_EVENTS_POLL_SECONDS: '0.5',
    // Git 自动同步检查周期（默认 600 秒）缩短，自动同步用例几秒内就能看到新提交
    PROJECT_SYNC_INTERVAL_SECONDS: '3',
    // 登录锁定放宽：登录失败用例不应锁住共享账号
    LOGIN_MAX_FAILURES: '50',
    ...overrides
  }
  const file = path.join(dir, 'crawlopilot.env')
  fs.writeFileSync(file, Object.entries(lines).map(([k, v]) => `${k}=${v}`).join('\n') + '\n', { mode: 0o600 })
  return file
}

export async function apiLogin(backendUrl, username, password) {
  const body = new URLSearchParams({ username, password })
  const res = await fetch(`${backendUrl}/api/v1/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body
  })
  if (!res.ok) throw new Error(`登录失败 ${res.status} ${await res.text()}`)
  return (await res.json()).access_token
}

async function apiJson(backendUrl, token, method, p, body) {
  const res = await fetch(`${backendUrl}/api/v1${p}`, {
    method,
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body)
  })
  const text = await res.text()
  if (!res.ok) throw new Error(`${method} ${p} → ${res.status} ${text}`)
  return text ? JSON.parse(text) : null
}

function requireEnv(name) {
  const v = process.env[name]
  if (!v) throw new Error(`缺少环境变量 ${name}（见 frontend/e2e/README.md）`)
  return v
}

export async function startStack() {
  const crawloPython = requireEnv('CRAWLO_TEST_PYTHON')
  const demoServer = requireEnv('CRAWLO_DEMO_SERVER')
  const python = process.env.CRAWLOPILOT_PYTHON || 'python3'
  fs.mkdirSync(E2E_ROOT, { recursive: true })
  const tmp = fs.mkdtempSync(path.join(E2E_ROOT, 'stack-'))
  fs.mkdirSync(path.join(tmp, 'logs'))
  const ports = {
    backend: port('E2E_BACKEND_PORT', 18100),
    frontend: port('E2E_FRONTEND_PORT', 3100),
    demo: port('E2E_DEMO_PORT', 9150),
    webhook: port('E2E_WEBHOOK_PORT', 9151),
    redis: port('E2E_REDIS_PORT', 9152),
    smtp: port('E2E_SMTP_PORT', 9153),
    git: port('E2E_GIT_PORT', 9154)
  }
  const state = {
    tmp,
    procs: [],
    ports,
    backendUrl: `http://127.0.0.1:${ports.backend}`,
    frontendUrl: `http://127.0.0.1:${ports.frontend}`,
    demoUrl: `http://127.0.0.1:${ports.demo}`,
    webhookUrl: `http://127.0.0.1:${ports.webhook}`,
    redisUrl: null,
    smtp: { host: '127.0.0.1', port: ports.smtp },
    git: null,
    adminPassword: `E2e-${crypto.randomBytes(9).toString('base64url')}9a`,
    crawloPython,
    python
  }
  try {
    for (const [name, p] of Object.entries(ports)) {
      if (await portInUse(p)) throw new Error(`端口 ${p}（${name}）已被占用，请释放或用 E2E_*_PORT 覆盖`)
    }
    const envFile = writeEnvFile(state)
    const backendEnv = { CRAWLOPILOT_ENV_FILE: envFile, PYTHONUNBUFFERED: '1' }
    // 本地 HTTPS Git 服务器（自签证书）：后端的 git 子进程只通过 GIT_SSL_CAINFO 信任这张测试证书
    const openssl = process.env.E2E_OPENSSL || which('openssl')
    if (openssl) {
      state.git = startGitServer(state, openssl)
      backendEnv.GIT_SSL_CAINFO = state.git.certFile
    } else {
      log('未找到 openssl：不起 HTTPS Git 服务器，Git 同步用例跳过')
    }
    const backendDir = path.join(REPO_ROOT, 'backend')

    log('迁移数据库')
    execFileSync(python, ['scripts/migrate.py'], {
      cwd: backendDir,
      env: { ...process.env, ...backendEnv },
      stdio: ['ignore', fs.openSync(path.join(tmp, 'logs', 'migrate.log'), 'a'), fs.openSync(path.join(tmp, 'logs', 'migrate.log'), 'a')]
    })

    startProc(state, 'backend', python, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(ports.backend)], {
      cwd: backendDir, env: backendEnv
    })
    startProc(state, 'demo-site', crawloPython, [demoServer, '--port', String(ports.demo)])
    startProc(state, 'mock-webhook', process.execPath, [path.join(here, 'mock-webhook.js'), String(ports.webhook), String(ports.smtp)])
    // 前端：默认 build + preview（产物在临时目录，不在仓库里留 dist）。vite dev 首次访问新页面时会因依赖预构建
    // 整页刷新，导致用例偶发失败；E2E_FRONTEND_MODE=dev 可改用 dev server（调试前端时）
    const vite = path.join(FRONTEND_DIR, 'node_modules/vite/bin/vite.js')
    const viteEnv = { VITE_PORT: String(ports.frontend), VITE_PROXY_TARGET: state.backendUrl }
    if (process.env.E2E_FRONTEND_MODE === 'dev') {
      startProc(state, 'frontend', process.execPath, [vite, '--host', '127.0.0.1'], { cwd: FRONTEND_DIR, env: viteEnv })
    } else {
      const outDir = path.join(tmp, 'dist')
      log('构建前端（vite build）')
      execFileSync(process.execPath, [vite, 'build', '--outDir', outDir, '--emptyOutDir', '--logLevel', 'warn'], {
        cwd: FRONTEND_DIR, env: { ...process.env, ...viteEnv }, stdio: ['ignore', 'ignore', 'inherit']
      })
      startProc(state, 'frontend', process.execPath, [vite, 'preview', '--outDir', outDir, '--host', '127.0.0.1',
        '--port', String(ports.frontend), '--strictPort'], { cwd: FRONTEND_DIR, env: viteEnv })
    }
    const redisBin = process.env.E2E_REDIS_SERVER || which('redis-server')
    if (redisBin) {
      fs.mkdirSync(path.join(tmp, 'redis'))
      startProc(state, 'redis', redisBin, ['--port', String(ports.redis), '--bind', '127.0.0.1', '--save', '',
        '--appendonly', 'no', '--dir', path.join(tmp, 'redis')])
      state.redisUrl = `redis://127.0.0.1:${ports.redis}/0`
    } else {
      log('未找到 redis-server：死信 / 集群连接只测空状态')
    }

    await waitFor(() => httpOk(`${state.backendUrl}/api/v1/auth/config`), { timeout: 90000, what: '后端就绪' })
    await waitFor(() => httpOk(`${state.demoUrl}/news/1`), { what: '演示站点就绪' })
    await waitFor(() => httpOk(`${state.webhookUrl}/_requests`), { what: 'mock webhook 就绪' })
    await waitFor(() => portInUse(ports.smtp), { what: 'mock SMTP 就绪' })
    if (state.git) await waitFor(() => portInUse(ports.git), { what: 'HTTPS Git 服务器就绪' })
    await waitFor(() => httpOk(`${state.frontendUrl}/login`), { timeout: 90000, what: '前端就绪' })
    if (state.redisUrl) await waitFor(() => portInUse(ports.redis), { what: 'Redis 就绪' })

    // 本机 Agent：用平台接口建服务器 → 生成注册令牌 → 启动 crawlo_agent_v1.py
    const token = await apiLogin(state.backendUrl, 'admin', state.adminPassword)
    const server = await apiJson(state.backendUrl, token, 'POST', '/servers', {
      name: 'e2e-local', host: '127.0.0.1', labels: { e2e: 'true' }, slots_total: 4
    })
    const enroll = await apiJson(state.backendUrl, token, 'POST', `/servers/${server.id}/enroll-token`, {})
    const agentDir = path.join(tmp, 'agent')
    fs.mkdirSync(agentDir, { mode: 0o700 })
    const tokenFile = path.join(agentDir, 'enroll_token')
    fs.writeFileSync(tokenFile, enroll.enroll_token, { mode: 0o600 })
    startProc(state, 'agent', python, [path.join(REPO_ROOT, 'agent', 'crawlo_agent_v1.py'),
      '--server', state.backendUrl, '--state-dir', agentDir, '--enroll-token-file', tokenFile,
      '--python', crawloPython, '--slots', '4'])
    state.serverId = server.id
    state.serverName = server.name
    await waitFor(async () => {
      const s = await apiJson(state.backendUrl, token, 'GET', `/servers/${server.id}`)
      return s.agent_state === 'online'
    }, { timeout: 60000, interval: 1000, what: 'Agent 上线' })
    log(`栈已就绪：前端 ${state.frontendUrl}，后端 ${state.backendUrl}，临时目录 ${tmp}`)
    return state
  } catch (e) {
    log('启动失败：', e.message)
    for (const p of state.procs) {
      try { log(`--- ${p.name} 日志末尾 ---\n` + fs.readFileSync(p.log, 'utf8').slice(-2000)) } catch { /* 无日志 */ }
    }
    await stopStack(state)
    throw e
  }
}

/** 生成自签证书（仅 127.0.0.1 / localhost）并启动本地 HTTPS Git 服务器，返回 { baseUrl, reposRoot, certFile } */
function startGitServer(state, openssl) {
  const dir = path.join(state.tmp, 'git')
  const reposRoot = path.join(dir, 'repos')
  fs.mkdirSync(reposRoot, { recursive: true })
  const certFile = path.join(dir, 'cert.pem')
  const keyFile = path.join(dir, 'key.pem')
  execFileSync(openssl, ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', keyFile, '-out', certFile,
    '-days', '2', '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1,DNS:localhost'],
  { stdio: ['ignore', 'ignore', 'ignore'] })
  startProc(state, 'git-https', process.execPath, [path.join(here, 'git-https-server.js'), String(state.ports.git),
    reposRoot, certFile, keyFile])
  return { baseUrl: `https://127.0.0.1:${state.ports.git}`, reposRoot, certFile }
}

/**
 * 单独起第二个后端实例（独立 SQLite 库与临时目录，不影响共享栈），用于需要不同配置的用例（例如开放注册）。
 * 浏览器侧用 page.route 把 /api 请求转发到它即可复用同一个前端。返回 { url, adminPassword, stop() }。
 */
export async function startExtraBackend(overrides = {}, { python = process.env.CRAWLOPILOT_PYTHON || 'python3' } = {}) {
  fs.mkdirSync(E2E_ROOT, { recursive: true })
  const tmp = fs.mkdtempSync(path.join(E2E_ROOT, 'extra-backend-'))
  fs.mkdirSync(path.join(tmp, 'logs'))
  const p = port('E2E_EXTRA_BACKEND_PORT', 18101)
  if (await portInUse(p)) throw new Error(`端口 ${p}（extra backend）已被占用，请释放或用 E2E_EXTRA_BACKEND_PORT 覆盖`)
  const state = {
    tmp,
    procs: [],
    backendUrl: `http://127.0.0.1:${p}`,
    frontendUrl: `http://127.0.0.1:${port('E2E_FRONTEND_PORT', 3100)}`,
    adminPassword: `E2e-${crypto.randomBytes(9).toString('base64url')}9a`
  }
  const envFile = writeEnvFile(state, { overrides })
  const backendEnv = { CRAWLOPILOT_ENV_FILE: envFile, PYTHONUNBUFFERED: '1' }
  const backendDir = path.join(REPO_ROOT, 'backend')
  try {
    const migrateLog = fs.openSync(path.join(tmp, 'logs', 'migrate.log'), 'a')
    execFileSync(python, ['scripts/migrate.py'], { cwd: backendDir, env: { ...process.env, ...backendEnv }, stdio: ['ignore', migrateLog, migrateLog] })
    startProc(state, 'extra-backend', python, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(p)], {
      cwd: backendDir, env: backendEnv
    })
    await waitFor(() => httpOk(`${state.backendUrl}/api/v1/auth/config`), { timeout: 90000, what: '第二个后端就绪' })
  } catch (e) {
    await stopStack(state)
    throw e
  }
  return { url: state.backendUrl, adminPassword: state.adminPassword, stop: () => stopStack(state) }
}

export async function stopStack(state) {
  if (!state) return
  for (const p of [...state.procs].reverse()) {
    try { process.kill(-p.pid, 'SIGTERM') } catch { /* 已退出 */ }
  }
  const deadline = Date.now() + 8000
  for (const p of state.procs) {
    while (Date.now() < deadline) {
      try { process.kill(-p.pid, 0) } catch { break }
      await new Promise((r) => setTimeout(r, 200))
    }
    try { process.kill(-p.pid, 'SIGKILL') } catch { /* 已退出 */ }
  }
  if (!process.env.E2E_KEEP_TMP && state.tmp && state.tmp.startsWith(E2E_ROOT)) {
    fs.rmSync(state.tmp, { recursive: true, force: true })
  } else {
    log(`保留临时目录 ${state.tmp}`)
  }
}

// CLI：node e2e/stack/stack.js up —— 启动并保持运行，供手动调试或反复运行测试
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const cmd = process.argv[2]
  if (cmd !== 'up') {
    console.error('用法：node e2e/stack/stack.js up')
    process.exit(2)
  }
  const stateFile = process.env.E2E_STACK_STATE || DEFAULT_STATE_FILE
  const state = await startStack()
  fs.writeFileSync(stateFile, JSON.stringify(state, null, 2), { mode: 0o600 })
  log(`状态文件：${stateFile}（E2E_STACK_STATE=${stateFile} npx playwright test 复用此栈）；Ctrl+C 停止`)
  const shutdown = async () => {
    await stopStack(state)
    try { fs.unlinkSync(stateFile) } catch { /* 已删除 */ }
    process.exit(0)
  }
  process.on('SIGINT', shutdown)
  process.on('SIGTERM', shutdown)
  setInterval(() => {}, 1 << 30)
}
