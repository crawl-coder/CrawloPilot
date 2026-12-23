# CrawloPilot 前端 E2E 覆盖矩阵

> 本文件基于逐行阅读 `e2e/specs/*.spec.js` 与 `e2e/flows/*.spec.js` 的用例代码整理（判断"是否真正操作并断言"），不是覆盖率工具的输出；新增 / 修改用例后请同步更新对应行。

## 说明

- **范围**：`src/views/*.vue` 及其引用的 `src/components/**`，按"栏目"（侧边栏页面 / 详情页 / 页签 / 共用对话框）分组；一个独立的用户操作 = 一个功能点（同一表单的字段可合并，筛选项逐项列出）。
- **状态定义**：
  - **已覆盖**：用例在浏览器里真实操作了该功能，并断言了界面或接口结果（只"打开过页面"不算）。
  - **部分**：只覆盖了部分分支 / 只断言了渲染或跳转 / 经由其他入口间接覆盖；备注写明缺口。
  - **未覆盖**：没有用例操作它；备注用统一措辞写原因（见下文"未覆盖原因分类"），"——"后为具体说明。
- **引用写法**：`xxx.spec`「用例标题」指 `e2e/specs/xxx.spec.js` 中 `test('用例标题')`；`flows/NN-名称` 指 `e2e/flows/NN-名称.spec.js`。标题较长时用"…"省略中段。
- **功能点数量**：补测前后保持同一份清单（446 项），补测只改变状态，不增删行，便于对比。
- **如何运行**（详见 `e2e/README.md`）：

```bash
cd frontend
npm ci && npx playwright install chromium
export CRAWLOPILOT_PYTHON=/path/to/venv/bin/python        # 装好 backend/requirements.txt
export CRAWLO_TEST_PYTHON=/path/to/crawlo/.venv/bin/python # 必填：装有 crawlo 的解释器
export CRAWLO_DEMO_SERVER=/path/to/Crawlo/examples/simple_quickstart/demo_server.py  # 必填
npm run e2e                          # 全部用例
npm run e2e -- specs/tasks-more.spec.js   # 单个文件
npm run e2e -- --grep 分布式          # 按名称
```

  可选依赖：PATH 中有 `redis-server`（分布式 / 死信 / 集群连接用例）、`openssl`（本地 HTTPS Git 服务器，Git 同步用例）；缺失时相应用例自动跳过（见"本机无法运行时自动跳过的用例"）。mock webhook、mock SMTP、开放注册用的第二后端由测试栈自动启动。

## 总览

| 指标 | 补测前 | 第一轮补测后 | 第二轮补测后 | 第三轮补测后（当前） |
| --- | --- | --- | --- | --- |
| 栏目数 | 33 | 33 | 33 | 33 |
| 功能点数 | 446 | 446 | 446 | 446 |
| 已覆盖 | 223（50%） | 282（63%） | 309（69%） | 375（84%） |
| 部分 | 44（10%） | 48（11%） | 46（10%） | 45（10%） |
| 未覆盖 | 179（40%） | 116（26%） | 91（20%） | 26（6%） |
| 用例文件 | specs 16 + flows 8 | specs 27 + flows 15 | specs 33 + flows 15 | specs 39 + flows 15 |
| 用例数（test） | 82 | — | 129（含 flows/13 的 1 个 test.fail） | 250（含 role-visibility 的 1 个 test.fail） |

### 未覆盖原因分类（第二轮 → 第三轮补测后）

| 原因 | 第二轮后 | 第三轮后（当前） |
| --- | --- | --- |
| 仅 UI 可测，暂未补 | 52 | 0 |
| 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 | 14 | 14 |
| 需要低权限账号验证按权限显隐，暂未补 | 11 | 0 |
| 需要 LEGACY_EXECUTORS / 旧执行器 | 8 | 8 |
| 纯展示/低价值，暂未补 | 2 | 2 |
| 需要剪贴板权限 | 2 | 0 |
| 需要 Docker 能力的 Agent | 1 | 1 |
| 共享测试栈中不可行 | 1 | 1 |
| **合计** | **91** | **26** |

第三轮补齐了"需要低权限账号"（`role-visibility.spec`，页面 × 角色矩阵，见下文"按角色的按钮显隐矩阵"）、"仅 UI 可测"（`projects-ui` / `spiders-ui` / `tasks-ui` / `servers-ui` / `admin-ui`）与"需要剪贴板权限"（Playwright `context.grantPermissions`）三类；剩余项保持原因说明。

另有若干"部分"项的剩余缺口受外部条件限制：真实安装 / 升级 Agent 需要 SSH 目标机（本机不可行：不修改 macOS 远程登录设置、不添加 authorized_keys）；Docker 运行时的实际运行需要 Docker 能力的 Agent；邮件渠道的 SMTP 认证 / STARTTLS / SSL 受 mock SMTP 能力限制。

### 按栏目

| 栏目 | 功能点 | 已覆盖（最初 → 上轮 → 本轮） | 部分（最初 → 上轮 → 本轮） | 未覆盖（最初 → 上轮 → 本轮） |
| --- | --- | --- | --- | --- |
| 1. 登录页（/login，Login.vue） | 9 | 5 → 9 → 9 | 1 → 0 → 0 | 3 → 0 → 0 |
| 2. 首次改密页（/change-password，ChangePassword.vue） | 6 | 3 → 5 → 5 | 1 → 1 → 1 | 2 → 0 → 0 |
| 3. 全局布局（Layout.vue：侧边栏 + 顶栏） | 13 | 8 → 13 → 13 | 2 → 0 → 0 | 3 → 0 → 0 |
| 4. 仪表盘（/dashboard，Dashboard.vue + RunsTrendChart） | 15 | 6 → 12 → 13 | 3 → 2 → 2 | 6 → 1 → 0 |
| 5. 项目管理 · 列表（/projects，Projects.vue） | 12 | 8 → 9 → 10 | 2 → 1 → 1 | 2 → 2 → 1 |
| 6. 项目工作台 · 页头与公共（/projects/:id，ProjectDetail.vue） | 11 | 5 → 7 → 11 | 0 → 0 → 0 | 6 → 4 → 0 |
| 7. 项目工作台 · 代码页签（ProjectCodeTab + RevisionFileBrowser） | 11 | 6 → 7 → 9 | 0 → 1 → 1 | 5 → 3 → 1 |
| 8. 项目工作台 · 版本页签（ProjectRevisionsTab） | 12 | 6 → 7 → 8 | 1 → 2 → 2 | 5 → 3 → 2 |
| 9. 项目工作台 · 爬虫页签（ProjectSpidersTab） | 7 | 4 → 4 → 6 | 1 → 1 → 1 | 2 → 2 → 0 |
| 10. 项目工作台 · 设置页签（ProjectSettingsTab + KeyValueTable + RuntimeConfigForm + SecretManager） | 19 | 10 → 12 → 17 | 1 → 2 → 2 | 8 → 5 → 0 |
| 11. 爬虫管理 · 列表（/spiders，Spiders.vue） | 16 | 8 → 10 → 11 | 4 → 5 → 4 | 4 → 1 → 1 |
| 12. 登记 / 编辑爬虫对话框（SpiderFormDialog，含调度子表单） | 10 | 5 → 5 → 10 | 0 → 0 → 0 | 5 → 5 → 0 |
| 13. 爬虫详情（/spiders/:id，SpiderDetail.vue：页头 + 概览 + 运行记录 + 代码） | 16 | 8 → 11 → 14 | 1 → 1 → 1 | 7 → 4 → 1 |
| 14. 爬虫详情 · 设置页签（SpiderSettingsTab） | 10 | 6 → 7 → 10 | 0 → 0 → 0 | 4 → 3 → 0 |
| 15. 运行对话框（RunDialog，项目爬虫页签 / 爬虫列表 / 爬虫详情共用） | 15 | 7 → 8 → 10 | 3 → 3 → 3 | 5 → 4 → 2 |
| 16. 任务管理 · 列表（/tasks，Tasks.vue） | 19 | 6 → 14 → 15 | 4 → 4 → 4 | 9 → 1 → 0 |
| 17. 任务详情 · 页头与概览（/tasks/:id，TaskDetail.vue） | 15 | 7 → 12 → 13 | 1 → 1 → 1 | 7 → 2 → 1 |
| 18. 任务详情 · 指标 / 日志页签（RunMetrics + RunLogViewer） | 14 | 4 → 9 → 11 | 2 → 2 → 2 | 8 → 3 → 1 |
| 19. 定时任务 · 列表与抽屉（/schedules，Schedules.vue + ScheduleFiresDrawer） | 16 | 11 → 11 → 13 | 1 → 1 → 1 | 4 → 4 → 2 |
| 20. 新建 / 编辑定时任务对话框（ScheduleFormDialog + ScheduleTargetFields + ScheduleParamsFields） | 18 | 10 → 12 → 13 | 3 → 5 → 5 | 5 → 1 → 0 |
| 21. 死信管理（/dead-letters，DeadLetters.vue） | 20 | 10 → 17 → 18 | 0 → 0 → 0 | 10 → 3 → 2 |
| 22. 服务器 · 列表（/servers，Nodes.vue + ServerTable + ServerFormDialog + BatchInstallDialog） | 13 | 5 → 5 → 9 | 1 → 2 → 2 | 7 → 6 → 2 |
| 23. 服务器 · 旧通道页签（LegacyChannels.vue） | 8 | 0 → 0 → 3 | 0 → 0 → 0 | 8 → 8 → 5 |
| 24. 服务器详情（/servers/:id，ServerDetail + AgentPanel + ServerAccessCard + ServerJobsCard + ServerAdminDialog） | 18 | 8 → 8 → 13 | 0 → 4 → 4 | 10 → 6 → 1 |
| 25. 告警记录（/alerts/records，AlertRecords.vue） | 13 | 6 → 11 → 12 | 0 → 0 → 0 | 7 → 2 → 1 |
| 26. 告警规则（/alerts/rules，AlertRules.vue + AlertRuleFormDialog + 静默对话框） | 24 | 12 → 18 → 21 | 1 → 2 → 2 | 11 → 4 → 1 |
| 27. 通知渠道（/alerts/channels，AlertChannels.vue） | 13 | 5 → 11 → 12 | 2 → 1 → 1 | 6 → 1 → 0 |
| 28. 团队（/teams，Teams.vue + SecretManager + SharedGitCredentialCard） | 20 | 15 → 16 → 19 | 1 → 1 → 1 | 4 → 3 → 0 |
| 29. 用户管理（/users，Users.vue + AllTokensDialog） | 17 | 9 → 14 → 15 | 3 → 1 → 1 | 5 → 2 → 1 |
| 30. 安全审计 · 操作审计页签（/audit，SecurityAudit + AuditLogs） | 12 | 8 → 11 → 12 | 2 → 0 → 0 | 2 → 1 → 0 |
| 31. 安全审计 · 登录日志页签（LoginLogs.vue） | 5 | 3 → 3 → 5 | 0 → 0 → 0 | 2 → 2 → 0 |
| 32. 升级待办（/governance/todos，GovernanceTodos.vue） | 8 | 4 → 4 → 5 | 2 → 2 → 2 | 2 → 2 → 1 |
| 33. 个人中心（/profile，Profile.vue + ProfileHero / AccountCard / ApiTokenCard / MyGitCredentialCard / SharedGitCredentialCard） | 11 | 5 → 7 → 10 | 1 → 1 → 1 | 5 → 3 → 0 |

---

## 功能点明细

### 1. 登录页（/login，Login.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 用户名 + 密码登录成功，跳转仪表盘并显示用户名 | `auth.spec`「正常登录跳转仪表盘并显示用户名」 | 已覆盖 |  |
| 登录表单必填校验（用户名 / 密码） | `auth.spec`「表单校验：用户名与密码必填」 | 已覆盖 |  |
| 错误密码登录失败提示 | `auth.spec`「登录失败提示且停留在登录页」 | 已覆盖 |  |
| 停用账号登录被拒 | `auth.spec`「停用账号登录被拒绝」 | 已覆盖 |  |
| 未登录访问受保护页 → 跳登录页（路由守卫） | `auth.spec`「未登录访问受保护页面跳转到登录页」 | 已覆盖 |  |
| 已登录访问 /login 自动跳回首页（路由守卫） | `layout.spec`「已登录访问 /login 回到首页；无权限访问平台页面跳回仪表盘」 | 已覆盖 |  |
| 密码框显示/隐藏切换（show-password） | `auth-more.spec`「登录页：密码框显示 / 隐藏切换」 | 已覆盖 |  |
| "注册新账号"入口显示 | `auth.spec`「开放注册关闭时登录页不显示注册入口」；`register.spec`「注册 → 待审批不能登录 → 管理员审批并加入团队 → 登录成功」「共享栈的后端仍关闭开放注册（第二个实例不影响其他用例）」 | 已覆盖 | 开启：第二后端 ALLOW_OPEN_REGISTER=true（startExtraBackend）；关闭：共享栈 |
| 注册对话框：表单（用户名/邮箱/密码/确认密码）+ 校验 + 提交 | `register.spec`「注册 → 待审批不能登录 → 管理员审批并加入团队 → 登录成功」 | 已覆盖 | 校验用户名格式 / 邮箱格式 / 两次密码不一致；注册后待审批登录被拒，审批后登录成功 |

### 2. 首次改密页（/change-password，ChangePassword.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| must_change_password 时任意页面被拦到改密页 | `auth.spec`「首次登录强制改密 → 改密后进入系统 → 登出」 | 已覆盖 |  |
| 表单字段 当前密码/新密码/确认新密码 + 保存成功跳转 | `auth.spec`「首次登录强制改密…」；`flows/04-team-permissions`「团队与权限：viewer 只读 → developer 可运行」 | 已覆盖 |  |
| 校验：两次密码不一致 | `auth.spec`「首次登录强制改密…」 | 已覆盖 |  |
| 校验：新密码至少 8 位 / 当前密码必填 | `auth-more.spec`「首次改密页：必填 / 至少 8 位校验；"退出登录"回到登录页且 token 失效」 | 已覆盖 |  |
| 改密页"退出登录"按钮 | `auth-more.spec`「首次改密页：必填 / 至少 8 位校验；"退出登录"回到登录页且 token 失效」 | 已覆盖 | 断言退出后旧 token 调 /auth/me 为 401（已修缺陷的回归，见"发现的缺陷"） |
| 带 redirect 参数改密后回到原页面 | `auth.spec`「首次登录强制改密…」 | 部分 | 断言 URL 为 /projects 或 /dashboard，未严格断言 redirect |

