// E2E 公共夹具：栈信息、管理员 API 客户端、唯一名称、登录、常用数据准备。
// 约定：数据准备（前置条件）可以直接调接口；被测功能本身必须通过界面操作。
import { test as base, expect } from '@playwright/test'
import crypto from 'node:crypto'
import fs from 'node:fs'
import { buildCrawloProject } from './crawlo-project.js'

export { expect }

let cachedState = null
export function stackState() {
  if (cachedState) return cachedState
  const file = process.env.E2E_STACK_STATE
  if (!file || !fs.existsSync(file)) throw new Error('E2E_STACK_STATE 未设置或文件不存在（global-setup 未运行？）')
  cachedState = JSON.parse(fs.readFileSync(file, 'utf8'))
  return cachedState
}

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

/** 轮询直到 fn 返回真值 */
export async function poll(fn, { timeout = 60_000, interval = 1000, what = 'condition' } = {}) {
  const deadline = Date.now() + timeout
  let last
  while (Date.now() < deadline) {
    last = await fn()
    if (last) return last
    await sleep(interval)
  }
  throw new Error(`等待超时：${what}（最后一次结果 ${JSON.stringify(last)}）`)
}

export class ApiError extends Error {
  constructor(method, p, status, body) {
    super(`${method} ${p} → ${status} ${typeof body === 'string' ? body : JSON.stringify(body)}`)
    this.status = status
    this.body = body
  }
}

/** 直接调后端接口（Bearer：登录 token 或 API Token） */
export class Api {
  constructor(backendUrl, token) {
    this.base = `${backendUrl}/api/v1`
    this.backendUrl = backendUrl
    this.token = token
  }

