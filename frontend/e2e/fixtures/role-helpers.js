// 按角色验证界面显隐（specs/role-visibility.spec.js）用的数据准备与断言辅助
import { Api, expect, poll, stackState, uniqName } from './index.js'
import { uniqIdent, uniqWebhook } from './admin-helpers.js'
import { buildCrawloProject } from './crawlo-project.js'

export const ROLE_PASSWORD = 'E2e-Passw0rd-1'

/**
 * 团队角色 → 权限码，与 backend/app/core/permissions.py 的 ROLE_PERMISSIONS 保持一致。
 * 用例会把它与 /auth/me 返回的团队权限逐一比对：后端改了角色预设而这里没同步时用例直接失败。
 */
const VIEWER = ['project:read', 'spider:read', 'code:read', 'task:read', 'schedule:read', 'node:read',
  'credential:read', 'alert:read', 'team:read']
const DEVELOPER = [...VIEWER, 'spider:write', 'code:write', 'task:run', 'schedule:write', 'node:use', 'credential:use']
const MAINTAINER = [...DEVELOPER, 'project:write', 'project:delete', 'spider:create', 'spider:delete', 'task:delete',
  'alert:write', 'credential:write', 'team:members', 'audit:read']
const OWNER = [...MAINTAINER, 'team:write', 'node:write']
export const ROLE_PERMS = {
  viewer: new Set(VIEWER),
  developer: new Set(DEVELOPER),
  maintainer: new Set(MAINTAINER),
  owner: new Set(OWNER)
}
export const PLATFORM_PERMS = ['platform:users', 'platform:teams', 'platform:nodes', 'platform:alerts',
  'platform:credentials', 'platform:tokens', 'platform:system', 'metrics:read']

/** 角色 → 是否拥有某权限（admin：平台管理员，全部权限） */
export function roleHas(role, perm) {
  if (role === 'admin') return true
  if (perm.startsWith('platform:') || perm === 'metrics:read') return false
  return ROLE_PERMS[role].has(perm)
}

/**
 * 在新团队里准备一整套资源（管理员接口）：
 * - 每个角色一个账号（owner / maintainer / developer / viewer，非平台管理员，不强制改密），另有一个其他团队的 outsider；
 * - 上传型项目：版本 #1（旧，显示"回滚到此版本"）、#2（当前）、#3（未发布，显示"发布"）；爬虫 ok + fail；项目级密钥；
 * - Git 型项目（不同步，只看"从 Git 同步"按钮）；
 * - 一次失败运行（触发团队告警规则 → 告警记录）、停用的调度、团队密钥、团队 Git 凭据、通知渠道、集群连接。
 */
export async function seedRoleTeam(api) {
  const st = stackState()
  const team = await api.post('/teams', { name: uniqName('role') })
  const otherTeam = await api.post('/teams', { name: uniqName('roleo') })
  const users = {}
  for (const role of ['owner', 'maintainer', 'developer', 'viewer']) {
    const username = uniqIdent(role.slice(0, 4))
    users[role] = await api.createUser({ username, password: ROLE_PASSWORD, teamId: team.id, role })
    users[role].username = username
  }
  const outsiderName = uniqIdent('outs')
  users.outsider = await api.createUser({ username: outsiderName, password: ROLE_PASSWORD, teamId: otherTeam.id, role: 'owner' })
  users.outsider.username = outsiderName

  const okName = uniqIdent('rok')
  const failName = uniqIdent('rfail')
  const spiderDefs = [{ name: okName, kind: 'ok' }, { name: failName, kind: 'fail' }]
  const seed = await api.seedProject({ name: uniqName('rolep'), teamId: team.id, spiders: spiderDefs })
  const zip = (tag) => buildCrawloProject({ pkg: seed.pkg, spiders: spiderDefs, demoUrl: st.demoUrl, tag })
  const rev2 = await api.uploadRevision(seed.project.id, zip('v2'), 'v2')
  await api.publish(seed.project.id, rev2.id)
  const rev3 = await api.uploadRevision(seed.project.id, zip('v3'), 'v3')
  const spiders = await poll(async () => {
    const l = await api.spiders(seed.project.id)
    return l.length >= 2 ? Object.fromEntries(l.map((s) => [s.name, s])) : null
  }, { what: '爬虫发现' })

  const gitProject = await api.post('/projects', {
    name: uniqName('roleg'), team_id: team.id, source_type: 'git', git_url: 'https://git.example.invalid/team/repo.git'
  })
  const projectSecret = await api.post('/secrets', {
    name: `RP_${uniqIdent('s').toUpperCase()}`, value: 'v-project', team_id: team.id, project_id: seed.project.id
  })
  const teamSecret = await api.post('/secrets', { name: `RT_${uniqIdent('s').toUpperCase()}`, value: 'v-team', team_id: team.id })
  const gitCred = await api.post('/git-credentials', {
    name: uniqName('rolec'), scope: 'team', team_id: team.id, auth_type: 'password', username: 'bot', password: 'x-token'
  })
  const channel = await api.post('/alerts/channels', {
    name: uniqName('rolech'), channel_type: 'webhook', team_id: team.id, config: { url: uniqWebhook('role').url }
  })
  const rule = await api.post('/alerts/rules', {
    name: uniqName('roler'), rule_type: 'run_failed', team_id: team.id, scope_type: 'spider',
    spider_id: spiders[failName].id, cooldown_minutes: 0, channel_ids: [channel.id]
  })
  const schedule = await api.post('/schedules', {
    spider_id: spiders[okName].id, name: uniqName('roles'), schedule_type: 'cron', cron_expr: '0 3 1 1 *',
    enabled: false, target: { any: true }
  })
  // 集群连接只用于鉴权检查（死信页按钮 / 接口 403），不实际查询；无 Redis 时填一个不可达地址
  const conn = await api.post('/cluster-connections', {
    name: uniqName('rolecc'), redis_url: st.redisUrl || 'redis://127.0.0.1:1/0', team_id: team.id
  })

  const run = await api.startRun(spiders[failName].id)
  await api.waitRun(run.id, ['failed'])
  const record = await poll(async () => api.items(await api.get(`/alerts/records?rule_id=${rule.id}&limit=20`))
    .find((r) => r.rule_id === rule.id), { what: '告警记录' })

  return {
    team, otherTeam, users, project: seed.project, pkg: seed.pkg, rev3, gitProject, spiders, okName, failName,
    okSpider: spiders[okName], failSpider: spiders[failName], projectSecret, teamSecret, gitCred, channel, rule,
    schedule, conn, run, record
  }
}