### 3. 全局布局（Layout.vue：侧边栏 + 顶栏）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 侧边栏一级菜单结构与分组（任务 / 告警 / 系统管理） | `navigation.spec`「管理员：一级菜单分组与子菜单内容」 | 已覆盖 |  |
| 子菜单展开（任务 / 告警 / 系统管理） | `navigation.spec`「管理员：一级菜单分组与子菜单内容」 | 已覆盖 |  |
| 点击菜单项跳转对应页面 | `layout.spec`「用户菜单"个人信息"进入个人中心；菜单点击跳转并更新面包屑」 | 已覆盖 |  |
| 当前页面所在分组自动展开 + 高亮 | `navigation.spec`「当前页面所在分组自动展开并高亮」 | 已覆盖 |  |
| 旧路径重定向 /nodes→/servers、/login-logs→/audit?tab=login | `navigation.spec`「旧路径跳转…」；`flows/08-server-maintenance` | 已覆盖 |  |
| 菜单按权限显隐（系统管理 / 服务器 / 死信 / 告警 / 升级待办） | `auth.spec`「正常登录…」；`governance.spec`「团队 maintainer 只看本团队的待办」「普通 developer 无权访问升级待办」；`flows/04-team-permissions` | 已覆盖 | `role-visibility.spec`「菜单与平台页 · …」按五种角色逐项断言服务器 / 用户管理 / 安全审计 / 升级待办菜单与直接访问跳转 |
| 路由权限守卫：无权限访问 meta.perm 页跳回仪表盘 | `governance.spec`「普通 developer 无权访问升级待办（跳回仪表盘）」；`layout.spec`「已登录访问 /login 回到首页；无权限访问平台页面跳回仪表盘」 | 已覆盖 | /governance/todos（developer）与 /users、/servers、/audit（viewer）均跳回仪表盘 |
| 面包屑显示当前页标题 | `layout.spec`「用户菜单"个人信息"进入个人中心；菜单点击跳转并更新面包屑」 | 已覆盖 |  |
| 顶栏团队切换器：选择团队后页面数据按团队过滤 | `projects.spec`「团队切换器：按当前团队过滤项目列表」；`flows/12-team-isolation`「团队 A / B 隔离：列表不可见、跨团队链接 404」 | 已覆盖 | 只在项目列表验证过滤；flows/12 断言切换器里没有非成员团队 |
| 团队切换器：清空 → 全部团队 | `projects.spec`「团队切换器：按当前团队过滤项目列表」 | 已覆盖 |  |
| 主题切换（亮 / 暗） | `layout.spec`「主题切换：暗色 ↔ 浅色，刷新后保持」 | 已覆盖 | 断言 html.dark 与 localStorage cp-theme |
| 用户菜单 → 个人信息 跳转 /profile | `layout.spec`「用户菜单"个人信息"进入个人中心；菜单点击跳转并更新面包屑」 | 已覆盖 |  |
| 用户菜单 → 退出登录（清 token、服务端吊销） | `auth.spec`「首次登录强制改密 → 改密后进入系统 → 登出」 | 已覆盖 |  |

### 4. 仪表盘（/dashboard，Dashboard.vue + RunsTrendChart）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 筛选：按团队（团队下拉 + 清空） | `dashboard.spec`「团队切换：选新团队后数据按团队过滤」 | 已覆盖 |  |
| 筛选：按时间范围 24 小时 / 7 天 / 30 天 | `dashboard.spec`「时间范围切换与汇总卡片跳转」 | 已覆盖 |  |
| 刷新按钮 | `dashboard-more.spec`「卡片跳转：运行中/排队、失败 → 任务页预填状态；服务器"管理"；"查看全部"；刷新」 | 已覆盖 |  |
| 六张汇总卡片渲染 | `dashboard.spec`「卡片与最近运行表格渲染，点击行跳转任务详情」 | 已覆盖 |  |
| 汇总卡片点击跳转（失败 → /tasks?status=…、运行总数 → /tasks） | `dashboard.spec`「时间范围切换与汇总卡片跳转」；`dashboard-more.spec`「卡片跳转：运行中/排队、失败 → 任务页预填状态；…」 | 已覆盖 | 运行总数 / 失败 / 运行中·排队三张可点击卡片均测，且断言任务页状态筛选已预填 |
| 运行趋势图渲染 / 悬停提示 | `dashboard.spec`「时间范围切换…」 | 部分 | 只断言标题（按天/按小时），未断言柱图和 hover tip |
| 服务器卡（在线/离线/维护/槽位）+"管理"链接 | `dashboard.spec`「卡片与最近运行表格渲染…」；`dashboard-more.spec`「卡片跳转：…服务器"管理"…」 | 已覆盖 |  |
| 调度卡 +"查看"链接 | `dashboard.spec`「时间范围切换与汇总卡片跳转」 | 已覆盖 |  |
| 告警卡：严重级别计数、最近告警条目点击、"全部"链接 | `dashboard-more.spec`「失败最多的爬虫：项目链接与最近失败链接；告警卡：触发中计数、条目点击、"全部"」 | 已覆盖 | 按严重级别的分项计数未逐项断言 |
| 失败最多的爬虫表：行点击 → 爬虫详情 | `dashboard.spec`「卡片与最近运行表格渲染…」 | 已覆盖 |  |
| 失败最多的爬虫表：项目链接 / 最近失败链接 | `dashboard-more.spec`「失败最多的爬虫：项目链接与最近失败链接；…」 | 已覆盖 |  |
| 长时间未成功表：渲染 + 行点击 | `dashboard-more.spec`「长时间未成功：窗口前就有的启用调度、范围内没有成功运行的爬虫出现在列表中」 | 部分 | 渲染已测（调度创建时间用 sqlite 回拨 2 天）；行点击跳转未测 |
| 最近运行表：行点击 → 任务详情 | `dashboard.spec`「卡片与最近运行表格渲染…」 | 已覆盖 |  |
| 最近运行"查看全部"链接 | `dashboard-more.spec`「卡片跳转：…"查看全部"…」 | 已覆盖 |  |
| 无权限卡片显示"无权查看"（viewer） | `role-visibility.spec`「受限 API Token（缺少 node / schedule / alert / credential 读权限）：仪表盘卡片"无权查看"、项目密钥提示无权限」 | 已覆盖 | 团队四档角色都有 node / schedule / alert:read，成员账号永远看不到"无权查看"；用只含 task/project/spider/code:read 的 API Token 登录触发（服务器 / 调度 / 告警三张卡），developer 本人对照无该提示 |

### 5. 项目管理 · 列表（/projects，Projects.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 列表渲染（代码源 / 当前版本摘要 / 状态 / 描述） | `projects.spec`「列表与新建：先建空项目 → 编辑 → 删除」「上传型：上传 → 发布 → 爬虫出现 → 代码只读浏览」；`flows/12-team-isolation`「团队 A / B 隔离：…」 | 已覆盖 | flows/12：其他团队成员列表不可见 |
| 创建项目：先建空项目 | `projects.spec`「列表与新建：先建空项目 → 编辑 → 删除」 | 已覆盖 |  |
| 创建项目：上传代码包型 | `projects.spec`「上传型：…」；`flows/01-main-flow`；`flows/05-version-rollback` | 已覆盖 |  |
| 创建项目：Git 型（表单校验：必填、URL 格式、默认 ref=main、切换代码源字段隐藏） | `projects.spec`「新建 Git 型：只验证表单校验（不连外网）」；`flows/09-git-sync`「Git 项目：创建 → 同步 → 版本 → 发布 → 运行 → 自动同步检测新提交」 | 已覆盖 | 校验见 projects.spec；真实创建与同步用本地 HTTPS Git 服务器 + 自签证书（GIT_SSL_CAINFO） |
| 创建表单校验：项目名称必填 | `projects.spec`「列表与新建…」 | 已覆盖 |  |
| 创建表单：所属团队选择 | — | 部分 | 一直用默认团队，未显式切换团队创建 |
| 编辑项目（团队、代码源不可改；改描述） | `projects.spec`「列表与新建…」 | 已覆盖 |  |
| 删除项目（确认 / 取消） | `projects.spec`「删除项目：确认后从列表消失，详情不可访问」「列表与新建…」 | 已覆盖 |  |
| 删除项目级联（调度停用、详情空状态、运行保留） | `flows/06-delete-project-cascade` | 已覆盖 |  |
| 详情按钮 → 项目工作台 | `projects.spec`「列表与新建…」「上传型…」 | 已覆盖 |  |
| 分页（Pagination：翻页 / 每页条数） | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需造 >1 页项目（默认每页条数待确认），仅 UI 可测 |
| 按权限显隐 创建/编辑/删除 按钮 | `role-visibility.spec`「项目列表 · admin / owner / maintainer / developer / viewer」 | 已覆盖 | 创建 / 编辑按 project:write、删除按 project:delete（maintainer 及以上）；developer / viewer 隐藏且接口 403 |

### 6. 项目工作台 · 页头与公共（/projects/:id，ProjectDetail.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 页头：项目名、代码源标签、当前版本标签 | `projects.spec`「上传型…」「设置页签…」 | 已覆盖 |  |
| 返回按钮 | `projects-ui.spec`「页头：返回按钮回到列表；刷新按钮重新加载（接口发布新版本后页头版本号更新）」 | 已覆盖 |  |
| 刷新按钮（reloadAll） | `projects-ui.spec`「页头：返回按钮回到列表；刷新按钮重新加载（…）」 | 已覆盖 | 接口发布 #2 后点"刷新"，页头与版本页签更新 |
| 项目不存在 → 空状态 +"返回项目列表" | `flows/06-delete-project-cascade`；`flows/12-team-isolation`「团队 A / B 隔离：…」 | 已覆盖 | flows/12：跨团队访问也显示"不存在"（接口 404） |
| 页签切换（代码 / 版本 / 爬虫 / 设置，?tab= 参数） | `projects.spec` 多个用例 | 已覆盖 |  |
| 上传新版本对话框：选择文件 + 版本说明 + 上传 | `projects.spec`「上传型…」「版本页签…」；`flows/01`、`flows/05` | 已覆盖 |  |
| 上传对话框：未选文件时"上传"禁用 | `projects.spec`「上传型…」 | 已覆盖 |  |
| 上传对话框：非法扩展名 / 超 100MB / 缺 crawlo.cfg 被拒 | `projects-ui.spec`「上传对话框：非法扩展名 / 超过 100MB 被拒、移除已选文件、取消；缺 crawlo.cfg 的包上传失败」 | 已覆盖 | 非法扩展名、超 100MB（稀疏文件）前端拦截；缺 crawlo.cfg 由后端拒绝并提示，不生成版本 |
| 上传对话框：移除已选文件、取消 | `projects-ui.spec`「上传对话框：…移除已选文件、取消…」 | 已覆盖 | 取消后不生成版本，重新打开已清空 |
| Git 同步作业对话框（轮询日志、后台继续/关闭） | `flows/09-git-sync`「Git 项目：…」 | 已覆盖 | 作业状态成功、日志非空、关闭 |
| 同步作业记录对话框 + 查看日志 | `flows/09-git-sync`「Git 项目：…」 | 已覆盖 | 手动 + 自动同步作业，查看日志打开作业对话框 |

### 7. 项目工作台 · 代码页签（ProjectCodeTab + RevisionFileBrowser）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 无当前版本引导：上传新版本按钮 | `projects.spec`「上传型…」 | 已覆盖 |  |
| 无当前版本引导：前往设置 | `projects.spec`「列表与新建…」 | 已覆盖 |  |
| 无当前版本引导：从 Git 同步 | `flows/09-git-sync`「Git 项目：…」 | 已覆盖 |  |
| 当前版本摘要卡（版本/摘要/来源/消息/爬虫数） | `projects.spec`「上传型…」 | 已覆盖 |  |
| 摘要卡：上传新版本按钮（有当前版本时） | `projects-ui.spec`「代码页签：有当前版本时摘要卡"上传新版本"可用；文件树"刷新"重新加载」 | 已覆盖 |  |
| 摘要卡：从 Git 同步 / 查看同步作业记录 | `flows/09-git-sync`「Git 项目：…」 | 部分 | "查看同步作业记录"已测；摘要卡上的"从 Git 同步"未点（同一功能在引导区已测） |
| 文件树：点击文件查看内容（语法高亮） | `projects.spec`「上传型…」 | 已覆盖 |  |
| 文件树：目录展开 | `projects.spec`「上传型…」 | 已覆盖 |  |
| 文件树：刷新按钮 | `projects-ui.spec`「代码页签：…文件树"刷新"重新加载」 | 已覆盖 | 断言重新请求文件树且树仍显示（版本不可变，内容不变） |
| 二进制文件不可预览提示 / 非 utf-8 编码标签 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需在测试包里放二进制 / GBK 文件 |
| 只读（无可编辑区域） | `projects.spec`「上传型…」 | 已覆盖 |  |

### 8. 项目工作台 · 版本页签（ProjectRevisionsTab）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 版本列表渲染（序号、当前标签、来源、消息、爬虫数） | `projects.spec`「上传型…」「版本页签…」；`flows/09-git-sync`「Git 项目：…」 | 已覆盖 | Git 版本显示提交号 |
| 刷新按钮 | `flows/09-git-sync`「Git 项目：…」 | 已覆盖 |  |
| 上传新版本按钮 | `projects.spec`「版本页签…」；`flows/01`、`flows/05` | 已覆盖 |  |
| 从 Git 同步按钮 | `flows/09-git-sync`「Git 项目：…」 | 部分 | 版本页签上的按钮未点；同一同步功能在代码页签已测 |
| 发布（确认框） | `projects.spec`「上传型…」「版本页签…」；`flows/01`、`flows/05`；`flows/09-git-sync`；`flows/11-rollback-schedule` | 已覆盖 |  |
| 回滚到此版本 | `projects.spec`「版本页签…」；`flows/05-version-rollback`；`flows/11-rollback-schedule`「版本回滚后，调度触发的运行使用回滚后的版本」 | 已覆盖 |  |
| 非 ready 状态版本"发布"禁用 + 提示 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需造非 ready 版本（例如发现失败的包） |
| 查看文件（只读对话框） | `projects.spec`「版本页签…」 | 已覆盖 |  |
| 发现结果对话框（警告 / 错误 / 爬虫表） | `projects.spec`「版本页签…」 | 部分 | 只测了正常结果；警告/错误分支未测（需造有问题的包） |
| 事件记录对话框（动作 / 操作人 / 从→到版本） | `projects.spec`「版本页签…」 | 已覆盖 |  |
| 版本分页 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需造超过一页的版本 |
| 无 project:write 时隐藏发布 | `role-visibility.spec`「项目工作台 · 版本 · admin / owner / maintainer / developer / viewer」；`role-visibility.spec`「developer：后端允许发布 / 回滚（code:write），界面应显示"发布 / 回滚"按钮」 | 已覆盖 | 界面按 project:write 显示发布 / 回滚，后端发布接口只要求 code:write：developer 看不到按钮但接口可发布（见"发现的缺陷"4，test.fail 锁定）；viewer 接口 403 |

