// 按角色验证写操作按钮的显隐（页面 × 角色表驱动）：
// 平台管理员 admin（对照组，验证定位器本身正确）/ 团队 owner / maintainer / developer / viewer。
// 期望值由 backend/app/core/permissions.py 的角色预设（fixtures/role-helpers.js 的 ROLE_PERMS）推出；
// 界面隐藏 / 禁用的操作再用该角色的 token 直接调接口，确认后端返回 403（跨团队为 404）。
import { Api, expect, poll, rowWithCell, stackState, tableRow } from '../fixtures/index.js'
import { test } from '../fixtures/admin-helpers.js'
import {
  ROLE_PERMS, expectApiDenied, expectUi, junkUpload, loginAs, roleApis, roleHas, seedRoleTeam
} from '../fixtures/role-helpers.js'

const ROLES = ['admin', 'owner', 'maintainer', 'developer', 'viewer']

const revRow = (page, seq) => page.locator('.project-revisions-tab > .el-card .el-table__body tr')
  .filter({ has: page.locator('.rev-seq', { hasText: new RegExp(`^#${seq}$`) }) })
const projectSpiderRow = (page, ctx) => page.locator('.project-spiders-tab > .el-card .el-table__body tr')
  .filter({ hasText: `${ctx.pkg}.spiders.${ctx.okName}` })

/**
 * 页面 × 操作矩阵。每个页面：
 *   path(ctx)       打开的地址；open?(page, ctx) 打开后的准备操作（切页签 / 选团队）；
 *   ready(page, ctx) 页面数据已加载的标志（之后才判断"隐藏"，避免空页面误判）；extra?(page, ctx, role) 额外断言；
 *   checks[]        { name, perm（后端接口要求的权限）, uiPerm?, kind, loc(page, ctx), api?(ctx) → [method, path, body] }
 */