/** 各角色的接口客户端（登录 token） */
export async function roleApis(ctx) {
  const apis = { admin: await Api.login('admin', stackState().adminPassword) }
  for (const role of ['owner', 'maintainer', 'developer', 'viewer', 'outsider']) {
    apis[role] = await Api.login(ctx.users[role].username, ROLE_PASSWORD)
  }
  return apis
}

/** 浏览器以某个 token 登录（可预置 localStorage，如爬虫列表视图） */
export async function loginAs(page, token, path, storage = {}) {
  await page.goto('/login')
  await page.evaluate(({ t, extra }) => {
    localStorage.setItem('token', t)
    localStorage.removeItem('currentTeamId')
    for (const [k, v] of Object.entries(extra)) localStorage.setItem(k, v)
  }, { t: token, extra: storage })
  await page.goto(path)
}

/**
 * 断言一项界面元素的显隐 / 可用状态与角色权限一致。
 * check: { name, perm, uiPerm?, kind: 'visible' | 'switch' | 'enabled', loc: (page) => Locator }
 * uiPerm：界面实际依据的权限码与后端接口要求不同时填写（不一致本身记为缺陷，见 COVERAGE.md）
 */
export async function expectUi(page, role, check) {
  const allowed = roleHas(role, check.uiPerm || check.perm)
  const loc = check.loc(page)
  const kind = check.kind || 'visible'
  if (kind === 'visible') {
    if (allowed) await expect(loc, `${role}：应显示「${check.name}」`).toBeVisible()
    else await expect(loc, `${role}：应隐藏「${check.name}」`).toBeHidden()
  } else if (kind === 'switch') {
    await expect(loc, `${role}：「${check.name}」`).toBeVisible()
    if (allowed) await expect(loc, `${role}：「${check.name}」应可操作`).not.toHaveClass(/is-disabled/)
    else await expect(loc, `${role}：「${check.name}」应禁用`).toHaveClass(/is-disabled/)
  } else {
    if (allowed) await expect(loc, `${role}：「${check.name}」应可编辑`).toBeEnabled()
    else await expect(loc, `${role}：「${check.name}」应禁用`).toBeDisabled()
  }
  return allowed
}

/**
 * 没有权限的角色直接调接口，确认后端拒绝（403）。有权限的角色不调（避免改动共享数据）。
 * api: (ctx) => [method, path, body]
 */
export async function expectApiDenied(roleApi, role, check, ctx, status = 403) {
  if (!check.api || roleHas(role, check.perm)) return
  const [method, p, body] = check.api(ctx)
  const res = await roleApi.raw(method, p, body)
  expect(res.status, `${role}：${method} ${p}（${check.name}）应被拒绝：${JSON.stringify(res.data)}`).toBe(status)
}

/** 一个随便的 zip 内容（上传接口在校验包之前先鉴权） */
export function junkUpload() {
  const fd = new FormData()
  fd.append('file', new Blob([Buffer.from('not-a-zip')]), 'x.zip')
  return fd
}