### 9. 项目工作台 · 爬虫页签（ProjectSpidersTab）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 爬虫列表（状态 / 最近运行 / missing 标签） | `projects.spec`「上传型…」「版本页签…」；`flows/05` | 已覆盖 |  |
| 刷新按钮 | `projects.spec`「爬虫页签：立即发现、启用开关、运行」 | 已覆盖 |  |
| 立即发现 + 发现结果对话框（新增/更新/缺失） | `projects.spec`「爬虫页签：立即发现、启用开关、运行」 | 部分 | 警告 / 错误 / 同名冲突分支未测 |
| 启用开关（禁用后运行按钮不可用） | `projects.spec`「爬虫页签…」 | 已覆盖 |  |
| 运行按钮 → 运行对话框 | `projects.spec`「爬虫页签…」；`flows/01-main-flow` | 已覆盖 |  |
| 名称链接 / 详情按钮 → 爬虫详情 | `projects-ui.spec`「爬虫页签：名称链接与"详情"跳转爬虫详情；"登记爬虫"预填当前项目」 | 已覆盖 |  |
| 登记爬虫按钮（预填当前项目） | `projects-ui.spec`「爬虫页签：…"登记爬虫"预填当前项目」 | 已覆盖 |  |

### 10. 项目工作台 · 设置页签（ProjectSettingsTab + KeyValueTable + RuntimeConfigForm + SecretManager）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 基本信息：项目名称 / 描述 编辑保存 | `projects.spec`「设置页签：默认参数键值表格、代码源设置保存、密钥管理」 | 部分 | 只改了描述，未改名称；名称必填未测 |
| 代码源切换 上传 ↔ Git + Git 地址必填提示 | `projects.spec`「设置页签…」 | 已覆盖 |  |
| Git 字段：仓库地址 / 分支 / 子目录 保存 | `projects.spec`「设置页签…」 | 已覆盖 |  |
| Git 凭据下拉选择 | `projects-ui.spec`「设置页签：Git 凭据下拉只列出同团队且 host 匹配的凭据，选择后保存并回显」 | 已覆盖 | host 不匹配的团队凭据不出现在下拉中 |
| 自动同步开关 | `flows/09-git-sync`「Git 项目：…」 | 已覆盖 | 开启后推送新提交 → 后台自动生成版本（不自动发布、无新提交不重复生成） |
| 默认设置（-s）键值表：添加 / 删除行 | `projects.spec`「设置页签…」 | 已覆盖 |  |
| 默认环境变量键值表 | `projects.spec`「设置页签…」 | 已覆盖 |  |
| 刷新后表单回填 | `projects.spec`「设置页签…」 | 已覆盖 |  |
| 默认运行环境 runtime：运行时 venv/docker | `runtime-config.spec`「项目默认 runtime：venv + Python 3.12 保存回显 → 运行详情显示运行时」 | 已覆盖 | venv 保存并实际运行；切 Docker 显示镜像项与能力提示（Docker 实际运行需要 Docker 能力的 Agent） |
| runtime：Python 版本 / Extras / Crawlo 版本 / 镜像 | `runtime-config.spec`「项目默认 runtime：…」「爬虫级 runtime：…」 | 部分 | Python 版本、镜像、Crawlo 版本（不在允许列表被拒）已测；Extras 未测 |
| 无 project:write 时表单禁用、保存按钮隐藏 | `role-visibility.spec`「项目工作台 · 设置 · admin / owner / maintainer / developer / viewer」 | 已覆盖 | 项目名称输入框禁用、"保存设置"隐藏（developer / viewer）；PATCH 接口 403 |
| 密钥管理：项目级 / 团队级 视图切换 | `projects.spec`「设置页签…」 | 已覆盖 |  |
| 密钥管理：新建（名称/值校验）+ 值不回显 | `projects.spec`「设置页签…」；`flows/02-params-secrets` | 已覆盖 |  |
| 密钥管理：停用 | `projects.spec`「设置页签…」 | 已覆盖 |  |
| 密钥管理：启用（停用后重新启用） | `projects-ui.spec`「设置页签 · 密钥管理：停用后重新启用；"刷新"显示接口新建的密钥」 | 已覆盖 |  |
| 密钥管理：编辑（值留空保持原值） | `projects.spec`「设置页签…」；`flows/13-secret-rotation`「密钥轮换后，下一次运行使用新值」 | 已覆盖 | flows/13：改值后下一次运行拿到新值 |
| 密钥管理：删除 | `projects.spec`「设置页签…」 | 已覆盖 |  |
| 密钥管理：刷新按钮 | `projects-ui.spec`「设置页签 · 密钥管理：…"刷新"显示接口新建的密钥」 | 已覆盖 |  |
| 密钥管理：无 credential:read 时提示 | `role-visibility.spec`「受限 API Token（缺少 node / schedule / alert / credential 读权限）：…」 | 已覆盖 | 团队四档角色都有 credential:read；用不含 credential:read 的 API Token 触发提示，"新建密钥"隐藏 |

### 11. 爬虫管理 · 列表（/spiders，Spiders.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 视图切换 卡片 / 列表（记住到 localStorage） | `spiders.spec`「列表：卡片 / 列表视图切换、按项目与状态筛选」 | 已覆盖 |  |
| 筛选：按项目（含 ?project_id= 预填） | `spiders.spec`「列表：卡片 / 列表视图切换…」 | 部分 | 通过 URL 参数预填，未在下拉里手动选择项目 |
| 筛选：按状态（启用 / 已禁用 / 错误） | `spiders.spec`「列表：…」；`spiders-more.spec`「卡片视图：状态"启用"筛选；运行（对话框）、代码（详情）、更多 → 编辑 / 删除」 | 部分 | "启用""已禁用"已测；"错误"未测 |
| 搜索按钮 | `spiders.spec`「列表：…」 | 已覆盖 |  |
| 重置按钮 | `spiders.spec`「列表：…」 | 已覆盖 |  |
| 统计"共 N 个爬虫" | `spiders.spec`「列表：…」 | 已覆盖 |  |
| 卡片：状态标签 / 运行统计 / 运行按钮禁用态 | `spiders.spec`「列表：…」 | 已覆盖 |  |
| 卡片：点击卡片 / "代码"按钮 → 详情 | `spiders-more.spec`「卡片视图：状态"启用"筛选；运行（对话框）、代码（详情）、更多 → 编辑 / 删除」 | 部分 | "代码"按钮跳详情已测；点击卡片本身未测 |
| 卡片：运行按钮 → 运行对话框 | `spiders-more.spec`「卡片视图：状态"启用"筛选；运行（对话框）、代码（详情）、更多 → 编辑 / 删除」 | 已覆盖 |  |
| 卡片："更多"下拉 编辑 / 删除 | `spiders-more.spec`「卡片视图：状态"启用"筛选；运行（对话框）、代码（详情）、更多 → 编辑 / 删除」 | 已覆盖 |  |
| 列表：详情按钮 | `spiders.spec`「列表：…」 | 已覆盖 |  |
| 列表：运行按钮（missing 时禁用） | `spiders.spec`「missing 提示…」 | 部分 | 只断言启用/禁用态，未从列表点击运行 |
| 列表：编辑按钮 | `spiders.spec`「登记爬虫（表单校验）→ 编辑重试策略 → 删除」 | 已覆盖 |  |
| 列表：删除（取消 / 确认） | `spiders.spec`「登记爬虫…」 | 已覆盖 |  |
| 分页（每页条数 / 翻页 / 跳页） | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需造超过一页的爬虫 |
| 登记爬虫按钮（按 spider:create 显隐） | `spiders.spec`「登记爬虫…」；`role-visibility.spec`「爬虫列表 · admin / owner / maintainer / developer / viewer」 | 已覆盖 | 登记爬虫按 spider:create 显隐（maintainer 及以上），developer / viewer 隐藏 |

### 12. 登记 / 编辑爬虫对话框（SpiderFormDialog，含调度子表单）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 必填校验：爬虫名称 / 所属项目 | `spiders.spec`「登记爬虫（表单校验）…」 | 已覆盖 |  |
| 基本字段：名称 / 项目（可搜索）/ 描述 | `spiders.spec`「登记爬虫…」 | 已覆盖 |  |
| 启用开关 / 超时 / 并发上限 | `spiders-ui.spec`「登记对话框：启用开关 / 超时 / 并发上限 / 默认设置（-s）与环境变量；取消不创建」 | 已覆盖 | 接口回读 enabled / timeout_seconds / max_concurrent，编辑时回显 |
| 默认参数（-a）键值表 | `spiders.spec`「登记爬虫…」 | 已覆盖 |  |
| 默认设置（-s）/ 默认环境变量 键值表 | `spiders-ui.spec`「登记对话框：启用开关 / 超时 / 并发上限 / 默认设置（-s）与环境变量；…」 | 已覆盖 |  |
| 失败自动重试：最大尝试次数 / 退避 / 重试条件 | `spiders.spec`「登记爬虫…」 | 已覆盖 | 重试行为本身（调度失败后自动重跑）未测 |
| 编辑：项目不可改、名称回显 | `spiders.spec`「登记爬虫…」 | 已覆盖 |  |
| 定时调度开关 + 触发方式 cron / interval / once | `spiders-ui.spec`「登记对话框 · 调度子表单：Cron + 时区 / 重叠 / 错过 / 宽限 / 超时 / 按标签 / 调度参数 → 编辑改为固定间隔 + 分布式 → 一次性」 | 已覆盖 | 登记时建 Cron 调度；编辑改为固定间隔 30 分钟；再改为一次性（日期选择器） |
| 调度：时区 / 重叠 / 错过 / 宽限 / 超时 / 目标 / 运行模式 / Worker 数 / 调度参数 | `spiders-ui.spec`「登记对话框 · 调度子表单：…」 | 已覆盖 | 时区 UTC、排队一个、补跑一次、宽限 120、超时 600、按标签、-s / -a / env / 附加参数均接口回读；编辑改任意服务器 + 分布式 2 worker（只验证保存，分布式实际运行见 distributed.spec） |
| 取消按钮 | `spiders-ui.spec`「登记对话框：…取消不创建」 | 已覆盖 |  |

### 13. 爬虫详情（/spiders/:id，SpiderDetail.vue：页头 + 概览 + 运行记录 + 代码）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 页头：返回按钮 | `spiders-ui.spec`「爬虫详情：返回按钮回到列表；运行记录趋势图（空 → 刷新后出现柱 → 点击柱跳转任务详情）」 | 已覆盖 |  |
| 页头：运行 → 运行对话框 → 跳转任务详情 | `spiders.spec`「详情：概览、运行（跳转任务详情）、运行记录、只读代码」；`tasks.spec`；`flows/02/03/05` | 已覆盖 |  |
| 页头：禁用 / missing 时运行被拦截提示 | `spiders.spec`「详情设置…」「missing 提示…」 | 已覆盖 |  |
| 页头：前往项目 | `flows/04-team-permissions`（仅断言可见） | 部分 | 点击跳转未测（只测了 alert 中的"前往项目工作台"） |
| 页头：删除爬虫 | `spiders-more.spec`「详情：运行记录里失败运行"重试"、所属项目链接、删除爬虫」 | 已覆盖 |  |
| 顶部 missing / 已禁用提示 +"前往项目工作台"链接 | `spiders.spec`「missing 提示…」「详情设置…」 | 已覆盖 |  |
| 概览页签：各字段渲染 | `spiders.spec`「详情：概览…」「详情设置…」 | 已覆盖 |  |
| 概览：所属项目链接 | `spiders-more.spec`「详情：运行记录里失败运行"重试"、所属项目链接、删除爬虫」 | 已覆盖 |  |
| 运行记录页签：表格（ID 链接 / 状态 / 服务器 / 指标） | `spiders.spec`「详情：概览…」 | 已覆盖 |  |
| 运行记录：详情按钮 | `spiders.spec`「详情：概览…」 | 已覆盖 |  |
| 运行记录：失败行"重试" | `spiders-more.spec`「详情：运行记录里失败运行"重试"、所属项目链接、删除爬虫」 | 已覆盖 |  |
| 运行记录：分页 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需 >1 页运行 |
| 运行记录：趋势图（RunTrendChart）渲染 / 刷新 / 柱点击跳任务 | `spiders-ui.spec`「爬虫详情：…运行记录趋势图（空 → 刷新后出现柱 → 点击柱跳转任务详情）」 | 已覆盖 | 空状态 → 运行后"刷新" → 1 根柱、悬停提示含运行 ID → 点击跳转任务详情 |
| 代码页签：只读文件树浏览 | `spiders.spec`「详情：概览…」 | 已覆盖 |  |
| 代码页签：前往项目工作台 | `spiders.spec`「详情：概览…」 | 已覆盖 |  |
| 代码页签：无当前版本空状态 | `spiders-ui.spec`「爬虫详情 · 代码页签：项目没有当前版本时显示空状态」 | 已覆盖 |  |