const PAGES = [
  {
    name: '项目列表',
    path: () => '/projects',
    ready: (page, ctx) => tableRow(page, ctx.project.name),
    checks: [
      { name: '创建项目', perm: 'project:write', loc: (page) => page.getByRole('button', { name: '创建项目' }),
        api: (ctx) => ['POST', '/projects', { name: `${ctx.project.name}-x`, team_id: ctx.team.id, source_type: 'upload' }] },
      { name: '编辑项目', perm: 'project:write', loc: (page, ctx) => tableRow(page, ctx.project.name).getByRole('button', { name: '编辑' }),
        api: (ctx) => ['PATCH', `/projects/${ctx.project.id}`, { description: 'x' }] },
      { name: '删除项目', perm: 'project:delete', loc: (page, ctx) => tableRow(page, ctx.project.name).getByRole('button', { name: '删除' }),
        api: (ctx) => ['DELETE', `/projects/${ctx.project.id}`] }
    ]
  },
  {
    name: '项目工作台 · 代码',
    path: (ctx) => `/projects/${ctx.project.id}?tab=code`,
    ready: (page) => page.locator('.project-code-tab').getByText('当前版本摘要'),
    checks: [
      { name: '上传新版本（摘要卡）', perm: 'code:write',
        loc: (page) => page.locator('.project-code-tab .card-actions').getByRole('button', { name: '上传新版本' }),
        api: (ctx) => ['POST', `/projects/${ctx.project.id}/revisions`, junkUpload()] }
    ]
  },
  {
    name: '项目工作台 · 版本',
    path: (ctx) => `/projects/${ctx.project.id}?tab=revisions`,
    ready: (page) => revRow(page, 1),
    checks: [
      { name: '上传新版本', perm: 'code:write',
        loc: (page) => page.locator('.project-revisions-tab .tab-toolbar').getByRole('button', { name: '上传新版本' }) },
      // 界面按 project:write 显示"发布 / 回滚"，后端发布接口要求 code:write（不一致，见 COVERAGE.md"发现的缺陷"）
      { name: '发布（#3）', perm: 'code:write', uiPerm: 'project:write',
        loc: (page) => revRow(page, 3).getByRole('button', { name: '发布' }),
        api: (ctx) => ['POST', `/projects/${ctx.project.id}/revisions/${ctx.rev3.id}/publish`, {}] },
      { name: '回滚到此版本（#1）', perm: 'code:write', uiPerm: 'project:write',
        loc: (page) => revRow(page, 1).getByRole('button', { name: '回滚到此版本' }) }
    ]
  },
  {
    name: '项目工作台 · Git 同步',
    path: (ctx) => `/projects/${ctx.gitProject.id}?tab=code`,
    ready: (page) => page.locator('.project-code-tab').getByText('还没有当前版本'),
    checks: [
      { name: '从 Git 同步', perm: 'code:write', loc: (page) => page.locator('.project-code-tab').getByRole('button', { name: '从 Git 同步' }),
        api: (ctx) => ['POST', `/projects/${ctx.gitProject.id}/sync`, {}] }
    ]
  },
  {
    name: '项目工作台 · 爬虫',
    path: (ctx) => `/projects/${ctx.project.id}?tab=spiders`,
    ready: (page, ctx) => projectSpiderRow(page, ctx),
    checks: [
      { name: '立即发现', perm: 'code:write', loc: (page) => page.locator('.project-spiders-tab').getByRole('button', { name: '立即发现' }),
        api: (ctx) => ['POST', `/projects/${ctx.project.id}/discover`, {}] },
      { name: '登记爬虫', perm: 'spider:create', loc: (page) => page.locator('.project-spiders-tab').getByRole('button', { name: '登记爬虫' }),
        api: (ctx) => ['POST', '/spiders', { name: 'role_x', project_id: ctx.project.id }] },
      { name: '启用开关', perm: 'spider:write', kind: 'switch', loc: (page, ctx) => projectSpiderRow(page, ctx).locator('.el-switch'),
        api: (ctx) => ['PATCH', `/spiders/${ctx.okSpider.id}`, { enabled: false }] },
      { name: '运行', perm: 'task:run', loc: (page, ctx) => projectSpiderRow(page, ctx).getByRole('button', { name: '运行' }),
        api: (ctx) => ['POST', '/runs', { spider_id: ctx.okSpider.id, target: { any: true } }] }
    ]
  },
  {
    name: '项目工作台 · 设置',
    path: (ctx) => `/projects/${ctx.project.id}?tab=settings`,
    ready: (page, ctx) => page.locator('.el-table__body tr').filter({ hasText: ctx.projectSecret.name }),
    checks: [
      { name: '项目名称输入框', perm: 'project:write', kind: 'enabled',
        loc: (page) => page.locator('.el-form-item').filter({ hasText: '项目名称' }).locator('input').first() },
      { name: '保存设置', perm: 'project:write', loc: (page) => page.locator('.settings-save').getByRole('button', { name: '保存设置' }),
        api: (ctx) => ['PATCH', `/projects/${ctx.project.id}`, { description: 'x' }] },
      { name: '新建密钥（项目级）', perm: 'credential:write', loc: (page) => page.getByRole('button', { name: '新建密钥' }),
        api: (ctx) => ['POST', '/secrets', { name: 'ROLE_X', value: 'x', team_id: ctx.team.id, project_id: ctx.project.id }] },
      { name: '密钥行：编辑/改值', perm: 'credential:write',
        loc: (page, ctx) => tableRow(page, ctx.projectSecret.name).getByRole('button', { name: '编辑/改值' }),
        api: (ctx) => ['PATCH', `/secrets/${ctx.projectSecret.id}`, { description: 'x' }] }
    ]
  },
  {
    name: '爬虫列表',
    path: (ctx) => `/spiders?project_id=${ctx.project.id}`,
    storage: { spiderViewMode: 'list' },
    ready: (page, ctx) => tableRow(page, ctx.okName),
    checks: [
      { name: '登记爬虫', perm: 'spider:create', loc: (page) => page.getByRole('button', { name: '登记爬虫' }) },
      { name: '运行', perm: 'task:run', loc: (page, ctx) => tableRow(page, ctx.okName).getByRole('button', { name: '运行' }) },
      { name: '编辑', perm: 'spider:write', loc: (page, ctx) => tableRow(page, ctx.okName).getByRole('button', { name: '编辑' }) },
      { name: '删除', perm: 'spider:delete', loc: (page, ctx) => tableRow(page, ctx.okName).getByRole('button', { name: '删除' }),
        api: (ctx) => ['DELETE', `/spiders/${ctx.okSpider.id}`] }
    ]
  },
  {
    name: '爬虫详情',
    path: (ctx) => `/spiders/${ctx.okSpider.id}`,
    ready: (page) => page.getByRole('button', { name: '前往项目' }),
    checks: [
      { name: '运行', perm: 'task:run', loc: (page) => page.getByRole('button', { name: '运行', exact: true }),
        api: (ctx) => ['POST', `/spiders/${ctx.okSpider.id}/run`, {}] },
      { name: '删除', perm: 'spider:delete', loc: (page) => page.locator('.top-bar-right').getByRole('button', { name: '删除' }) }
    ]
  },
  {
    name: '爬虫详情 · 设置',
    path: (ctx) => `/spiders/${ctx.okSpider.id}`,
    open: async (page) => { await page.locator('.el-tabs__item', { hasText: '设置' }).click() },
    ready: (page) => page.locator('.el-form-item__label', { hasText: '断点续爬' }).first(),
    checks: [
      { name: '爬虫名称输入框', perm: 'spider:write', kind: 'enabled',
        loc: (page) => page.locator('.el-form-item').filter({ hasText: '爬虫名称' }).locator('input').first() },
      { name: '保存设置', perm: 'spider:write', loc: (page) => page.locator('.settings-save').getByRole('button', { name: '保存设置' }),
        api: (ctx) => ['PATCH', `/spiders/${ctx.okSpider.id}`, { description: 'x' }] }
    ]
  },
  {
    name: '任务列表',
    path: () => '/tasks',
    ready: (page, ctx) => rowWithCell(page, ctx.run.id),
    checks: [
      { name: '停止', perm: 'task:run', loc: (page, ctx) => rowWithCell(page, ctx.run.id).getByRole('button', { name: '停止' }),
        api: (ctx) => ['POST', `/runs/${ctx.run.id}/stop`, {}] },
      { name: '重试', perm: 'task:run', loc: (page, ctx) => rowWithCell(page, ctx.run.id).getByRole('button', { name: '重试' }),
        api: (ctx) => ['POST', `/execution/tasks/${ctx.run.id}/retry`, {}] },
      { name: '删除', perm: 'task:delete', loc: (page, ctx) => rowWithCell(page, ctx.run.id).getByRole('button', { name: '删除' }),
        api: (ctx) => ['DELETE', `/execution/tasks/${ctx.run.id}`] }
    ]
  },
  {
    name: '任务详情',
    path: (ctx) => `/tasks/${ctx.run.id}`,
    ready: (page) => page.locator('.el-page-header .el-tag').filter({ hasText: '失败' }).first(),
    checks: [
      { name: '重试', perm: 'task:run', loc: (page) => page.locator('.el-page-header').getByRole('button', { name: '重试' }),
        api: (ctx) => ['POST', `/execution/tasks/${ctx.run.id}/retry`, {}] }
    ]
  },
  {
    name: '定时任务',
    path: () => '/schedules',
    ready: (page, ctx) => tableRow(page, ctx.okName),
    checks: [
      { name: '新建定时任务', perm: 'schedule:write', loc: (page) => page.getByRole('button', { name: '新建定时任务' }),
        api: (ctx) => ['POST', '/schedules', { spider_id: ctx.okSpider.id, schedule_type: 'cron', cron_expr: '0 3 1 1 *', enabled: false, target: { any: true } }] },
      { name: '启停开关', perm: 'schedule:write', kind: 'switch', loc: (page, ctx) => tableRow(page, ctx.okName).locator('.el-switch'),
        api: (ctx) => ['POST', `/schedules/${ctx.schedule.id}/enable`, {}] },
      { name: '编辑', perm: 'schedule:write', loc: (page, ctx) => tableRow(page, ctx.okName).getByRole('button', { name: '编辑' }),
        api: (ctx) => ['PATCH', `/schedules/${ctx.schedule.id}`, { cron_expr: '0 4 1 1 *' }] },
      { name: '运行（立即执行）', perm: 'schedule:write', loc: (page, ctx) => tableRow(page, ctx.okName).getByRole('button', { name: '运行' }),
        api: (ctx) => ['POST', `/schedules/${ctx.schedule.id}/run-now`, {}] },
      { name: '删除', perm: 'schedule:write', loc: (page, ctx) => tableRow(page, ctx.okName).getByRole('button', { name: '删除' }),
        api: (ctx) => ['DELETE', `/schedules/${ctx.schedule.id}`] }
    ]
  },
  {
    name: '团队（成员 / 密钥 / Git 凭据）',
    path: () => '/teams',
    ready: (page, ctx) => page.locator('.team-name', { hasText: ctx.team.name }),
    open: async (page, ctx) => {
      // 管理员能看到全部团队：点选本用例的团队；团队成员只有这一个团队（自动选中）
      await page.locator('.el-table__body tr').filter({ hasText: ctx.team.name }).first().click()
    },
    checks: [
      { name: '新建团队', perm: 'platform:teams', loc: (page) => page.getByRole('button', { name: '新建团队' }),
        api: () => ['POST', '/teams', { name: `role-x-${Date.now()}` }] },
      { name: '编辑团队', perm: 'team:write', loc: (page) => page.locator('.detail-actions').getByRole('button', { name: '编辑' }),
        api: (ctx) => ['PATCH', `/teams/${ctx.team.id}`, { description: 'x' }] },
      { name: '归档团队', perm: 'team:write', loc: (page) => page.locator('.detail-actions').getByRole('button', { name: '归档' }),
        api: (ctx) => ['DELETE', `/teams/${ctx.team.id}`] },
      { name: '添加成员', perm: 'team:members', loc: (page) => page.getByRole('button', { name: '添加成员' }),
        api: (ctx) => ['POST', `/teams/${ctx.team.id}/members`, { user_id: ctx.users.outsider.id, role: 'viewer' }] },
      { name: '成员行（viewer）：移出', perm: 'team:members',
        loc: (page, ctx) => tableRow(page, ctx.users.viewer.username).getByRole('button', { name: '移出' }),
        api: (ctx) => ['DELETE', `/teams/${ctx.team.id}/members/${ctx.users.viewer.id}`] },
      { name: 'Git 凭据页签', perm: 'credential:write', loc: (page) => page.locator('.el-tabs__item', { hasText: 'Git 凭据' }),
        api: (ctx) => ['POST', '/git-credentials', { name: 'role-x', scope: 'team', team_id: ctx.team.id, auth_type: 'password', username: 'u', password: 'p' }] },
      { name: '密钥页签', perm: 'credential:read', loc: (page) => page.locator('.el-tabs__item', { hasText: '密钥' }) }
    ],
    extra: async (page, ctx, role) => {
      // 成员行（owner）：maintainer 不能任免 owner，owner / 平台管理员可以
      const ownerRow = tableRow(page, ctx.users.owner.username)
      if (role === 'owner' || role === 'admin') await expect(ownerRow.getByRole('button', { name: '移出' })).toBeVisible()
      else await expect(ownerRow.getByRole('button', { name: '移出' })).toBeHidden()
      // 密钥页签：新建按钮与行操作按 credential:write
      await page.locator('.el-tabs__item', { hasText: '密钥' }).click()
      const secretRow = tableRow(page, ctx.teamSecret.name)
      await expect(secretRow).toBeVisible()
      const canWrite = roleHas(role, 'credential:write')
      for (const loc of [page.getByRole('button', { name: '新建密钥' }), secretRow.getByRole('button', { name: '删除' })]) {
        if (canWrite) await expect(loc).toBeVisible()
        else await expect(loc).toBeHidden()
      }
      if (canWrite) {
        // Git 凭据页签：团队凭据可见且有编辑入口
        await page.locator('.el-tabs__item', { hasText: 'Git 凭据' }).click()
        await expect(tableRow(page, ctx.gitCred.name)).toBeVisible()
      }
    }
  },
  {
    name: '告警规则',
    path: () => '/alerts/rules',
    ready: (page, ctx) => tableRow(page, ctx.rule.name),
    checks: [
      { name: '新建规则', perm: 'alert:write', loc: (page) => page.getByRole('button', { name: '新建规则' }),
        api: (ctx) => ['POST', '/alerts/rules', { name: 'role-x', rule_type: 'run_failed', team_id: ctx.team.id, scope_type: 'team' }] },
      { name: '启用开关', perm: 'alert:write', kind: 'switch', loc: (page, ctx) => tableRow(page, ctx.rule.name).locator('.el-switch'),
        api: (ctx) => ['PATCH', `/alerts/rules/${ctx.rule.id}`, { enabled: false }] },
      { name: '静默', perm: 'alert:write', loc: (page, ctx) => tableRow(page, ctx.rule.name).getByRole('button', { name: '静默' }),
        api: (ctx) => ['POST', `/alerts/rules/${ctx.rule.id}/silence`, { minutes: 5 }] },
      { name: '编辑', perm: 'alert:write', loc: (page, ctx) => tableRow(page, ctx.rule.name).getByRole('button', { name: '编辑' }) },
      { name: '删除', perm: 'alert:write', loc: (page, ctx) => tableRow(page, ctx.rule.name).getByRole('button', { name: '删除' }),
        api: (ctx) => ['DELETE', `/alerts/rules/${ctx.rule.id}`] }
    ],
    extra: async (page, ctx, role) => {
      const ro = tableRow(page, ctx.rule.name).getByText('只读')
      if (roleHas(role, 'alert:write')) await expect(ro).toBeHidden()
      else await expect(ro).toBeVisible()
    }
  },
  {
    name: '通知渠道',
    path: () => '/alerts/channels',
    ready: (page, ctx) => tableRow(page, ctx.channel.name),
    checks: [
      { name: '新建渠道', perm: 'alert:write', loc: (page) => page.getByRole('button', { name: '新建渠道' }),
        api: (ctx) => ['POST', '/alerts/channels', { name: 'role-x', channel_type: 'webhook', team_id: ctx.team.id, config: { url: 'http://127.0.0.1:1/x' } }] },
      { name: '启用开关', perm: 'alert:write', kind: 'switch', loc: (page, ctx) => tableRow(page, ctx.channel.name).locator('.el-switch'),
        api: (ctx) => ['PATCH', `/alerts/channels/${ctx.channel.id}`, { enabled: false }] },
      { name: '测试发送', perm: 'alert:write', loc: (page, ctx) => tableRow(page, ctx.channel.name).getByRole('button', { name: '测试发送' }),
        api: (ctx) => ['POST', `/alerts/channels/${ctx.channel.id}/test`, {}] },
      { name: '编辑', perm: 'alert:write', loc: (page, ctx) => tableRow(page, ctx.channel.name).getByRole('button', { name: '编辑' }) },
      { name: '删除', perm: 'alert:write', loc: (page, ctx) => tableRow(page, ctx.channel.name).getByRole('button', { name: '删除' }),
        api: (ctx) => ['DELETE', `/alerts/channels/${ctx.channel.id}`] }
    ]
  },
  {
    name: '告警记录',
    path: () => '/alerts/records',
    ready: (page, ctx) => tableRow(page, ctx.rule.name),
    checks: [
      { name: '批量确认', perm: 'alert:write', loc: (page) => page.getByRole('button', { name: /批量确认/ }),
        api: (ctx) => ['POST', '/alerts/records/batch-ack', { ids: [ctx.record.id] }] },
      { name: '勾选列', perm: 'alert:write', loc: (page, ctx) => tableRow(page, ctx.rule.name).locator('.el-checkbox') },
      { name: '确认', perm: 'alert:write', loc: (page, ctx) => tableRow(page, ctx.rule.name).getByRole('button', { name: '确认' }),
        api: (ctx) => ['POST', `/alerts/records/${ctx.record.id}/ack`, {}] },
      { name: '解决', perm: 'alert:write', loc: (page, ctx) => tableRow(page, ctx.rule.name).getByRole('button', { name: '解决' }),
        api: (ctx) => ['POST', `/alerts/records/${ctx.record.id}/resolve`, {}] }
    ]
  },
  {
    name: '死信管理',
    path: () => '/dead-letters',
    ready: (page) => page.getByRole('button', { name: '查询' }),
    checks: [
      { name: '管理连接', perm: 'credential:write', loc: (page) => page.getByRole('button', { name: '管理连接' }),
        api: (ctx) => ['PATCH', `/cluster-connections/${ctx.conn.id}`, { description: 'x' }] },
      { name: '重试选中', perm: 'task:run', loc: (page) => page.getByRole('button', { name: '重试选中' }),
        api: (ctx) => ['POST', '/dead-letter/retry', { cluster_connection_id: ctx.conn.id, project: 'p', spider: 's', ids: ['1-0'] }] },
      { name: '重试全部', perm: 'task:run', loc: (page) => page.getByRole('button', { name: /重试全部/ }) },
      { name: '丢弃选中', perm: 'task:delete', loc: (page) => page.getByRole('button', { name: '丢弃选中' }),
        api: (ctx) => ['DELETE', '/dead-letter/messages', { cluster_connection_id: ctx.conn.id, project: 'p', spider: 's', ids: ['1-0'] }] }
    ]
  }
]