  static async login(username, password) {
    const { backendUrl } = stackState()
    const res = await fetch(`${backendUrl}/api/v1/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ username, password })
    })
    const body = await res.json().catch(() => null)
    if (!res.ok) throw new ApiError('POST', '/auth/login', res.status, body)
    return new Api(backendUrl, body.access_token)
  }

  async raw(method, p, body, extraHeaders = {}) {
    const headers = { ...extraHeaders }
    if (this.token) headers.Authorization = `Bearer ${this.token}`
    let payload
    if (body instanceof FormData) payload = body
    else if (body !== undefined) {
      headers['Content-Type'] = 'application/json'
      payload = JSON.stringify(body)
    }
    const res = await fetch(`${this.base}${p}`, { method, headers, body: payload })
    const text = await res.text()
    let data = text
    try { data = text ? JSON.parse(text) : null } catch { /* 非 JSON */ }
    return { status: res.status, data }
  }

  async req(method, p, body) {
    const { status, data } = await this.raw(method, p, body)
    if (status >= 400) throw new ApiError(method, p, status, data)
    return data
  }

  get(p) { return this.req('GET', p) }
  post(p, body = {}) { return this.req('POST', p, body) }
  put(p, body) { return this.req('PUT', p, body) }
  patch(p, body) { return this.req('PATCH', p, body) }
  del(p) { return this.req('DELETE', p) }

  items(data) {
    return Array.isArray(data) ? data : (data?.items || [])
  }

  // ---------- 常用数据准备 ----------

  async me() { return this.get('/auth/me') }

  async defaultTeamId() {
    const me = await this.me()
    return (me.teams.find((t) => t.slug === 'default') || me.teams[0]).id
  }

  async createUser({ username, password, teamId, role = 'developer', isSuperuser = false, mustChange = false }) {
    return this.post('/users', {
      username, password, is_superuser: isSuperuser, must_change_password: mustChange,
      teams: teamId ? [{ team_id: teamId, role }] : []
    })
  }

  async createProject({ name, teamId, description }) {
    return this.post('/projects', { name, team_id: teamId || await this.defaultTeamId(), source_type: 'upload', description })
  }

  async uploadRevision(projectId, zipPath, message) {
    const fd = new FormData()
    fd.append('file', new Blob([fs.readFileSync(zipPath)]), zipPath.split('/').pop())
    if (message) fd.append('message', message)
    return this.req('POST', `/projects/${projectId}/revisions`, fd)
  }

  async publish(projectId, revisionId) {
    return this.post(`/projects/${projectId}/revisions/${revisionId}/publish`, {})
  }

  async spiders(projectId) {
    return this.items(await this.get(`/spiders?project_id=${projectId}&limit=100`))
  }

  /** 建项目 → 上传 → 发布，返回 { project, revision, spiders: {name: spider} } */
  async seedProject({ name, spiders = [{ name: 'ok', kind: 'ok' }], publish = true, teamId, pkg }) {
    const st = stackState()
    const project = await this.createProject({ name, teamId })
    const pkgName = pkg || `e2e_${crypto.randomBytes(3).toString('hex')}`
    const zip = buildCrawloProject({ pkg: pkgName, spiders, demoUrl: st.demoUrl })
    const revision = await this.uploadRevision(project.id, zip)
    const result = { project, revision, pkg: pkgName, spiders: {} }
    if (publish) {
      await this.publish(project.id, revision.id)
      const list = await poll(async () => {
        const l = await this.spiders(project.id)
        return l.length >= spiders.length ? l : null
      }, { what: '爬虫发现' })
      for (const s of list) result.spiders[s.name] = s
    }
    return result
  }

  async startRun(spiderId, extra = {}) {
    const { serverId } = stackState()
    return this.post('/runs', { spider_id: spiderId, target: { server_id: serverId }, ...extra })
  }

  async waitRun(runId, statuses = ['success', 'failed', 'cancelled', 'lost'], timeout = 90_000) {
    return poll(async () => {
      const r = await this.get(`/runs/${runId}`)
      return statuses.includes(String(r.status).toLowerCase()) ? r : null
    }, { timeout, what: `运行 #${runId} 进入 ${statuses.join('/')}` })
  }
}

/** 测试内唯一名称：e2e-<短标签>-<随机> */
export function uniqName(label = 't') {
  return `e2e-${label}-${crypto.randomBytes(3).toString('hex')}`
}

/** 浏览器里以某个账号登录（接口拿 token 写入 localStorage），不经过登录页 */
export async function loginWithToken(page, token, path = '/dashboard') {
  await page.goto('/login')
  await page.evaluate((t) => {
    localStorage.setItem('token', t)
    localStorage.removeItem('currentTeamId')
  }, token)
  await page.goto(path)
}

/** 等待 Element Plus 消息提示 */
export async function expectMessage(page, text) {
  await expect(page.locator('.el-message').filter({ hasText: text }).first()).toBeVisible()
}

/** 选择 el-select 的选项：点开下拉再点可见选项；列表刷新会重建下拉（或点到正在淡出的旧下拉），失败时重开再选 */
export async function chooseOption(page, selectLocator, optionText, filterText) {
  await expect(async () => {
    await selectLocator.click({ timeout: 3000 })
    if (filterText) await selectLocator.locator('input').fill(filterText, { timeout: 3000 })
    await page.locator('.el-select-dropdown__item:visible').filter({ hasText: optionText }).first().click({ timeout: 3000 })
  }).toPass({ timeout: 20_000 })
}

/** 当前可见的对话框（el-dialog）；可按标题过滤 */
export function dialog(page, title) {
  const d = page.locator('.el-dialog:visible, .el-overlay-dialog:visible .el-dialog')
  return title ? d.filter({ has: page.locator('.el-dialog__header', { hasText: title }) }).first() : d.first()
}

/** scope 可以是 Page 或 Locator：取所属 Page（用于构造 has 子定位器） */
function pageOf(scope) {
  return typeof scope.page === 'function' ? scope.page() : scope
}

/** el-form-item 内的输入框（按标签文字定位） */
export function formItem(scope, label) {
  return scope.locator('.el-form-item').filter({ has: pageOf(scope).locator('.el-form-item__label', { hasText: label }) }).first()
}

/** 确认 ElMessageBox */
export async function confirmBox(page, buttonText = '确定') {
  const box = page.locator('.el-message-box:visible')
  await box.getByRole('button', { name: buttonText }).click()
}

/** 表格中某个单元格恰好是该值（如运行 ID，可带 # 前缀）的行：避免 ID "2" 误匹配时间等其他文字 */
export function rowWithCell(scope, value) {
  const escaped = String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return scope.locator('.el-table__body tr').filter({ has: pageOf(scope).locator('td', { hasText: new RegExp(`^\\s*#?${escaped}\\s*$`) }) })
}

/** 表格中包含指定文字的行 */
export function tableRow(scope, text) {
  return scope.locator('.el-table__body tr').filter({ hasText: text }).first()
}

export const test = base.extend({
  // eslint-disable-next-line no-empty-pattern
  stack: async ({}, use) => { await use(stackState()) },
  // 每个用例一个新的管理员 token（不同用例互不影响；登出 / 改密只在专用账号上做）
  api: async ({ stack }, use) => { await use(await Api.login('admin', stack.adminPassword)) },
  // 已以管理员登录的页面
  adminPage: async ({ page, api }, use) => {
    await loginWithToken(page, api.token, '/dashboard')
    // 侧边栏主菜单（管理员另有"系统管理"子菜单，也是 .el-menu，只取第一个）
    await expect(page.locator('.el-aside .el-menu').first()).toBeVisible()
    await use(page)
  }
})