### 14. 爬虫详情 · 设置页签（SpiderSettingsTab）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 爬虫名称 / 描述 编辑 | `spiders-ui.spec`「爬虫详情 · 设置页签：修改名称 / 描述 / 并发上限并保存；所属项目链接跳转项目工作台」 | 已覆盖 | 保存后页头名称更新 |
| 所属项目链接 | `spiders-ui.spec`「爬虫详情 · 设置页签：…所属项目链接跳转项目工作台」 | 已覆盖 |  |
| 启用开关（禁用后提示 + 运行拦截） | `spiders.spec`「详情设置：默认参数、超时、断点续爬、禁用」 | 已覆盖 |  |
| missing 时启用开关禁用 | `spiders.spec`「missing 提示…」 | 已覆盖 |  |
| 超时（秒） | `spiders.spec`「详情设置…」 | 已覆盖 |  |
| 并发上限 | `spiders-ui.spec`「爬虫详情 · 设置页签：修改名称 / 描述 / 并发上限并保存；…」 | 已覆盖 | 保存回显；并发限制行为本身未测 |
| 默认参数 / 默认设置 / 默认环境变量 键值表 | `spiders.spec`「详情设置…」；`flows/02-params-secrets` | 已覆盖 |  |
| runtime 覆盖（继承项目默认 / venv / docker 等） | `runtime-config.spec`「爬虫级 runtime：默认继承项目 → 覆盖为 Docker + 镜像（Crawlo 版本不在允许列表被拒）→ 保存回显 → 改回继承」 | 已覆盖 | 仅保存回显；Docker 实际运行需要 Docker 能力的 Agent |
| 断点续爬开关 + 保留份数 | `spiders.spec`「详情设置…」 | 已覆盖 |  |
| 保存设置 | `spiders.spec`「详情设置…」；`flows/02` | 已覆盖 |  |

### 15. 运行对话框（RunDialog，项目爬虫页签 / 爬虫列表 / 爬虫详情共用）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 目标：指定服务器（选项显示在线状态，默认选中在线服务器） | `tasks.spec`「运行对话框：指定服务器 + 爬虫参数 + env 引用密钥…」；`projects.spec`「爬虫页签…」 | 已覆盖 |  |
| 目标：维护中服务器选项禁用 / 提交被拒 | `flows/08-server-maintenance` | 已覆盖 |  |
| 目标：按标签（未填标签校验） | `tasks.spec`「运行对话框：选"按标签"未填标签时提示」 | 部分 | 只测了校验；填标签后按标签派发未测 |
| 目标：任意服务器 | `flows/08-server-maintenance` | 已覆盖 |  |
| 目标：旧节点（弃用） | — | 未覆盖 | 需要 LEGACY_EXECUTORS / 旧执行器 —— 需开启 LEGACY_EXECUTORS + 旧节点（SSH/Docker） |
| Agent 不在线时的排队提示 | `spiders-ui.spec`「运行对话框：指定不在线的服务器时提示"会排队"；Crawlo 设置（-s）随运行提交」 | 已覆盖 | 选未注册的服务器出现提示，换回在线服务器提示消失 |
| 运行模式：分布式（集群连接 / Worker 数 / 项目命名空间） | `distributed.spec`「运行对话框选分布式（2 worker）→ 详情 worker 列表与分布式标记 → 成功 → 按 worker 查看日志」；`flows/10-distributed-dead-letter` | 已覆盖 | 需要 redis-server（无则跳过） |
| Crawlo 设置（-s）键值表 | `spiders-ui.spec`「运行对话框：…Crawlo 设置（-s）随运行提交」 | 已覆盖 | 运行的 settings 含填写的键，详情参数卡显示 |
| 爬虫参数（-a）键值表 | `tasks.spec`「运行对话框：指定服务器…」 | 已覆盖 |  |
| 环境变量（含 secret: 引用，详情脱敏） | `tasks.spec`「运行对话框：指定服务器…」 | 已覆盖 |  |
| 超时（秒）及占位显示爬虫默认值 | `spiders.spec`「详情设置…」 | 部分 | 只断言占位提示；未填写超时提交 |
| 断点续爬提示 | `spiders.spec`「详情设置…」 | 已覆盖 |  |
| 高级：资源限制（内存 / CPU）/ 附加参数 | — | 未覆盖 | 需要 Docker 能力的 Agent —— 仅 UI + 接口断言可测；资源限制生效需 docker |
| 取消按钮 | `tasks.spec`「运行对话框：选"按标签"…」；`spiders.spec`「详情设置…」 | 已覆盖 |  |
| missing / 已禁用警告 + 确认运行禁用 | — | 部分 | 页头处被拦截，未进入对话框；对话框内警告分支实际难触发 |

### 16. 任务管理 · 列表（/tasks，Tasks.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 统计条（总任务/运行中/成功/失败/今日/成功率） | `tasks.spec`「列表：按爬虫 / 状态 / 触发筛选、重置、统计条」 | 部分 | 只断言"总任务"文案，未校验数值 |
| 自动刷新开关 | `tasks.spec`「列表：自动刷新与手动刷新显示新运行」 | 已覆盖 |  |
| 刷新按钮 | `tasks.spec`「列表：自动刷新与手动刷新…」；`flows/01`、`flows/07` | 已覆盖 |  |
| 筛选：按爬虫 | `tasks.spec`「列表：按爬虫 / 状态 / 触发筛选…」 | 已覆盖 |  |
| 筛选：按状态（多选） | `tasks.spec`「列表：按爬虫 / 状态…」 | 部分 | 只选了"失败"一项，多选组合未测 |
| 筛选：按触发方式 | `tasks.spec`「列表：按爬虫 / 状态…」 | 部分 | 只测"调度"（断言排除）；未断言调度运行出现 |
| 筛选：按服务器 | `tasks-more.spec`「筛选：按服务器、按创建时间范围；从仪表盘带 ?status= 进入时预填状态」 | 已覆盖 |  |
| 筛选：按创建时间范围 | `tasks-more.spec`「筛选：按服务器、按创建时间范围；…」 | 已覆盖 |  |
| 筛选：URL ?status= 预填（来自仪表盘） | `tasks-more.spec`「筛选：…从仪表盘带 ?status= 进入时预填状态」；`dashboard-more.spec`「卡片跳转：…」 | 已覆盖 |  |
| 重置筛选 | `tasks.spec`「列表：按爬虫 / 状态…」；`tasks-more.spec`「筛选：…」 | 已覆盖 |  |
| ID 点击 → 详情 | `tasks.spec`「列表：按爬虫 / 状态…」；`flows/01`、`flows/07` | 已覆盖 |  |
| 行操作：暂停 / 恢复 | `tasks-more.spec`「单机暂停 / 恢复：列表暂停 → 已暂停且心跳继续 → 详情恢复 → 继续爬完全部页面」 | 已覆盖 | 列表"暂停"点击；列表"恢复"只断言出现，恢复在详情页点击 |
| 行操作：停止 | `tasks-more.spec`「列表行内操作：停止运行中的任务 → 重试生成新运行 → 日志按钮跳到详情日志页签」 | 已覆盖 |  |
| 行操作：保留断点 | `tasks-ui.spec`「运行中：指标来自汇总列、日志"实时跟随"开关（关闭断开推送 / 打开恢复）；列表"保留断点"停止后有断点」 | 已覆盖 | 列表点"保留断点" → 已取消且有断点，详情出现"从断点继续" |
| 行操作：重试 | `tasks-more.spec`「列表行内操作：…」 | 已覆盖 |  |
| 行操作：日志 → 详情日志页签 | `tasks-more.spec`「列表行内操作：…」 | 已覆盖 |  |
| 行操作：删除 | `tasks.spec`「列表删除任务；删除最新一条后新建的运行仍能正常执行…」 | 已覆盖 |  |
| 列：服务器（待领取·标签 / 任意 / 旧通道 / 本机）、尝试次数、结束原因、断点标签 | — | 部分 | 只断言了服务器名与状态；其余分支未断言 |
| 分页（每页条数 / 翻页 / 跳页） | `tasks-more.spec`「分页：每页 20 条翻页、切换每页条数」 | 已覆盖 | 跳页（jumper）未单独测 |

### 17. 任务详情 · 页头与概览（/tasks/:id，TaskDetail.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 状态标签 / 第 N 次尝试标签 | `tasks.spec`「运行详情：失败任务重试生成第 2 次尝试」等 | 已覆盖 |  |
| 返回按钮 | `tasks-ui.spec`「成功运行：指标页签显示结构化指标分组卡；详情"返回"回到任务列表；无 metrics 时显示提示」 | 已覆盖 |  |
| 刷新按钮 | `distributed.spec`；`tasks-more.spec`「单机暂停 / 恢复：…」 | 已覆盖 |  |
| 停止（确认框） | `tasks.spec`「运行详情：实时日志（SSE）、停止与结束后统计」 | 已覆盖 |  |
| 暂停 / 恢复（单机） | `tasks-more.spec`「单机暂停 / 恢复：…」 | 部分 | 详情页"恢复"已测（暂停后心跳继续、日志不增长、恢复后爬完）；详情页"暂停"按钮未点（暂停从列表发起） |
| 集群暂停 / 集群恢复 / 集群停止（分布式） | `distributed.spec`「集群暂停 → 已暂停（心跳继续）→ 集群恢复 → 集群停止」 | 已覆盖 | 需要 redis-server（无则跳过） |
| 停止并保留断点 | `tasks.spec`「断点续爬：停止并保留断点 → 有断点 → 从断点继续」 | 已覆盖 |  |
| 从断点继续 | `tasks.spec`「断点续爬…」 | 已覆盖 |  |
| 重试（失败任务） | `tasks.spec`「运行详情：失败任务重试生成第 2 次尝试」 | 已覆盖 |  |
| 错误信息提示（failed/timeout/lost） | `tasks.spec`「列表：按爬虫 / 状态…」；`flows/03` | 已覆盖 |  |
| 降级（degraded）提示 | `distributed.spec`「一个 worker 失败、另一个成功 → 运行成功并标记降级」 | 已覆盖 | 需要 redis-server（无则跳过） |
| 概览：时间线 | — | 未覆盖 | 纯展示/低价值，暂未补 |
| 概览：来源与目标（爬虫链接 / 重试自链接 / 服务器链接 / 代码版本 / 检查点） | `tasks.spec`「运行对话框：指定服务器…」「运行详情：失败任务重试…」「断点续爬…」；`distributed.spec`（集群命名空间 / 连接）；`flows/11-rollback-schedule`（代码版本 r1、调度）；`runtime-config.spec`（运行时）；`task-detail-more.spec`「日志：关键词搜索、级别筛选、刷新、下载；指标：与上次成功运行对比；爬虫 / 服务器链接」 | 已覆盖 | 各字段均有断言；爬虫链接、服务器链接点击跳转已测 |
| 概览：参数卡（-a / -s / env 脱敏 / 资源） | `tasks.spec`「运行对话框：指定服务器…」；`flows/02` | 已覆盖 |  |
| 概览：执行进程（workers）表 + 查看日志 | `distributed.spec`「运行对话框选分布式（2 worker）→ …按 worker 查看日志」 | 已覆盖 | 需要 redis-server（无则跳过） |

### 18. 任务详情 · 指标 / 日志页签（RunMetrics + RunLogViewer）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 指标：KPI（请求 / 条目） | `tasks.spec`「运行对话框：指定服务器…」「运行详情：实时日志（SSE）…」；`flows/01` | 已覆盖 |  |
| 指标：与上次成功运行对比（含 #id 链接） | `task-detail-more.spec`「日志：关键词搜索、级别筛选、刷新、下载；指标：与上次成功运行对比；爬虫 / 服务器链接」 | 已覆盖 |  |
| 指标：结构化指标分组卡 / 无指标提示 | `tasks-ui.spec`「成功运行：指标页签显示结构化指标分组卡；…无 metrics 时显示提示」；「运行中：指标来自汇总列…」 | 已覆盖 | 分组卡（结果 / 请求…）与数据来源已测；后端运行详情总带 metrics（无统计记录时回退汇总列），"暂无结构化指标"提示用 page.route 去掉 metrics 验证 |
| 日志：内容显示 | `tasks.spec` 多个；`flows/01`、`flows/02` | 已覆盖 |  |
| 日志：SSE 实时推送 + "实时推送中"标签 | `tasks.spec`「运行详情：实时日志（SSE）…」 | 已覆盖 |  |
| 日志：实时跟随开关 | `tasks-ui.spec`「运行中：…日志"实时跟随"开关（关闭断开推送 / 打开恢复）…」 | 已覆盖 | 关闭后"实时推送中"消失，打开后恢复 |
| 日志：按级别筛选（≥ LEVEL） | `task-detail-more.spec`「日志：关键词搜索、级别筛选、刷新、下载；指标：与上次成功运行对比；爬虫 / 服务器链接」 | 已覆盖 |  |
| 日志：关键词搜索（回车 / 清空） | `task-detail-more.spec`「日志：关键词搜索、级别筛选、刷新、下载；指标：与上次成功运行对比；爬虫 / 服务器链接」 | 已覆盖 | 回车搜索、无匹配提示、清空后恢复 |
| 日志：按 worker 切换 | `distributed.spec`「运行对话框选分布式（2 worker）→ …按 worker 查看日志」 | 部分 | 经 workers 表"查看日志"切到 w1 并断言下拉选中；未直接操作下拉 |
| 日志：刷新按钮 | `task-detail-more.spec`「日志：关键词搜索、级别筛选、刷新、下载；指标：与上次成功运行对比；爬虫 / 服务器链接」 | 已覆盖 |  |
| 日志：下载按钮 | `flows/02-params-secrets`；`task-detail-more.spec`「日志：关键词搜索、级别筛选、刷新、下载；指标：与上次成功运行对比；爬虫 / 服务器链接」 | 已覆盖 | 界面点击"下载"并断言浏览器收到文件；flows/02 校验下载内容打码 |
| 日志：加载更早 / 加载更新 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需长日志（slow 爬虫 + 小 LOG_INTERVAL） |
| 日志：密钥值打码 | `flows/02-params-secrets`；`flows/13-secret-rotation`「密钥轮换后，下一次运行使用新值」 | 已覆盖 | 轮换 / 删除后旧运行日志仍打码（方案 A：领取时的密钥值快照） |
| 日志：已截断 / 有断点 标签 | `tasks.spec`「断点续爬…」 | 部分 | "有断点"已断言；"已截断"未测 |