/** 侧边栏菜单与平台页（服务器 / 用户管理 / 安全审计 / 升级待办） */
const MENUS = [
  { name: '服务器', perm: 'platform:nodes', path: '/servers', api: () => ['POST', '/servers', { name: 'role-x', host: '127.0.0.9' }] },
  { name: '用户管理', perm: 'platform:users', path: '/users', api: () => ['GET', '/users'] },
  { name: '安全审计', perm: 'audit:read', path: '/audit', api: () => ['GET', '/audit/logs'] },
  { name: '升级待办', perm: 'audit:read', path: '/governance/todos', api: () => ['GET', '/governance/todos'] }
]

test.describe('按角色的按钮显隐（页面 × 角色）', () => {
  let ctx
  let apis

  test.beforeAll(async () => {
    test.setTimeout(240_000)
    const admin = await Api.login('admin', stackState().adminPassword)
    ctx = await seedRoleTeam(admin)
    apis = await roleApis(ctx)
  })

  test('角色预设：/auth/me 的团队权限与 core/permissions.py 一致', async () => {
    for (const role of ['owner', 'maintainer', 'developer', 'viewer']) {
      const me = await apis[role].me()
      const t = me.teams.find((x) => x.id === ctx.team.id)
      expect(t.role).toBe(role)
      expect(new Set(t.permissions), role).toEqual(ROLE_PERMS[role])
      expect(me.platform_permissions, role).toEqual([])
    }
  })

  for (const pg of PAGES) {
    for (const role of ROLES) {
      test(`${pg.name} · ${role}`, async ({ page }) => {
        await loginAs(page, apis[role].token, pg.path(ctx), pg.storage)
        if (pg.open) await pg.open(page, ctx)
        await expect(pg.ready(page, ctx)).toBeVisible()
        for (const check of pg.checks) {
          await test.step(check.name, () => expectUi(page, role, { ...check, loc: (p) => check.loc(p, ctx) }))
        }
        if (pg.extra) await test.step('其他', () => pg.extra(page, ctx, role))
        if (role !== 'admin') {
          for (const check of pg.checks) await expectApiDenied(apis[role], role, check, ctx)
        }
      })
    }
  }

  for (const role of ROLES) {
    test(`菜单与平台页 · ${role}`, async ({ page }) => {
      await loginAs(page, apis[role].token, '/dashboard')
      const aside = page.locator('.el-aside')
      await expect(aside.locator('.el-menu-item', { hasText: '死信管理' })).toBeAttached()
      // 展开"系统管理"（有子项时才出现）
      const sys = aside.locator('.el-sub-menu__title', { hasText: '系统管理' })
      const anySys = MENUS.some((m) => m.name !== '服务器' && roleHas(role, m.perm))
      if (anySys) await sys.click()
      else await expect(sys).toBeHidden()
      for (const m of MENUS) {
        const item = aside.locator('.el-menu-item', { hasText: m.name })
        if (roleHas(role, m.perm)) await expect(item, `${role}：菜单「${m.name}」`).toBeVisible()
        else await expect(item, `${role}：菜单「${m.name}」`).toBeHidden()
      }
      for (const m of MENUS) {
        await page.goto(m.path)
        if (roleHas(role, m.perm)) await expect(page).toHaveURL(new RegExp(m.path.replace(/\//g, '\\/')))
        else await expect(page, `${role}：直接访问 ${m.path} 应跳回仪表盘`).toHaveURL(/\/dashboard/)
        if (role !== 'admin') await expectApiDenied(apis[role], role, m, ctx)
      }
      if (!roleHas(role, 'audit:read')) return
      // 安全审计：登录日志页签只给平台管理员；非管理员只看有 audit:read 的团队
      await page.goto('/audit')
      const loginTab = page.locator('.el-tabs__item', { hasText: '登录日志' })
      if (role === 'admin') {
        await expect(loginTab).toBeVisible()
        return
      }
      await expect(loginTab).toBeHidden()
      await expect(page.locator('.page-subtitle')).toContainText('只显示你有 audit:read 的团队的记录')
      await expect(page.locator('.el-table__body tr').first()).toBeVisible()
      const logs = await apis[role].get('/audit/logs?limit=200')
      expect(logs.items.length).toBeGreaterThan(0)
      expect(new Set(logs.items.map((x) => x.team_id))).toEqual(new Set([ctx.team.id]))
      // 指定无 audit:read 的团队：404；登录日志接口只返回本人的记录
      expect((await apis[role].raw('GET', `/audit/logs?team_id=${ctx.otherTeam.id}`)).status).toBe(404)
      const ll = await apis[role].get('/auth/login-logs?limit=100')
      expect(new Set(ll.items.map((x) => x.username))).toEqual(new Set([ctx.users[role].username]))
    })
  }

  test('跨团队：其他团队的 owner 对本团队资源的写操作返回 404', async () => {
    const out = apis.outsider
    const cases = [
      ['PATCH', `/projects/${ctx.project.id}`, { description: 'x' }],
      ['DELETE', `/projects/${ctx.project.id}`],
      ['POST', `/projects/${ctx.project.id}/revisions/${ctx.rev3.id}/publish`, {}],
      ['PATCH', `/spiders/${ctx.okSpider.id}`, { description: 'x' }],
      ['DELETE', `/spiders/${ctx.okSpider.id}`],
      ['POST', '/runs', { spider_id: ctx.okSpider.id, target: { any: true } }],
      ['POST', `/runs/${ctx.run.id}/stop`, {}],
      ['DELETE', `/execution/tasks/${ctx.run.id}`],
      ['POST', `/schedules/${ctx.schedule.id}/run-now`, {}],
      ['DELETE', `/schedules/${ctx.schedule.id}`],
      ['DELETE', `/secrets/${ctx.teamSecret.id}`],
      ['DELETE', `/alerts/rules/${ctx.rule.id}`],
      ['DELETE', `/alerts/channels/${ctx.channel.id}`],
      ['POST', `/alerts/records/${ctx.record.id}/ack`, {}],
      ['DELETE', `/cluster-connections/${ctx.conn.id}`]
    ]
    for (const [method, p, body] of cases) {
      const res = await out.raw(method, p, body)
      expect(res.status, `${method} ${p}：${JSON.stringify(res.data)}`).toBe(404)
    }
  })

  test('受限 API Token（缺少 node / schedule / alert / credential 读权限）：仪表盘卡片"无权查看"、项目密钥提示无权限', async ({ page }) => {
    const created = await apis.developer.post('/auth/me/tokens', {
      name: 'role-scoped', scopes: ['task:read', 'project:read', 'spider:read', 'code:read']
    })
    try {
      await loginAs(page, created.token, '/dashboard')
      for (const title of ['服务器', '调度', '告警']) {
        const card = page.locator('.side-card').filter({ has: page.locator('h3', { hasText: title }) })
        await expect(card.locator('.el-empty__description'), `仪表盘「${title}」卡片`).toHaveText('无权查看')
      }
      await page.goto(`/projects/${ctx.project.id}?tab=settings`)
      await expect(page.locator('.el-alert', { hasText: '没有查看密钥的权限（需要 credential:read）' })).toBeVisible()
      await expect(page.getByRole('button', { name: '新建密钥' })).toBeHidden()
      // 对照：developer 本人（不受 token 限制）没有这些提示
      await loginAs(page, apis.developer.token, '/dashboard')
      await expect(page.locator('.side-card .el-empty__description', { hasText: '无权查看' })).toHaveCount(0)
    } finally {
      await apis.developer.del(`/auth/me/tokens/${created.id}`).catch(() => {})
    }
  })

  test('developer：后端允许发布 / 回滚（code:write），界面应显示"发布 / 回滚"按钮', async ({ page }) => {
    test.fail(true, '已知缺陷：ProjectRevisionsTab 按 project:write 显示发布 / 回滚，后端发布接口只要求 code:write，developer 看不到按钮但可调接口发布')
    // 接口：developer 可以发布 #3（随后回滚回 #2，恢复共享数据）
    const dev = apis.developer
    const res = await dev.raw('POST', `/projects/${ctx.project.id}/revisions/${ctx.rev3.id}/publish`, {})
    expect(res.status).toBe(200)
    const revs = dev.items(await dev.get(`/projects/${ctx.project.id}/revisions?limit=10`))
    const rev2 = revs.find((r) => r.seq === 2)
    await dev.post(`/projects/${ctx.project.id}/revisions/${rev2.id}/publish`, {})
    await poll(async () => (await dev.get(`/projects/${ctx.project.id}`)).current_revision_id === rev2.id, { what: '回到 #2' })
    await loginAs(page, dev.token, `/projects/${ctx.project.id}?tab=revisions`)
    await expect(revRow(page, 1)).toBeVisible()
    await expect(revRow(page, 3).getByRole('button', { name: '发布' })).toBeVisible({ timeout: 5000 })
  })
})