### 19. 定时任务 · 列表与抽屉（/schedules，Schedules.vue + ScheduleFiresDrawer）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 筛选：按启用状态（已启用 / 已停用） | `schedules.spec`「新建 Cron：…」 | 已覆盖 |  |
| 刷新按钮 | `schedules.spec`「间隔调度：立即执行…」；`flows/01` | 已覆盖 |  |
| 新建定时任务按钮 | `schedules.spec` 全部；`flows/01` | 已覆盖 |  |
| 列表列（触发方式 / 目标 / 触发配置 / 下次与上次运行 / 策略） | `schedules.spec`「新建 Cron…」「间隔调度…」「一次性调度…」 | 已覆盖 |  |
| 爬虫名链接 → 爬虫详情 | `tasks-ui.spec`「爬虫名链接跳转爬虫详情；新建时选分布式 + Worker 数 → 保存 → 编辑回显」 | 已覆盖 |  |
| 启用 / 停用开关 | `schedules.spec`「新建 Cron…」；`flows/01`、`flows/06`；`flows/11-rollback-schedule` | 已覆盖 |  |
| 编辑 | `schedules.spec`「新建 Cron…」「一次性调度…」 | 已覆盖 |  |
| 运行（立即执行） | `schedules.spec`「间隔调度…」；`flows/01` | 已覆盖 |  |
| 删除 | `schedules.spec`「新建 Cron…」「间隔调度…」「一次性调度…」 | 已覆盖 |  |
| 触发记录抽屉：列表 | `schedules.spec`「间隔调度…」；`flows/01` | 已覆盖 |  |
| 触发记录抽屉：按结果筛选 | `schedules.spec`「间隔调度…」 | 部分 | 只测"重叠跳过"为空；有数据的结果类别未测 |
| 触发记录抽屉：刷新 / 分页 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 分页需大量触发记录 |
| 运行历史抽屉 | `schedules.spec`「间隔调度…」 | 已覆盖 |  |
| 列表分页（>每页条数时出现） | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需 >10 条调度 |
| 调度器按间隔自动触发 | `flows/01-main-flow`；`flows/11-rollback-schedule`「版本回滚后，调度触发的运行使用回滚后的版本」 | 已覆盖 | 后端行为，经界面验证触发记录；flows/11：一次性调度到点触发，使用回滚后的版本 |
| 无写权限时隐藏编辑/运行/删除、开关禁用 | `role-visibility.spec`「定时任务 · admin / owner / maintainer / developer / viewer」 | 已覆盖 | 新建 / 编辑 / 运行 / 删除按 schedule:write（developer 及以上）；viewer 隐藏、开关禁用，enable / PATCH / run-now / DELETE 接口 403 |

### 20. 新建 / 编辑定时任务对话框（ScheduleFormDialog + ScheduleTargetFields + ScheduleParamsFields）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 项目 / 爬虫 选择（爬虫按项目过滤；编辑时禁用） | `schedules.spec` 各用例 | 部分 | 选择已测；编辑时禁用未断言 |
| 校验：未选爬虫 | `schedules.spec`「新建校验：未选爬虫不能创建」 | 已覆盖 |  |
| 触发方式 Cron（含未填校验） | `schedules.spec`「新建 Cron…」 | 已覆盖 |  |
| 触发方式 间隔（分钟） | `schedules.spec`「间隔调度…」；`flows/01` | 已覆盖 |  |
| 触发方式 一次（运行时间 + 时区换算） | `schedules.spec`「一次性调度：调度时区与浏览器时区不同时…」 | 已覆盖 |  |
| 时区 | `schedules.spec`「新建 Cron…」「一次性调度…」 | 已覆盖 |  |
| 重叠策略 | `schedules.spec`「新建 Cron…」 | 部分 | 只保存/展示；重叠跳过/排队行为未测 |
| 错过策略 / 错过宽限 | `schedules.spec`「新建 Cron…」 | 部分 | 错过策略已保存；宽限秒数未测；补跑行为未测 |
| 超时(秒) | `schedules-more.spec`「固定版本 + 按标签 + 调度参数 + 超时 → 保存回显 → 立即执行的运行带参数、由匹配标签的服务器领取」 | 已覆盖 |  |
| 版本策略：跟随当前 / 固定版本（选版本） | `flows/11-rollback-schedule`「版本回滚后，调度触发的运行使用回滚后的版本」；`schedules-more.spec`「固定版本 + 按标签 + 调度参数 + 超时 → 保存回显 → 立即执行的运行带参数、由匹配标签的服务器领取」 | 已覆盖 | "固定到指定版本"表单选择与回显已测；"跟随当前版本"的运行行为由 flows/11 验证 |
| 运行目标：指定服务器 | `schedules.spec`「新建 Cron…」 | 已覆盖 |  |
| 运行目标：任意服务器（默认） | `schedules.spec`「间隔调度…」 | 已覆盖 |  |
| 运行目标：按标签 / 旧节点 | `schedules-more.spec`「固定版本 + 按标签 + 调度参数 + 超时 → 保存回显 → 立即执行的运行带参数、由匹配标签的服务器领取」 | 部分 | 按标签（保存回显 + 匹配标签的服务器领取）已测；旧节点需要 LEGACY_EXECUTORS / 旧执行器 |
| 运行模式：分布式 + Worker 数 | `tasks-ui.spec`「爬虫名链接跳转爬虫详情；新建时选分布式 + Worker 数 → 保存 → 编辑回显」 | 已覆盖 | 只验证保存与回显；分布式实际运行需 Redis（见 distributed.spec） |
| 调度参数：设置 / 爬虫参数 / 环境变量 / 附加参数 | `schedules-more.spec`「固定版本 + 按标签 + 调度参数 + 超时 → 保存回显 → 立即执行的运行带参数、由匹配标签的服务器领取」 | 部分 | 设置 / 爬虫参数 / 环境变量已测（运行带上参数）；附加参数未测 |
| 立即启用开关 | `schedules.spec`「新建 Cron…」「间隔调度…」 | 已覆盖 |  |
| 预览下次触发 | `schedules.spec` 各用例；`flows/01` | 已覆盖 |  |
| 取消按钮 | `schedules.spec`「新建校验…」「一次性调度…」 | 已覆盖 |  |

### 21. 死信管理（/dead-letters，DeadLetters.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 页面加载：统计卡 / 消息表空状态 / 无连接提示 | `dead-letters.spec`「页面加载：统计卡与消息表空状态；无连接时提示创建」 | 已覆盖 |  |
| 筛选：选择集群连接 | `dead-letters.spec`「集群连接（专用 Redis）…」；`flows/10-distributed-dead-letter` | 已覆盖 | 需 Redis，无 redis-server 时跳过 |
| 筛选：项目名（PROJECT_NAME） | `dead-letters.spec`「集群连接…」 | 已覆盖 | 需 Redis |
| 筛选：爬虫名 | `dead-letters.spec`「集群连接…」 | 已覆盖 | 需 Redis |
| 查询按钮 | `dead-letters.spec`「集群连接…」；`flows/10-distributed-dead-letter` | 已覆盖 | 需 Redis；死信来自真实分布式运行（重试耗尽） |
| 输入框回车查询 | `dead-letters-more.spec`「团队级连接（描述 / 启用）→ 编辑（改名、停用）；回车查询 → 查看死信 → 刷新」 | 已覆盖 | 需要 redis-server（无则跳过） |
| 刷新按钮 | `dead-letters-more.spec`「团队级连接（描述 / 启用）→ 编辑（改名、停用）；回车查询 → 查看死信 → 刷新」 | 已覆盖 | 需要 redis-server（无则跳过） |
| 统计表"查看死信"（选中流） | `dead-letters-more.spec`「团队级连接（描述 / 启用）→ 编辑（改名、停用）；回车查询 → 查看死信 → 刷新」 | 已覆盖 | 需要 redis-server（无则跳过） |
| 单条重试 | `dead-letters.spec`「集群连接…」 | 已覆盖 | 需 Redis |
| 单条丢弃 | `dead-letters.spec`「集群连接…」 | 已覆盖 | 需 Redis |
| 批量勾选 + 重试选中 | `flows/10-distributed-dead-letter`「分布式运行 → 死信 → 勾选重投 / 丢弃 → 下一次运行消费重投的请求」 | 已覆盖 | 需要 redis-server（无则跳过） |
| 批量勾选 + 丢弃选中 | `flows/10-distributed-dead-letter`「分布式运行 → 死信 → …」 | 已覆盖 | 需要 redis-server（无则跳过） |
| 重试全部（最近 100） | `dead-letters.spec`「集群连接…」 | 已覆盖 | 需 Redis |
| 消息表分页 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需 Redis（栈已支持，无 redis-server 时跳过） + >10 条死信 |
| URL 外链 | — | 未覆盖 | 纯展示/低价值，暂未补 |
| 管理连接：新建（名称校验 / 归属 / Redis 地址只写不读） | `dead-letters.spec`「集群连接…」 | 已覆盖 | 需 Redis |
| 管理连接：编辑 | `dead-letters-more.spec`「团队级连接（描述 / 启用）→ 编辑（改名、停用）；回车查询 → 查看死信 → 刷新」 | 已覆盖 | 改名、停用、地址留空保持不变；需要 redis-server（无则跳过） |
| 管理连接：删除 | `dead-letters.spec`「集群连接…」 | 已覆盖 | 需 Redis |
| 管理连接：描述 / 启用开关 / 团队级归属 | `dead-letters-more.spec`「团队级连接（描述 / 启用）→ 编辑（改名、停用）；回车查询 → 查看死信 → 刷新」 | 已覆盖 | 需要 redis-server（无则跳过） |
| 无 retry/discard 权限时隐藏按钮 | `role-visibility.spec`「死信管理 · admin / owner / maintainer / developer / viewer」 | 已覆盖 | 重试选中 / 重试全部按 task:run（developer 及以上）、丢弃选中按 task:delete、管理连接按 credential:write（maintainer 及以上）；隐藏的操作接口 403 |

### 22. 服务器 · 列表（/servers，Nodes.vue + ServerTable + ServerFormDialog + BatchInstallDialog）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 列表渲染（状态 / Agent 版本 / 能力 / 标签 / 汇总标签） | `servers.spec`「列表：本机 Agent 在线、能力与版本；关键字 / Agent 状态筛选」 | 已覆盖 |  |
| 筛选：关键字（名称 / 地址） | `servers.spec`「列表：…」 | 已覆盖 |  |
| 筛选：人设状态（正常 / 维护 / 排空 / 停用） | `servers-ui.spec`「列表：人设状态筛选（正常 / 维护 / 排空中 / 停用）、刷新显示接口新建的服务器」 | 已覆盖 |  |
| 筛选：Agent 状态 | `servers.spec`「列表：…」 | 部分 | 只测"未安装""在线"；离线/版本过低/升级中未测 |
| 刷新按钮 | `servers-ui.spec`「列表：人设状态筛选（…）、刷新显示接口新建的服务器」 | 已覆盖 |  |
| 行点击 / 详情按钮 → 服务器详情 | `servers.spec`「详情：本机服务器 Agent v1 在线（只读查看）」「新建服务器…」 | 已覆盖 |  |
| 行删除 | `servers.spec`「列表删除服务器（未注册的空服务器）」 | 已覆盖 |  |
| 添加服务器（名称/主机必填、机房、标签） | `servers.spec`「新建服务器（带标签）…」 | 已覆盖 |  |
| 添加服务器：团队 / 槽位 / 备注 | `servers-ui.spec`「添加服务器：选择团队、设置槽位与备注 → 列表与详情显示」 | 已覆盖 |  |
| 批量安装 Agent v1 对话框 | `servers-ssh.spec`「批量安装 Agent v1：未配置管理通道的服务器标注出来；选中已配置的服务器提交 → 作业创建、结果列表」 | 部分 | 对话框交互、作业创建、结果列表已测；真实安装需要 SSH 目标机（本机不可行：不修改 macOS 远程登录设置、不添加 authorized_keys） |
| 升级提示 / 单用户隔离提示 | — | 未覆盖 | 需要 LEGACY_EXECUTORS / 旧执行器 —— 需旧 Agent 或单用户隔离服务器 |
| 分页 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需 >pageSize 台服务器 |
| 页签切换 服务器 / 旧通道 | `servers-ui.spec`「页签切换 服务器 / 旧通道；旧通道类型筛选、编辑、删除」 | 已覆盖 |  |

### 23. 服务器 · 旧通道页签（LegacyChannels.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 类型筛选 全部 / SSH / Docker / 旧 Agent | `servers-ui.spec`「页签切换 服务器 / 旧通道；旧通道类型筛选、编辑、删除」 | 已覆盖 | 旧通道数据用 sqliteExec 插入（LEGACY_EXECUTORS 关闭时新建接口 400） |
| 添加旧通道（所属服务器 / 名称 / 类型 / 端口 / SSH 用户/密码/私钥） | — | 未覆盖 | 需要 LEGACY_EXECUTORS / 旧执行器 —— 保存可测；可用性需 LEGACY_EXECUTORS + SSH/Docker |
| 健康检查 | — | 未覆盖 | 需要 LEGACY_EXECUTORS / 旧执行器 —— 需 SSH / Docker 目标 |
| 行操作：测试 | — | 未覆盖 | 需要 LEGACY_EXECUTORS / 旧执行器 —— 需 SSH / Docker 目标 |
| 行操作：轮换令牌（旧 Agent） | — | 未覆盖 | 需要 LEGACY_EXECUTORS / 旧执行器 —— 需旧 Agent 节点 |
| 行操作：编辑 | `servers-ui.spec`「页签切换 服务器 / 旧通道；旧通道类型筛选、编辑、删除」 | 已覆盖 | 接口回读 port；列表地址列显示 ssh_port 未随之变化（见"发现的缺陷"6） |
| 行操作：激活 | — | 未覆盖 | 需要 LEGACY_EXECUTORS / 旧执行器 —— 需可连通的旧通道 |
| 行操作：删除 | `servers-ui.spec`「页签切换 服务器 / 旧通道；旧通道类型筛选、编辑、删除」 | 已覆盖 | 先取消再确认 |

### 24. 服务器详情（/servers/:id，ServerDetail + AgentPanel + ServerAccessCard + ServerJobsCard + ServerAdminDialog）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 页头状态标签 + 概况描述 | `servers.spec`「详情：本机服务器…」 | 已覆盖 |  |
| 返回按钮 | `servers-ui.spec`「详情：返回按钮回到列表；切换状态为停用（确认后状态标签为停用）」 | 已覆盖 |  |
| 切换状态下拉：维护 / 排空中 / 正常 | `servers.spec`「新建服务器…」；`flows/08-server-maintenance`；`flows/14-server-drain`「服务器排空：运行中的任务继续完成、新任务不派发 → 恢复后派发」 | 已覆盖 | flows/14：排空中运行中任务继续完成、新任务排队 |
| 切换状态：停用（吊销令牌） | `servers-ui.spec`「详情：返回按钮回到列表；切换状态为停用（…）」 | 已覆盖 | 只对新建服务器操作；确认框含吊销令牌提示 |
| 状态与容量对话框：人设状态 / 槽位 / 标签 | `servers.spec`「新建服务器…」 | 已覆盖 |  |
| 状态与容量对话框：团队归属 / 单用户隔离警告 | `servers-ui.spec`「状态与容量：单用户隔离的共享服务器提示必须指定团队 → 选择团队保存后提示消失」 | 已覆盖 | 单用户隔离能力用 sqliteExec 写入 capabilities |
| 编辑服务器 | `servers.spec`「新建服务器…」 | 已覆盖 |  |
| 删除服务器（详情页） | `servers.spec`「新建服务器…」 | 已覆盖 |  |
| Agent 面板：信息渲染（agent_id / 能力） | `servers.spec`「详情：本机服务器…」 | 已覆盖 |  |
| Agent 面板：生成一行安装命令 | `servers.spec`「新建服务器…」 | 已覆盖 |  |
| Agent 面板：仅生成注册令牌 | `servers.spec`「新建服务器…」 | 已覆盖 |  |
| Agent 面板：复制命令 / 令牌 | `servers-ui.spec`「Agent 面板：…复制命令 / 令牌到剪贴板」 | 已覆盖 | context.grantPermissions 授权剪贴板后读回比对 |
| Agent 面板：控制面地址输入 / 停用旧 Agent 勾选 | `servers-ui.spec`「Agent 面板：自定义控制面地址进入安装命令；一键安装带"停用旧 Agent"；复制命令 / 令牌到剪贴板」 | 已覆盖 | 安装请求带 server_url 与 stop_legacy: true |
| Agent 面板：一键安装 / 升级 / 诊断 | `servers-ssh.spec`「管理通道：未配置时一键安装 / 诊断不可用 → 保存口令（只写不读）→ 一键安装与诊断作业因连接失败而失败 → 删除通道」 | 部分 | 按钮可用性、安装 / 诊断作业创建与失败已测；成功安装 / 升级需要 SSH 目标机（本机不可行：不修改 macOS 远程登录设置、不添加 authorized_keys） |
| 运行中任务卡：列表 + 行点击 + 刷新 | `flows/14-server-drain`「服务器排空：…」 | 部分 | 卡片列出运行中任务已断言；行点击 / 刷新未测 |
| 管理通道（SSH）卡：保存 / 删除 / 认证方式 / 重新记录指纹 | `servers-ssh.spec`「管理通道：…」 | 部分 | 口令方式保存（只写不读）/ 删除已测；私钥方式、重新记录指纹未测 |
| 作业卡：列表 / 选中看日志 / 刷新 | `servers-ssh.spec`「管理通道：…」 | 部分 | 作业列表、刷新已测；选中作业看日志未测 |
| 旧通道折叠面板 | — | 未覆盖 | 需要 LEGACY_EXECUTORS / 旧执行器 —— 需旧通道数据 |

### 25. 告警记录（/alerts/records，AlertRecords.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 筛选：按团队 | `alerts-more.spec`「连续失败 3 次触发告警 → 记录按严重级别 / 确认状态 / 团队 / 时间范围筛选」 | 已覆盖 |  |
| 筛选：按状态（触发中 / 已恢复） | `alerts.spec`「失败运行触发告警 → …」 | 已覆盖 |  |
| 筛选：按严重级别 | `alerts-more.spec`「连续失败 3 次触发告警 → 记录按严重级别 / 确认状态 / 团队 / 时间范围筛选」 | 已覆盖 |  |
| 筛选：按规则 | `alerts.spec`「失败运行触发告警…」；`flows/03-failure-alert` | 已覆盖 |  |
| 筛选：按确认状态 | `alerts-more.spec`「连续失败 3 次触发告警 → 记录按严重级别 / 确认状态 / 团队 / 时间范围筛选」 | 已覆盖 |  |
| 筛选：按时间范围 | `alerts-more.spec`「连续失败 3 次触发告警 → 记录按严重级别 / 确认状态 / 团队 / 时间范围筛选」 | 已覆盖 |  |
| 刷新按钮 | `alerts-more.spec`「连续失败 3 次触发告警 → 记录按严重级别 / 确认状态 / 团队 / 时间范围筛选」 | 已覆盖 |  |
| 单条确认 | `alerts.spec`「失败运行触发告警…」 | 已覆盖 |  |
| 单条解决（+ 恢复通知） | `alerts.spec`「失败运行触发告警…」；`flows/03` | 已覆盖 |  |
| 批量勾选 + 批量确认 | `alerts.spec`「批量确认：勾选两条触发中的记录一起确认」 | 已覆盖 |  |
| 分页 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需 >20 条记录 |
| 无 alert:write 时隐藏操作 / 勾选列 | `role-visibility.spec`「告警记录 · admin / owner / maintainer / developer / viewer」 | 已覆盖 | 勾选列 / 批量确认 / 确认 / 解决按 alert:write（maintainer 及以上）；ack / batch-ack / resolve 接口 403 |
| 自动恢复（再成功后 resolved） | `flows/03-failure-alert` | 已覆盖 |  |

### 26. 告警规则（/alerts/rules，AlertRules.vue + AlertRuleFormDialog + 静默对话框）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 筛选：按团队 | `admin-ui.spec`「告警规则：按团队筛选；新建时关闭"启用"开关；不可用类型的旧规则显示"暂不可用"」 | 已覆盖 |  |
| 筛选：按作用域 | `alerts-more.spec`「规则：连续失败 + 项目作用域、服务器离线 + 服务器标签作用域；作用域 / 启用筛选；启停开关；静默到指定时间」 | 已覆盖 |  |
| 筛选：按规则类型 | `alerts.spec`「筛选：按规则类型过滤」 | 已覆盖 |  |
| 筛选：按启用状态 | `alerts-more.spec`「规则：连续失败 + 项目作用域、服务器离线 + 服务器标签作用域；作用域 / 启用筛选；启停开关；静默到指定时间」 | 已覆盖 |  |
| 刷新按钮 | `alerts-more.spec`「规则：连续失败 + 项目作用域、服务器离线 + 服务器标签作用域；作用域 / 启用筛选；启停开关；静默到指定时间」 | 已覆盖 |  |
| 新建规则：必填校验（名称 / 作用域对象） | `alerts.spec`「新建规则（爬虫作用域 + 绑定渠道）→ 静默 → 解除静默 → 删除」 | 已覆盖 |  |
| 新建规则：规则类型 运行失败（默认） | `alerts.spec`「新建规则…」；`flows/03` | 已覆盖 |  |
| 新建规则：其他类型参数（连续失败 / 0 条 / 条目下降 / 错误率 / 时长异常 / 长时间未成功 / 节点离线 / 调度错过 / 队列积压 / 死信 / 运行时告警） | `alerts-more.spec`「规则：连续失败 + 项目作用域、服务器离线 + 服务器标签作用域；作用域 / 启用筛选；启停开关；静默到指定时间」；`alerts-more.spec`「连续失败 3 次触发告警 → …」 | 部分 | "连续失败"（表单 + 真实触发）、"服务器离线"（表单）已测；其余 9 类未测（队列积压 / 死信触发需 Redis 分布式，节点离线触发需停 Agent） |
| 作用域：爬虫 | `alerts.spec`「新建规则…」；`flows/03` | 已覆盖 |  |
| 作用域：团队 / 项目 / 服务器标签（标签增删行） | `alerts-more.spec`「规则：连续失败 + 项目作用域、服务器离线 + 服务器标签作用域；作用域 / 启用筛选；启停开关；静默到指定时间」 | 部分 | 项目、服务器标签作用域已测；团队作用域与标签删除行未测 |
| 所属团队选择 | `alerts.spec`「新建规则…」 | 已覆盖 |  |
| 严重级别 | `alerts.spec`「新建规则…」（编辑时改 critical） | 已覆盖 |  |
| 冷却期 / 统计窗口 | `flows/03`（冷却期 0）；`alerts-more.spec`「规则：连续失败 + 项目作用域、服务器离线 + 服务器标签作用域；作用域 / 启用筛选；启停开关；静默到指定时间」 | 已覆盖 | 冷却期 0（flows/03）、统计窗口 120 分钟均已保存校验 |
| 绑定渠道（多选） | `alerts.spec`「新建规则…」；`flows/03` | 已覆盖 |  |
| 恢复时通知开关 | `flows/03-failure-alert` | 已覆盖 |  |
| 启用开关（表单内） | `admin-ui.spec`「告警规则：…新建时关闭"启用"开关…」 | 已覆盖 |  |
| 编辑规则（类型不可改、回显） | `alerts.spec`「新建规则…」 | 已覆盖 |  |
| 列表启用 / 停用开关 | `alerts-more.spec`「规则：连续失败 + 项目作用域、服务器离线 + 服务器标签作用域；作用域 / 启用筛选；启停开关；静默到指定时间」 | 已覆盖 |  |
| 静默：按分钟 | `alerts.spec`「新建规则…」；`flows/15-alert-silence`「告警静默期间不发通知、静默结束后恢复」 | 已覆盖 | flows/15：静默期间不出记录、不发通知，到期后恢复 |
| 静默：到指定时间 | `alerts-more.spec`「规则：连续失败 + 项目作用域、服务器离线 + 服务器标签作用域；作用域 / 启用筛选；启停开关；静默到指定时间」 | 已覆盖 |  |
| 解除静默 | `alerts.spec`「新建规则…」 | 已覆盖 |  |
| 删除规则 | `alerts.spec`「新建规则…」 | 已覆盖 |  |
| "暂不可用"标签 | `admin-ui.spec`「告警规则：…不可用类型的旧规则显示"暂不可用"」 | 已覆盖 | dead_letter 类型不能新建：先建 run_failed 规则再用 sqliteExec 改类型 |
| 分页 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需 >10 条规则 |

### 27. 通知渠道（/alerts/channels，AlertChannels.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 筛选：按团队 | `alert-channels-im.spec`「按团队筛选、刷新；停用后重新启用；新建时关闭"启用"开关」 | 已覆盖 |  |
| 刷新按钮 | `alert-channels-im.spec`「按团队筛选、刷新；…」 | 已覆盖 |  |
| 新建：通用 Webhook（URL 必填 + HMAC 密钥） | `alerts.spec`「新建 Webhook 渠道 → 测试发送 → …」；`flows/03` | 已覆盖 |  |
| 新建：钉钉 / 飞书 / 企业微信（Webhook URL + 加签密钥） | `alert-channels-im.spec`「钉钉：加签密钥 → 测试发送 → …」「飞书：加签密钥 → …」「企业微信：没有加签密钥项 → …」 | 已覆盖 | webhook 指向本地 mock，断言请求体格式与签名 |
| 新建：邮件（SMTP 主机/端口/用户名/密码/发件人/收件人/STARTTLS/SSL） | `alert-channels-im.spec`「邮件：必填校验 → SMTP 主机 / 端口 / 发件人 / 多个收件人 → 测试发送 → mock SMTP 收到邮件」 | 已覆盖 | 本地 mock SMTP；SMTP 密码只写不读已测；用户名认证与 STARTTLS / SSL 未测（mock 不支持） |
| 归属选择（团队 / 平台级） | `alerts.spec`「新建 Webhook 渠道…」 | 部分 | 只选团队；平台级未测 |
| 启用开关（表单内） | `alert-channels-im.spec`「按团队筛选、刷新；…新建时关闭"启用"开关」 | 已覆盖 |  |
| 测试发送成功（mock 收到带签名请求） | `alerts.spec`「新建 Webhook 渠道…」；`flows/03` | 已覆盖 |  |
| 测试发送失败提示 | `alerts.spec`「测试发送失败时提示错误（目标地址不可达）」 | 已覆盖 |  |
| 编辑（URL / 密钥留空保持） | `alerts.spec`「新建 Webhook 渠道…」 | 已覆盖 |  |
| 列表启用开关（停用） | `alerts.spec`「新建 Webhook 渠道…」；`alert-channels-im.spec`「按团队筛选、刷新；停用后重新启用；…」 | 已覆盖 |  |
| 删除 | `alerts.spec`「新建 Webhook 渠道…」 | 已覆盖 |  |
| 无写权限时"只读" | `role-visibility.spec`「通知渠道 · admin / owner / maintainer / developer / viewer」；`role-visibility.spec`「告警规则 · admin / owner / maintainer / developer / viewer」 | 已覆盖 | developer / viewer 行内显示"只读"、启用开关禁用；新建 / 测试 / PATCH / DELETE 接口 403（告警规则同） |

### 28. 团队（/teams，Teams.vue + SecretManager + SharedGitCredentialCard）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 左侧团队列表 + 选中团队 | `teams.spec` 各用例 | 已覆盖 |  |
| 新建团队（名称 / 描述；新建后自动选中） | `teams.spec`「新建团队 → 添加成员（viewer）→ 改为 developer → 移出」 | 已覆盖 |  |
| 新建团队：标识（slug）自定义 | `users-teams-more.spec`「新建团队：自定义标识（slug）显示在团队信息中」 | 已覆盖 |  |
| 新建团队按钮按 platform:teams 显隐 | `teams.spec`「团队 maintainer：按用户 ID 添加成员，不能任免 owner」 | 已覆盖 |  |
| 编辑团队 | `teams.spec`「编辑团队描述 → 归档空团队」 | 已覆盖 |  |
| 归档团队 | `teams.spec`「编辑团队描述 → 归档空团队」 | 已覆盖 | 非空团队归档的拦截未测 |
| 成员：远程搜索用户添加 | `teams.spec`「新建团队 → 添加成员…」；`flows/04` | 已覆盖 |  |
| 成员：填写用户 ID 添加（非管理员） | `teams.spec`「团队 maintainer…」 | 已覆盖 |  |
| 成员：角色选择（maintainer 不能分配 owner） | `teams.spec`「团队 maintainer…」 | 已覆盖 |  |
| 成员：行内改角色 | `teams.spec`「新建团队 → …」；`flows/04` | 已覆盖 |  |
| 成员：移出 | `teams.spec`「新建团队 → …」 | 已覆盖 |  |
| 成员：owner 行不可编辑 | `teams.spec`「团队 maintainer…」 | 已覆盖 |  |
| 资源概览：计数 + 项目卡跳转 | `teams.spec`「资源概览：项目 / 爬虫计数并可跳转」 | 已覆盖 |  |
| 资源概览：爬虫 / 调度卡跳转 | `admin-ui.spec`「团队：资源概览爬虫 / 调度卡跳转；密钥页签编辑（改值、描述）→ 停用 → 启用」 | 已覆盖 |  |
| 资源概览：团队服务器表 | `teams.spec`「资源概览…」 | 部分 | 只测空状态；有团队服务器时的表格未测 |
| 密钥页签：新建 / 停用 / 删除（值不回显） | `teams.spec`「密钥页签：新建 → 停用 → 删除（值不回显）」 | 已覆盖 |  |
| 密钥页签：编辑 / 启用 | `admin-ui.spec`「团队：…密钥页签编辑（改值、描述）→ 停用 → 启用」 | 已覆盖 |  |
| Git 凭据页签：新建（必填校验）/ 删除 | `teams.spec`「Git 凭据页签：新建团队凭据（必填校验）→ 删除」 | 已覆盖 |  |
| Git 凭据页签：编辑 / 停用启用 / SSH 认证方式 | `admin-ui.spec`「团队 Git 凭据页签：编辑（改为 SSH 密钥 + 口令 + 默认分支）→ 停用 → 启用」 | 已覆盖 |  |
| 告警渠道页签：列表 + 前往通知渠道 | `teams.spec`「告警渠道页签：列出团队级渠道并可前往通知渠道」 | 已覆盖 |  |

### 29. 用户管理（/users，Users.vue + AllTokensDialog）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 筛选：按用户名 | `users.spec` 各用例（searchUser） | 已覆盖 |  |
| 筛选：按团队 | `users-teams-more.spec`「创建：邮箱 + 平台管理员 + 关闭首次改密 → 按团队 / 启用状态筛选 → 编辑里关闭"启用"」 | 已覆盖 |  |
| 筛选：按状态（启用 / 禁用 / 待审批） | `users.spec`「禁用 → 不能登录 → 启用 → 可以登录；状态筛选」「审批待审批账号并加入团队」；`users-teams-more.spec`「创建：邮箱 + 平台管理员 + 关闭首次改密 → 按团队 / 启用状态筛选 → 编辑里关闭"启用"」 | 已覆盖 | 启用 / 禁用 / 待审批均已测 |
| 搜索 / 重置按钮 | `users.spec`（搜索）；`users-teams-more.spec`「创建：邮箱 + 平台管理员 + 关闭首次改密 → 按团队 / 启用状态筛选 → 编辑里关闭"启用"」 | 已覆盖 |  |
| 创建用户：必填校验（用户名 / 密码长度） | `users.spec`「新建用户：必填校验 → 带团队归属创建 → 首次登录须改密」 | 已覆盖 |  |
| 创建用户：姓名 / 团队归属（添加 / 移除行）/ 首次登录改密默认开 | `users.spec`「新建用户…」；`flows/04`；`users-teams-more.spec`「创建：邮箱 + 平台管理员 + 关闭首次改密 → 按团队 / 启用状态筛选 → 编辑里关闭"启用"」 | 部分 | 团队归属、关闭"首次登录改密"已测；移除团队行未测 |
| 创建用户：邮箱 / 平台管理员开关 | `users-teams-more.spec`「创建：邮箱 + 平台管理员 + 关闭首次改密 → 按团队 / 启用状态筛选 → 编辑里关闭"启用"」 | 已覆盖 |  |
| 编辑用户（用户名禁用、改姓名与团队角色） | `users.spec`「编辑用户：修改姓名与团队角色」 | 已覆盖 |  |
| 编辑用户：启用开关 | `users-teams-more.spec`「创建：邮箱 + 平台管理员 + 关闭首次改密 → 按团队 / 启用状态筛选 → 编辑里关闭"启用"」 | 已覆盖 | 关闭后状态为禁用且不能登录 |
| 重置密码（不一致校验 → 成功，旧会话失效） | `users.spec`「重置密码：两次不一致校验 → …」 | 已覆盖 |  |
| 禁用 / 启用 | `users.spec`「禁用 → 不能登录 → 启用…」 | 已覆盖 |  |
| 审批待审批账号（团队 + 角色） | `users.spec`「审批待审批账号并加入团队」 | 已覆盖 | pending 账号靠改库造（开放注册关闭） |
| 全部 API Token：关键字筛选 | `users.spec`「全部 API Token：按用户筛选 → 吊销 → …」 | 已覆盖 |  |
| 全部 API Token：吊销 | `users.spec`「全部 API Token…」 | 已覆盖 |  |
| 全部 API Token：包含已吊销 | `users.spec`「全部 API Token…」 | 已覆盖 |  |
| 全部 API Token：刷新 | `admin-ui.spec`「刷新：全部 API Token、登录日志、升级待办显示接口新产生的数据」 | 已覆盖 |  |
| 分页 | — | 未覆盖 | 需要构造特定数据（分页量级 / 异常包 / 特殊文件等），暂未补 —— 需 >pageSize 用户 |

### 30. 安全审计 · 操作审计页签（/audit，SecurityAudit + AuditLogs）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 页签切换 操作审计 / 登录日志（URL ?tab 同步） | `navigation.spec`「旧路径跳转…」 | 已覆盖 |  |
| 筛选：按时间范围 | `audit-more.spec`「按团队筛选（非默认团队）只显示该团队的记录；时间范围筛选；重置」 | 已覆盖 |  |
| 筛选：按操作者 | `audit-logs.spec`「按操作者 + 结果"拒绝"筛选越权操作」 | 已覆盖 |  |
| 筛选：按动作（通配） | `audit-logs.spec`「按动作 + 资源类型筛选到新建团队的记录…」 | 已覆盖 |  |
| 筛选：按资源类型 | `audit-logs.spec`「按动作 + 资源类型…」 | 已覆盖 |  |
| 筛选：按资源 ID | `audit-logs.spec`「按动作 + 资源类型…」 | 已覆盖 |  |
| 筛选：按团队（含清空） | `audit-logs.spec`「按动作 + 资源类型…」；`audit-more.spec`「按团队筛选（非默认团队）…」 | 已覆盖 |  |
| 筛选：按结果（成功 / 拒绝 / 失败） | `audit-logs.spec`「按操作者 + 结果"拒绝"…」；`audit-more.spec`「结果"失败"：重名创建团队（HTTP 400）被记为失败」 | 已覆盖 |  |
| 查询 / 重置 | `audit-logs.spec`「按动作 + 资源类型…」 | 已覆盖 |  |
| 行展开详情（请求 / 来源 / 变更） | `audit-logs.spec`「按动作 + 资源类型…」 | 已覆盖 |  |
| 分页（翻页 / 每页条数） | `audit-logs.spec`「分页：翻页与每页条数」 | 已覆盖 | 记录不足一页时 skip |
| 非管理员只看有 audit:read 的团队 | `role-visibility.spec`「菜单与平台页 · owner / maintainer」 | 已覆盖 | 副标题"只显示你有 audit:read 的团队的记录"；接口只返回本团队记录，指定其他团队 404；developer / viewer 菜单隐藏、直接访问跳回仪表盘、接口 403 |

### 31. 安全审计 · 登录日志页签（LoginLogs.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 筛选：按用户名（查询按钮 / 回车） | `login-logs.spec`「按用户名与结果筛选成功 / 失败登录」 | 已覆盖 |  |
| 筛选：按结果（成功 / 失败 / 清空） | `login-logs.spec`「按用户名与结果筛选…」 | 已覆盖 |  |
| 刷新按钮 | `admin-ui.spec`「刷新：全部 API Token、登录日志、升级待办显示接口新产生的数据」 | 已覆盖 |  |
| 分页（下一页 / 每页条数） | `login-logs.spec`「分页：翻页与每页条数」 | 已覆盖 | 不足一页时 skip |
| 页签按权限显示（canLoginLogs） | `role-visibility.spec`「菜单与平台页 · admin / owner / maintainer」 | 已覆盖 | 只有平台管理员显示"登录日志"页签；非管理员调登录日志接口只返回本人记录 |

### 32. 升级待办（/governance/todos，GovernanceTodos.vue）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 待办卡片渲染 + 计数之和 = 总数 | `governance.spec`「全平台视图：各项计数之和等于总数；…」 | 已覆盖 |  |
| 筛选：按团队 | `governance.spec`「全平台视图…」 | 已覆盖 |  |
| 刷新按钮 | `admin-ui.spec`「刷新：全部 API Token、登录日志、升级待办显示接口新产生的数据」 | 已覆盖 |  |
| 条目链接跳转（项目） | `governance.spec`「全平台视图…」 | 部分 | 只测项目链接；服务器 / 规则 / 凭据等其他条目链接未测 |
| maintainer 只看本团队 | `governance.spec`「团队 maintainer 只看本团队的待办」 | 已覆盖 |  |
| 无权限跳回仪表盘 | `governance.spec`「普通 developer 无权访问升级待办…」 | 已覆盖 |  |
| 无待办空状态"升级就绪" | — | 未覆盖 | 共享测试栈中不可行 —— 共享栈中难以清零 |
| 旧执行器开启状态显示 | — | 部分 | 只断言"已关闭"；开启需 LEGACY_EXECUTORS=true |

### 33. 个人中心（/profile，Profile.vue + ProfileHero / AccountCard / ApiTokenCard / MyGitCredentialCard / SharedGitCredentialCard）

| 功能点 | 覆盖测试 | 状态 | 备注 |
| --- | --- | --- | --- |
| 资料头卡（用户名 / 团队角色 / 邮箱 / 注册时间） | — | 部分 | 保存资料后未断言头卡刷新 |
| 编辑资料：姓名 / 邮箱 保存 | `profile.spec`「编辑资料 → 修改密码（校验、旧密码错误、成功后会话延续）」 | 已覆盖 |  |
| 修改密码：不一致校验 / 旧密码错误 / 成功后会话延续 | `profile.spec`「编辑资料 → 修改密码…」 | 已覆盖 |  |
| API Token：新建（名称必填禁用、明文只显示一次、可调接口） | `profile.spec`「API Token：新建（明文只显示一次）→ 可调接口 → 吊销后 401」；`flows/07-api-token` | 已覆盖 |  |
| API Token：限定团队 / 权限范围 / 有效期 | `profile-more.spec`「API Token：限定团队 + 只读权限范围 + 30 天有效期 → 只能读本团队，写操作 403」 | 已覆盖 |  |
| API Token：复制明文按钮 | `admin-ui.spec`「API Token：新建后"复制"按钮把明文写入剪贴板」 | 已覆盖 | 剪贴板内容等于明文，且该 Token 可调接口 |
| API Token：吊销 | `profile.spec`「API Token…」；`flows/07` | 已覆盖 |  |
| 我的 Git 凭据：密码/Token 方式保存 → 已配置 → 清除（popconfirm） | `profile.spec`「我的 Git 凭据：保存 → 已配置（密文不回显）→ 清除」 | 已覆盖 |  |
| 我的 Git 凭据：SSH 密钥方式（SecureTextarea 显示/隐藏、私钥口令） | `profile-more.spec`「我的 Git 凭据：SSH 方式（私钥遮罩显示、口令只写）→ 保存 → 摘要显示 SSH → 清除」 | 已覆盖 |  |
| 管理员：Git 凭据管理卡 新建（平台 / 团队作用域） | `admin-ui.spec`「个人中心 · Git 凭据管理卡（管理员）：新建平台 / 团队作用域 → 编辑 → 停用 / 启用 → 删除」 | 已覆盖 |  |
| 管理员：Git 凭据管理卡 编辑 / 停用启用 / 删除 | `admin-ui.spec`「个人中心 · Git 凭据管理卡（管理员）：…」 | 已覆盖 |  |

---

---

## 按角色的按钮显隐矩阵

`specs/role-visibility.spec.js`：在新团队里为 owner / maintainer / developer / viewer 各建一个非平台管理员账号（平台管理员 admin 作对照组，验证定位器本身正确），
逐页断言写操作的显示（✓）/ 隐藏或禁用（✗）；期望值由 `backend/app/core/permissions.py` 的角色预设推出（用例先核对 `/auth/me` 的团队权限与预设一致）。
界面隐藏的操作再用该角色的 token 直接调接口：全部返回 **403**；其他团队的 owner 调本团队资源的写接口全部返回 **404**。

| 页面 | 操作 | 权限码 | admin | owner | maintainer | developer | viewer |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 项目列表 | 创建项目 / 编辑 | project:write | ✓ | ✓ | ✓ | ✗ | ✗ |
| 项目列表 | 删除 | project:delete | ✓ | ✓ | ✓ | ✗ | ✗ |
| 项目工作台 · 代码 / 版本 | 上传新版本、从 Git 同步 | code:write | ✓ | ✓ | ✓ | ✓ | ✗ |
| 项目工作台 · 版本 | 发布 / 回滚到此版本 | 界面 project:write，接口 code:write | ✓ | ✓ | ✓ | ✗（接口允许，缺陷 4） | ✗ |
| 项目工作台 · 爬虫 | 立即发现 | code:write | ✓ | ✓ | ✓ | ✓ | ✗ |
| 项目工作台 · 爬虫 | 登记爬虫 | spider:create | ✓ | ✓ | ✓ | ✗ | ✗ |
| 项目工作台 · 爬虫 | 启用开关 | spider:write | ✓ | ✓ | ✓ | ✓ | ✗（禁用） |
| 项目工作台 · 爬虫 / 爬虫列表 / 爬虫详情 | 运行 | task:run | ✓ | ✓ | ✓ | ✓ | ✗ |
| 项目工作台 · 设置 | 名称等表单可编辑、保存设置 | project:write | ✓ | ✓ | ✓ | ✗ | ✗ |
| 项目工作台 · 设置 / 团队 · 密钥 | 新建密钥、编辑 / 停用 / 删除 | credential:write | ✓ | ✓ | ✓ | ✗ | ✗ |
| 爬虫列表 | 登记爬虫 | spider:create | ✓ | ✓ | ✓ | ✗ | ✗ |
| 爬虫列表 / 爬虫详情 · 设置 | 编辑、保存设置 | spider:write | ✓ | ✓ | ✓ | ✓ | ✗ |
| 爬虫列表 / 爬虫详情 | 删除 | spider:delete | ✓ | ✓ | ✓ | ✗ | ✗ |
| 任务列表 / 任务详情 | 停止 / 重试 | task:run | ✓ | ✓ | ✓ | ✓ | ✗ |
| 任务列表 | 删除 | task:delete | ✓ | ✓ | ✓ | ✗ | ✗ |
| 定时任务 | 新建 / 编辑 / 运行 / 删除 / 启停开关 | schedule:write | ✓ | ✓ | ✓ | ✓ | ✗ |
| 团队 | 新建团队 | platform:teams | ✓ | ✗ | ✗ | ✗ | ✗ |
| 团队 | 编辑 / 归档团队 | team:write | ✓ | ✓ | ✗ | ✗ | ✗ |
| 团队 · 成员 | 添加成员、移出（非 owner 行） | team:members | ✓ | ✓ | ✓ | ✗ | ✗ |
| 团队 · 成员 | 移出 owner 行 | owner / 平台管理员 | ✓ | ✓ | ✗ | ✗ | ✗ |
| 团队 | 密钥页签 | credential:read | ✓ | ✓ | ✓ | ✓ | ✓ |
| 团队 | Git 凭据页签 | credential:write | ✓ | ✓ | ✓ | ✗ | ✗ |
| 告警规则 / 通知渠道 / 告警记录 | 新建、编辑 / 删除 / 静默 / 测试发送、启用开关、确认 / 解决 / 批量确认 / 勾选列（无权时显示"只读"） | alert:write | ✓ | ✓ | ✓ | ✗ | ✗ |
| 死信管理 | 管理连接 | credential:write | ✓ | ✓ | ✓ | ✗ | ✗ |
| 死信管理 | 重试选中 / 重试全部 | task:run | ✓ | ✓ | ✓ | ✓ | ✗ |
| 死信管理 | 丢弃选中 | task:delete | ✓ | ✓ | ✓ | ✗ | ✗ |
| 菜单 | 服务器（直接访问跳回仪表盘） | platform:nodes | ✓ | ✗ | ✗ | ✗ | ✗ |
| 菜单 | 用户管理（直接访问跳回仪表盘） | platform:users | ✓ | ✗ | ✗ | ✗ | ✗ |
| 菜单 | 安全审计、升级待办 | audit:read | ✓ | ✓ | ✓ | ✗ | ✗ |
| 安全审计 | 登录日志页签 | platform:users | ✓ | ✗ | ✗ | ✗ | ✗ |

另：团队四档角色都有 node / schedule / alert / credential 的读权限，仪表盘"无权查看"卡片与项目密钥"没有查看密钥的权限"提示对成员账号不会出现，
用只含 `task:read / project:read / spider:read / code:read` 的 API Token 登录界面触发（`role-visibility.spec`「受限 API Token…」）。

## 关联流程

`e2e/flows/` 下每个文件一条跨栏目流程。"本轮新增"指 flows/09～15。

| 流程 | 用例 | 步骤链 | 新增 |
| --- | --- | --- | --- |
| `flows/01-main-flow` | 主流程：项目 → 发布 → 运行 → 任务成功 → 日志统计 → 调度 → 调度运行成功 → 停用 | 项目列表（创建上传型）→ 项目工作台·版本（上传、发布 v1）→ 项目工作台·爬虫（爬虫出现、运行）→ 运行对话框（默认本机服务器）→ 任务列表（刷新至成功）→ 任务详情（日志、指标 条目=3）→ 定时任务（新建 1 分钟间隔调度、预览）→ 立即执行 → 调度器自动触发 → 触发记录抽屉 → 停用调度 | |
| `flows/02-params-secrets` | 参数与密钥：项目密钥 → 爬虫默认 env 引用 → 运行详情与日志打码 | 项目设置·密钥管理（新建项目级密钥）→ 爬虫详情·设置（默认 env = `secret:<名>`）→ 运行对话框 → 任务详情（env 显示 `******`）→ 日志 / 日志下载接口打码 | |
| `flows/03-failure-alert` | 失败与告警：渠道 → 规则 → 失败运行 → 告警 → 通知 → 解决 → 成功后自动恢复 | 通知渠道（新建 Webhook、测试发送）→ 告警规则（运行失败、爬虫作用域、冷却 0、恢复通知）→ 爬虫详情运行（失败）→ 告警记录（触发中、手动解决、收到 resolved）→ 再失败 → 发布修复版本 → 运行成功 → 告警自动恢复 | |
| `flows/04-team-permissions` | 团队与权限：viewer 只读 → developer 可运行 | 用户管理（建用户）→ 团队·成员（加为 viewer）→ 登录 + 首次改密 → 爬虫列表 / 详情（无运行、删除按钮；接口 403）→ 团队·成员（改为 developer）→ 爬虫详情运行 → 任务详情成功 | |
| `flows/05-version-rollback` | 版本发布与回滚：v1 → 运行 → v2 发布（missing）→ 回滚 v1 → 恢复 | 项目工作台·版本（上传发布 v1）→ 爬虫详情运行 → 版本（上传发布 v2）→ 项目工作台·爬虫（旧爬虫 missing）→ 爬虫详情（missing 提示）→ 任务详情（历史运行可查）→ 版本（回滚 v1）→ 爬虫恢复并再次运行 | |
| `flows/06-delete-project-cascade` | 删除项目级联：调度停用、详情 404、列表消失、运行历史保留 | 定时任务（启用中的调度）→ 项目列表（删除）→ 项目工作台（"项目不存在或已删除"、返回列表）→ 定时任务（已停用）→ 任务列表 / 任务详情（运行历史保留） | |
| `flows/07-api-token` | API Token：新建 → 调接口创建运行 → 界面可见 → 吊销后 401 | 个人中心·API Token（新建，明文只显示一次）→ 接口创建运行 → 任务列表（刷新至成功）→ 任务详情 → 个人中心（吊销）→ 接口 401 | |
| `flows/08-server-maintenance` | 服务器维护：维护中不派发 → 恢复后派发成功 | 服务器详情（切维护）→ 服务器列表（显示维护）→ 运行对话框（指定该服务器被禁用 / 拒绝；任意服务器排队）→ 任务详情（排队不领取）→ 服务器详情（恢复正常）→ 任务成功 | |
| `flows/09-git-sync` | Git 项目：创建 → 同步 → 版本 → 发布 → 运行 → 自动同步检测新提交 | 项目列表（创建 Git 型，本地 HTTPS Git 仓库）→ 项目工作台·代码（从 Git 同步、作业对话框）→ 版本（#1 带提交号、发布）→ 爬虫（出现）→ 运行（使用该提交的代码）→ 设置（开启自动同步）→ 推送新提交 → 后台自动生成 #2（不自动发布）→ 版本（刷新）→ 代码（同步作业记录、查看日志） | 本轮新增 |
| `flows/10-distributed-dead-letter` | 分布式运行 → 死信 → 勾选重投 / 丢弃 → 下一次运行消费重投的请求 | 运行对话框（分布式 2 worker、集群连接、命名空间）→ 任务详情（成功）→ 死信管理（选连接、按命名空间 / 爬虫查询 3 条）→ 勾选 2 条重试选中 → 勾选 1 条丢弃选中 → 再次分布式运行 → 死信管理（重投请求被消费后再次进入死信） | 本轮新增 |
| `flows/11-rollback-schedule` | 版本回滚后，调度触发的运行使用回滚后的版本 | （接口准备 v1 / v2 与停用的一次性调度）→ 项目工作台·版本（回滚到 v1）→ 定时任务（启用调度）→ 调度到点自动触发 → 任务详情（代码版本 r1、触发方式调度；日志为 v1 标记） | 本轮新增 |
| `flows/12-team-isolation` | 团队 A / B 隔离：列表不可见、跨团队链接 404 | （接口准备 A 团队的项目 / 爬虫 / 运行 / 调度 / 密钥 / 渠道）→ B 成员：项目列表 → 爬虫列表 → 任务列表 → 定时任务 → 通知渠道 → 顶栏团队切换器（均不可见）→ 跨团队打开项目 / 爬虫 / 任务详情（"不存在" / 错误提示，接口 404）→ A 成员：项目列表 / 详情 / 任务详情可见 | 本轮新增 |
| `flows/13-secret-rotation` | 密钥轮换后，下一次运行使用新值；密钥轮换后，旧运行日志里的旧值仍打码 | 爬虫详情运行（旧值）→ 项目设置·密钥管理（编辑/改值）→ 爬虫详情运行（新值）→ 任务详情·日志（打码）；第二个用例：轮换、删除密钥后旧运行日志仍打码 | 本轮新增 |
| `flows/14-server-drain` | 服务器排空：运行中的任务继续完成、新任务不派发 → 恢复后派发 | （接口启动运行中任务）→ 服务器详情（切排空中、运行中任务卡可见）→ 新任务（指定服务器 409、任意服务器排队）→ 运行中任务继续完成 → 任务详情（成功）→ 服务器详情（恢复正常）→ 排队任务派发成功 | 本轮新增 |
| `flows/15-alert-silence` | 告警静默期间不发通知、静默结束后恢复 | （接口准备渠道与规则）→ 告警规则（静默 1 分钟）→ 失败运行（无记录、无通知）→ 静默到期（规则列表恢复"静默"按钮）→ 再次失败 → 收到通知 → 告警记录可见 | 本轮新增 |

## 本机无法运行时自动跳过的用例

| 条件 | 跳过的用例 | 说明 |
| --- | --- | --- |
| PATH 中没有 `redis-server`（或未设 `E2E_REDIS_SERVER`），栈不起专用 Redis（`stack.redisUrl` 为空） | `distributed.spec` 全部 3 个用例（`beforeEach` 中 `test.skip`）；`dead-letters.spec`「集群连接（专用 Redis）：新建 → 查询死信 → 重试 / 丢弃 / 重试全部 → 删除连接」；`dead-letters-more.spec` 全部用例（`beforeEach` 中 `test.skip`）；`flows/10-distributed-dead-letter` | `dead-letters.spec` 的页面加载 / 空状态用例仍会运行 |
| PATH 中没有 `openssl`（或未设 `E2E_OPENSSL`），栈不起本地 HTTPS Git 服务器（`stack.git` 为空） | `flows/09-git-sync` | 自签证书只通过 `GIT_SSL_CAINFO` 传给后端的 git 子进程，不改系统信任 |
| 审计记录不足 20 条 | `audit-logs.spec`「分页：翻页与每页条数」 | 共享栈跑过其他用例后通常满足 |
| 登录日志不足 20 条 | `login-logs.spec`「分页：翻页与每页条数」 | 同上 |

## 发现的缺陷

### 发现的缺陷

#### 已修

1. **改密页（/change-password）"退出登录"没有吊销服务端 token**
   - 现象：改密页的"退出登录"只清本地 token，没有调用服务端 `POST /auth/logout`，旧 token 在服务端仍然有效（顶栏用户菜单的"退出登录"会吊销）。
   - 修复：`frontend/src/views/ChangePassword.vue` 的 `handleLogout` 先调用 logout 接口，再清本地状态。
   - 回归：`auth-more.spec`「首次改密页：必填 / 至少 8 位校验；"退出登录"回到登录页且 token 失效」（退出后用旧 token 调 `/auth/me` 为 401）。
2. **Docker socket 候选路径写死了开发者本机的绝对路径**
   - 现象：`backend/app/services/docker_service.py` 的 Docker socket 候选路径里写死了某位开发者本机用户目录下的 `.docker/run/docker.sock` 绝对路径，换机器即失效。
   - 修复：改为 `os.path.expanduser('~/.docker/run/docker.sock')`。
   - 回归：`backend/tests/test_docker_socket_resolve.py`。

3. **密钥轮换（或删除）后，历史运行日志里的旧密钥值不再被打码**
   - 现象：日志存储为明文，仅在读取时按密钥的"当前值"替换为 `******`；密钥轮换或删除后，旧运行日志中的旧值以明文显示。
   - 修复（方案 A）：Agent 领取运行时，把 env 中 `secret:<name>` 解析出的值加密保存为运行的快照（`task_instance.secret_values_enc`，迁移 `p5_secret_snapshot`）；日志查询、下载、SSE 按"快照 + 当前值"打码。迁移前领取的运行没有快照，仍按当前值打码。
   - 回归：`backend/tests/test_p3_params_secrets.py`「test_log_mask_survives_secret_rotation_and_deletion」；`flows/13-secret-rotation`「密钥轮换后，旧运行日志里的旧值仍打码」（原 `test.fail` 已去掉）。

#### 未修（第三轮补测发现，只记录）

4. **developer 看不到"发布 / 回滚到此版本"按钮，但后端允许其发布**
   - 现象：版本页签的"发布 / 回滚到此版本"按 `project:write` 显示（maintainer 及以上），后端发布接口 `POST /projects/{id}/revisions/{rid}/publish` 只要求 `code:write`（developer 有）。developer 能上传版本却不能在界面发布，但直接调接口可以发布 / 回滚。
   - 复现：以 developer 登录打开项目工作台 → 版本页签，非当前版本行没有"发布 / 回滚"；用同一账号的 token 调发布接口返回 200。
   - 涉及：`frontend/src/components/project/ProjectRevisionsTab.vue`（`can('project:write')`）与 `backend/app/api/v1/project_revisions.py`（`@requires(Perm.CODE_WRITE)`）；需要产品决定以哪边为准。
   - 锁定：`role-visibility.spec`「developer：后端允许发布 / 回滚（code:write），界面应显示"发布 / 回滚"按钮」（`test.fail`；修复后去掉）。
5. **旧通道列表"服务器"列永远显示"未关联"**
   - 现象：已关联服务器的旧通道，列表里也显示"未关联"。
   - 复现：库里有一条带 `server_id` 的 node 记录，打开 /servers →「旧通道（弃用）」页签。
   - 涉及：`backend/app/api/v1/nodes.py` 的 `NodeResponse` 没有 `server_id` 字段，`frontend/src/components/servers/LegacyChannels.vue` 按 `row.server_id` 渲染该列。`servers-ui.spec` 未断言该列。
6. **编辑 SSH 旧通道时，"端口"只改 `port`，不改 `ssh_port`**
   - 现象：编辑对话框里改"端口"后接口里 `port` 变了，但地址列显示的 `ssh_host:ssh_port` 不变（实际 SSH 连接端口应也未变，未验证）。
   - 涉及：`LegacyChannels.vue` 的 `save`（只提交 `port` / `host`）与 `nodes.py` 的 `update_node`。`servers-ui.spec` 只断言接口 `port`。

#### 观察（非缺陷）

- 任务详情"指标"页签的"暂无结构化指标（运行未结束，或执行方式未上报 Crawlo 统计记录）"提示实际不可达：后端运行详情总会返回 `metrics`（没有统计记录时回退到"汇总列"），运行中的任务显示"数据来源：汇总列"。`tasks-ui.spec` 用 `page.route` 去掉 `metrics` 验证该分支。
