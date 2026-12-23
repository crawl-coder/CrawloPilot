# Changelog

本文件记录 CrawloPilot 的显著变更，格式遵循
[Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循
[语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### 变更：发布 / 回滚要求 project:write

- 发布 / 回滚接口由 `code:write` 改为 `project:write`（maintainer 及以上），与界面一致：发布直接改变线上运行的代码；上传 / 同步 / 发现仍只要 `code:write`。此前 developer 界面上看不到按钮，但可直接调接口发布。旧接口 `POST /spiders/{id}/upload` 在项目无当前版本时，只有调用者具备 `project:write` 才自动发布。
- 旧通道列表"服务器"列正确显示关联的服务器（`NodeResponse` 增加 `server_id`）；编辑 SSH 旧通道的端口时一并更新 `ssh_port`。

### 3.0.x：停止更快生效、分布式打散、模板建项目、预览命令

- **停止指令 1~2 秒内生效**：停止 / 强杀 / 暂停 / 恢复 / cluster 指令除随心跳（15 秒）下发外，也随 `runs/claim` 长轮询下发（协议 6.4，向后兼容）。claim 请求新增可选 `want_commands`、`seen_commands`，响应新增 `commands`（与心跳同一套、同一 id）；运行的 desired_state 变化时，提交后唤醒本进程内该服务器挂起中的长轮询，多 API 副本时由 `AGENT_CLAIM_POLL_INTERVAL_SECONDS`（默认 2 秒）的轮询兜底。Agent 槽位已满时仍以 `slots_free=0` 长轮询收指令，claim 与心跳收到同一指令只执行一次；旧 Agent / 旧控制面行为不变。实测停止请求到进程组结束约 0.2 秒（心跳间隔 15 秒）。
- **分布式 worker 打散**：服务器已持有某分布式运行的 worker 时，其余 worker 优先留给其他服务器；该运行连续 `DISTRIBUTED_SPREAD_WAIT_SECONDS`（新配置，默认 30，0 = 不打散）无其他服务器领取后才允许再领，只有一台服务器时也能领完。运行明确指定到某台服务器时不打散。
- **从模板创建项目**：新建项目对话框新增"从模板创建"（项目名、包名、示例爬虫名、起始 URL、自动发布）。控制面内置与 Crawlo 1.8 `crawlo startproject <name> minimal` 结构一致的最小项目模板（`backend/app/templates/crawlo_project/`），渲染后作为项目第 1 个版本（来源"模板"），只渲染与打包、不执行代码；接口 `POST /api/v1/projects/from-template`。
- **预览最终执行命令**：运行对话框新增"预览命令"，显示 Agent 将执行的 argv（`${RUN_DIR}` 等占位符原样）、四层合并后的 settings / 爬虫参数 / 环境变量与运行环境；密钥引用只显示 `secret:<名称>` 与是否可用，不解析真实值；分布式的 REDIS_URL 只显示集群连接引用。接口 `POST /api/v1/runs/preview`（权限同运行 `task:run`，不创建运行、不记审计）。
- **SQLAlchemy 2.0 写法**：`Query.get()` 全部改为 `Session.get()`，后端测试中的 `LegacyAPIWarning` 清零；pytest 把 `sqlalchemy.exc.LegacyAPIWarning` 设为错误，防止回退。
### 测试：按角色的按钮显隐与界面细节

- 端到端测试 129 → 250 个用例，覆盖矩阵已覆盖 69% → 84%（未覆盖 91 → 26，剩余项需旧执行器 / Docker / 大量数据等）。新增 `role-visibility.spec`：admin / owner / maintainer / developer / viewer 逐页断言写操作按钮的显示与隐藏，隐藏的操作直接调接口确认 403、跨团队 404，受限作用域 API Token 的"无权查看"提示；新增 projects / spiders / tasks / servers / admin 五个界面细节 spec（返回、刷新、对话框校验与取消、调度子表单、趋势图、实时跟随、旧通道、剪贴板复制等）。
- 已知缺陷（测试已锁定或记录）：developer 界面上看不到"发布 / 回滚"按钮，但发布接口只要求 `code:write`、可直接调用（`test.fail` 锁定）；旧通道列表"服务器"列恒为"未关联"；编辑 SSH 旧通道的端口不更新 `ssh_port`。

### 修复：密钥轮换后旧运行日志打码失效（安全）

- 日志以原始内容保存、读取时按密钥值打码；此前只按密钥的**当前值**打码，密钥轮换或删除后，历史运行日志里的旧值会以明文显示。现在 Agent 领取运行时，把 env 中 `secret:<name>` 解析出的值加密保存为运行的快照（`task_instance.secret_values_enc`，Fernet，迁移 `p5_secret_snapshot`），日志查询、下载、SSE 按"快照 + 当前值"打码；快照只增不减（重发或分布式多个 worker 领取期间轮换时新旧值都保留）。迁移前领取的运行没有快照，仍按当前值打码。

### 测试：端到端测试补全

- 端到端测试 82 → 129 个用例（48 个文件），新增覆盖矩阵 `frontend/e2e/COVERAGE.md`（33 个栏目、446 个功能点，已覆盖 69%，未覆盖项逐条写明原因）。新增分布式运行（worker 列表 / 降级 / 集群暂停恢复停止）、单机暂停恢复、钉钉 / 飞书加签校验与企微、邮件（mock SMTP）、开放注册（独立后端实例）、Git 型项目同步与自动同步（本地 HTTPS Git 服务器 + 自签证书）、SSH 管理通道表单与错误提示等用例；新增 7 条关联流程：Git 同步、分布式 → 死信 → 重投、回滚 → 调度、团队隔离、密钥轮换、服务器排空、告警静默。E2E 工作流增加每日定时运行（北京时间 03:30），保留手动触发。
- 修复：改密页"退出登录"现在会吊销服务端登录 token；Docker socket 探测不再写死开发者本机路径。

### 修复：多副本日志追加与事件循环阻塞

- Agent v1 日志追加改为以数据库为准的并发控制：事务内锁住 `run_worker` 行（MySQL `SELECT ... FOR UPDATE`，SQLite 库级写锁）、校验 offset、写文件，再用带条件的 UPDATE 推进 `log_bytes`，条件不成立时返回 409 `log_offset_mismatch`；写文件前按库中 offset 截掉"写成功、提交失败"的残留，重试最终一致。多个 API 副本同时处理同一运行的日志时不再重复或错位。去掉从不回收的每运行一把的进程内锁表，`LocalLogStore` 改为固定 64 把分段锁。
- 在 `async def` 里同步访问数据库、磁盘或子进程的接口改为普通 `def`（由 FastAPI 放进线程池），共 154 个，包括代码包上传（解压 / 打包 / 静态发现）、Git 同步、发现、文件树与内容、项目删除级联、Agent 安装 / 升级 / 诊断、日志下载、仪表盘统计等；删除任务、SSE 轮询与兜底审计写库改在线程池执行。重接口执行期间 `/livez` 与其他请求不再被阻塞。普通路由受 anyio 线程池并发上限（默认 40）约束。

### 前端：列表可读性

- 定时任务列表显示爬虫所属项目（不同项目可有同名爬虫）；"下次运行 / 上次运行 / 最近结果"合为一列，策略标签竖排，操作改为文字链接，1440 宽屏下表格不再横向滚动、"策略"列不再被固定的操作列遮住。
- 告警记录列表"首次 / 最近 / 恢复时间"合为一列，"最近时间"不再被固定的操作列遮住。

### 前端：侧边栏菜单精简

- 一级菜单由 14 项减为 8 项：任务管理、定时任务、死信管理归入"任务"子菜单；告警记录、告警规则、通知渠道归入"告警"子菜单；"系统管理"子菜单按权限显示（用户管理、安全审计、升级待办），团队 maintainer 也能看到其中有权限的条目。
- "操作审计"与"登录日志"合并为"安全审计"页（两个页签，登录日志仅 `platform:users` 可见）；`/login-logs` 跳转到 `/audit?tab=login`。
- 服务器列表路径由 `/nodes` 改为 `/servers`（旧路径跳转）；详情页高亮对应菜单，当前页面所在的子菜单自动展开。
- E2E 新增导航用例（菜单结构、高亮与展开、旧路径跳转），全量 82 个用例通过。

### 测试：前端端到端测试

- 新增 Playwright 端到端测试（`frontend/e2e`）：真实启动后端（SQLite）、前端、本机 Agent v1、Crawlo 演示站点与 mock webhook（可选专用 Redis），15 个栏目 spec 与 8 个关联流程（主流程、参数与密钥、失败与告警、团队与权限、版本发布与回滚、删除项目级联、API Token、服务器维护），共 79 个用例。`npm run e2e` 运行（需 `CRAWLO_TEST_PYTHON`、`CRAWLO_DEMO_SERVER`，见 `frontend/e2e/README.md`），不加入默认 CI，提供手动触发的 `e2e` workflow。`vite.config.js` 支持可选的 `VITE_PORT` / `VITE_PROXY_TARGET`。

### 修复（端到端测试发现）

- SQLite 下删除最新一条任务后，复用同一 ID 的新运行被 Agent 当作"已结束"忽略并最终判为失联：删除任务时一并删除运行事件、worker 记录与日志目录；Agent 遇到同 ID、领取时间不同的已结束运行时按新运行领取。
- 一次性调度在调度时区与浏览器时区不同时，保存的触发时间与预览不一致（提交改为按调度时区的无时区时间，编辑回显按调度时区换算）。
- 登录页提交前未做表单校验。
- 打开不存在或已删除的项目时显示两条英文报错与空白页签，改为"项目不存在或已删除"空状态。
- 版本事件的"从版本 / 到版本"显示版本 ID，改为与列表一致的 #序号。
- 团队页新建团队后自动选中新团队。
- 死信页的集群连接对话框创建成功后清空表单（此前保留原值，再点"创建"会重复创建）。
- 告警记录页的规则筛选分页拉取全部规则（此前最多 200 条）。
- 上传版本接口的返回不再用"代码上传成功"覆盖版本自己的 `message`。
- 后端 Agent 端到端测试（设置 `CRAWLO_TEST_PYTHON` 时运行）的脚本入口爬虫改为按存量数据写库，不再因 V3 拒绝新建脚本入口而失败。

### 修复：MySQL 上的迁移回滚与存量库 ENUM 扩充

- 迁移在 MySQL 上回滚失败（errno 1553，外键依赖的索引不能先删）：`p4_distributed` 先建新唯一键再删旧的（回滚反之）；`p1_runs` / `p1_accounts` / `p2_merge` / `p3_code` / `p4_alerts` 回滚时不再在 `drop_table` 前单独删索引，先删外键再删索引，复合索引删除前为外键列补回普通索引。
- `scripts/migrate.py` 对比存量库结构时比较 ENUM 取值（alembic 1.13 在 MySQL 上不比较 ENUM 取值，旧链缺值的 `task_instance.status` 等不会被扩充）。
- 以上问题此前在 CI 的 `migration-check-mysql` 中失败；本地 MySQL 8.0 上 `tests/test_migrations.py` 24 例与后端全量测试通过。

### 前端：代码质量与可维护性（无功能 / 接口变更）

- 引入 ESLint 9（flat config，`@eslint/js` + `eslint-plugin-vue` 推荐规则），新增 `npm run lint` / `lint:fix`；清理未使用的导入与变量、模板解析问题；代码预览在高亮失败时转义源码，避免经 `v-html` 注入。
- 引入 Vitest + @vue/test-utils + happy-dom，新增 `npm test`（64 个用例）：权限判断、分页拉全量、格式化、键值表格、`v-can`、轮询 composable、项目工作台与调度表单。
- 拆分大页面：项目工作台四个页签与上传、Git 同步抽为 `components/project/*`（`ProjectDetail.vue` 1410 → 237 行）；调度表单与触发记录抽为 `components/schedule/*`，爬虫表单的调度区复用同一套运行目标 / 参数子组件；爬虫设置页签、告警规则表单独立成组件。
- 新增 `usePolling`（页面不可见时暂停、恢复可见时立即刷新、执行中不重入、卸载自动清理），仪表盘、服务器详情、运行详情、运行列表、Git 同步作业统一使用。
- CI 前端 job 在构建前执行 lint 与单测，失败即阻断。

## [3.0.0rc1] - 2026-12-15

V3 重构的首个候选版本（P0–P5 与发版前补修）。发布说明见 [docs/releases/v3.0.0rc1.md](docs/releases/v3.0.0rc1.md)。

### V3 发版前补修（2026-12-15）

按重构计划逐条复核后补修（计划第 12 节）。迁移 `p5_fixes`（head）。升级须知见 [docs/releases/upgrade-v3-p5.md](docs/releases/upgrade-v3-p5.md) 第 7 节。

#### Security
- 修复只改项目 `git_url` / `source_type` 时不复核已绑定 Git 凭据、同步时不校验主机的问题：更新时按最终地址与调用者复核作用域与主机；同步时按凭据主机与作用域复核（团队凭据须属于项目团队，个人凭据所有者须仍是团队成员，空主机凭据仅管理员触发可用），不满足拒绝同步且不发送凭据。
- 旧 Agent 令牌只存 SHA-256（`node.agent_token_hash`），明文列清空（迁移 `p5_fixes`）；创建与轮换只返回一次明文。
- 单用户隔离的服务器不能设为全平台共享，界面提示"任务与 Agent 同权限运行"，Agent 如实上报 `capabilities.isolation`。

#### Fixed
- 删除项目级联：停用调度、取消排队中的运行、停止运行中的运行；已删除项目及其爬虫、调度、版本接口 404，拒绝为其创建运行。
- 调度占槽与 `schedule_fire(pending)` 同事务提交，触发进程中断后补记 created / failed，不再无痕丢失触发。
- 爬虫与调度的运行计数改为从运行表聚合（字段名不变），停止写入累加列。
- 项目同步与服务器作业改为写库排队，由 scheduler / all 进程领取执行，陈旧作业自动标为失败，服务器不再因残留作业卡死。
- 旧 Agent 协议与旧节点接口受 `LEGACY_EXECUTORS` 控制（关闭时 410）；旧通道探测与镜像清理不再写死 22 / 2375 端口，并随开关停用。
- 前端下拉框分页拉全量（超过 200 个项目 / 爬虫时不再截断）；移除无效的"使用最新代码"开关；旧通道"查看令牌"改为"轮换令牌"；删除 Vite `/ws` 代理。

#### Changed
- 爬虫 `entry_file` 只接受空或 `run.py`（V3 只支持 Crawlo 爬虫），存量脚本入口保持可运行。
- 告警 `queue_backlog` 读 Crawlo 1.8 统计键 `queue/backlog`；`dead_letter`、`runtime_alert` 暂不可用（不能新建）。
- 单机暂停保留并明确语义：暂停期间超时冻结、心跳上报 `paused_s`、`task_instance.paused_at`，超过 `RUN_PAUSE_MAX_SECONDS`（默认 24 小时）自动停止。
- 日志保留统一为 `RUN_LOG_RETENTION_DAYS`（覆盖旧 `_task_logs`），`TASK_LOG_RETENTION_DAYS` 弃用。
- `migrate.py --check` 输出存量项目拆分 / 合并 dry-run 与 `team_id` 为空资源清单（`--format table|json`）。
- `docs/v3-refactor-plan.md` 新增第 12 节"实施修订"：接受的调整、补修清单、移出 3.0 的事项、3.1 清理补充。

#### Removed
- 调度服务中不再使用的兼容外壳（`_build_trigger`、`_fire_schedule` 等）。

### V3 P5 治理与收尾（2026-12-15）

升级须知见 [docs/releases/upgrade-v3-p5.md](docs/releases/upgrade-v3-p5.md)。迁移 `p5_governance`（head 为 `p5_governance`）。

#### Added
- 每个接口用 `@requires(...)` 显式声明权限（`core/permissions.py`）；`tests/test_permission_coverage.py` 枚举全部 `/api` 路由，核对声明与依赖 / 源码中的权限检查一致。
- 「升级待办」`GET /api/v1/governance/todos` 与前端页面：被暂停的调度、未装 Agent v1 的服务器 / 旧节点、host 为空的 Git 凭据、未绑定渠道的告警规则、没有当前版本的项目、需改密 / 弱口令用户计数。
- 调度自动暂停：旧执行器关闭时，调度进程启动时与每 `SCHEDULE_AGENT_CHECK_INTERVAL_SECONDS`（默认 600）秒停用目标没有 Agent v1 的调度，记录 `paused_reason` / `paused_at`、`schedule_fire(paused_no_agent)` 与系统审计；目标仍不可用时重新启用返回 409。
- 仪表盘重做：`GET /monitoring/dashboard?team_id=&range=24h|7d|30d` 按团队可见范围统计运行汇总、成功率、条目数、平均 / P95 时长、降级成功、按小时 / 按天趋势、失败最多的爬虫、长时间未成功的爬虫、服务器 / 调度 / 告警概况与最近运行；前端 SVG 趋势图与 60 秒自动刷新。
- 用户管理页「全部 API Token」；团队页页签（成员、资源概览、密钥、Git 凭据、告警渠道）。
- 备份恢复：备份目录 + `manifest.txt`（迁移版本、文件 SHA-256、密钥指纹）；恢复前校验清单与密钥指纹，恢复后 `migrate.py --check`；SQLite 演练 `backend/scripts/backup_restore_drill.py`；`docs/guides/backup-restore.md`。
- `task_instance.created_at` 索引。

#### Changed
- 旧执行器默认关闭（`LEGACY_EXECUTORS=false`）：node 目标的运行、新建旧节点、调度改用旧节点返回 400；本地执行不受影响。
- 平台级判断由 `is_superuser` 收窄为 `platform:*` 权限码；平台管理员的 API Token 遵守作用域。
- 仪表盘接口删除 V2 遗留字段，按团队可见范围统计。
- 告警规则 / 记录、通知渠道、集群连接的写按钮按资源所属团队判断权限。
- 前端 Element Plus 样式按需加载，vue / axios 拆为独立 vendor chunk（首屏 gzip 约 149KB → 112KB）。

#### Fixed
- 审计覆盖测试在 FastAPI 0.16x 下只枚举到 4 个路由（`app.routes` 不再展开子路由），实际未检查任何业务写接口；改为展开全部路由并断言路由数。

#### Removed
- 前端未使用的组件、接口封装与全局样式（`StatCard`、旧任务执行 / 在线编辑 / Git 写操作相关 API 函数等）。

### V3 P4 调度、告警、分布式与运行环境（2026-12-15）

升级须知见 [docs/releases/upgrade-v3-p4.md](docs/releases/upgrade-v3-p4.md)。迁移 `p4_schedule`、`p4_alerts`、`p4_distributed`、`p4_runtime`（head 为 `p4_runtime`）。

#### Added
- **调度引擎重做**：`schedule.next_fire_at`（UTC）为唯一事实来源，调度进程每 5 秒查询到期并用条件更新占槽，同一事务内推进下一次触发、创建运行、写 `schedule_fire`；移除 APScheduler 内存 job 与选主锁。新增重叠策略（skip / queue / allow）、错过补偿（skip / run_once，含 `misfire_grace_seconds`）、间隔锚点 `anchor_at`、版本策略 `revision_policy`；`GET /schedules/{id}/fires` 触发记录分页、`POST /schedules/{id}/preview`；爬虫级自动重试（`retry_policy`，默认关闭，线性退避，按条件重试，唯一键防重）。
- **告警引擎重做**：调度进程消费 `event_outbox` 并周期扫描 `schedule_fire`、长时间未成功爬虫、离线服务器；14 种规则类型与团队 / 项目 / 爬虫 / 服务器标签作用域，参数在 `config`；记录按规则 + 对象指纹去重并有 `firing` / `resolved` 状态、命中次数、冷却、静默、服务器维护自动静默、可选恢复通知。通知渠道：钉钉 / 飞书（加签）、企微、邮件 SMTP、通用 webhook（HMAC），配置加密脱敏、规则绑定渠道、测试发送、`alert_outbox` 失败指数退避重试；删除旧的进程内订阅与全局 `ALERT_WEBHOOK_URL`。
- **分布式运行**：集群连接（团队级 / 平台级，Redis 地址加密）；`POST /runs`、调度与重试支持 `mode=distributed` 与 `worker_count`，一次运行 N 个 `run_worker`（`w0..w{N-1}`），Agent 按 worker 领取与上报；状态聚合（全部成功→成功，部分失败→成功且 `degraded=true`，全失败 / 超时 / 丢失对应失败态）；暂停 / 恢复 / 停止通过 `cluster` 指令执行 `crawlo cluster pause|resume|shutdown`。
- **死信管理**：`/api/v1/dead-letter/*` 按集群连接、项目、爬虫列出 Redis Stream 死信、分页消息、重投（与 `crawlo dead-letter retry` 一致）、丢弃；前端「死信管理」页、集群连接管理、运行详情 worker 列表与集群控制、调度模式与 worker 数。
- **运行环境**：项目 / 爬虫 `runtime`（venv / docker、Python 版本、extras、允许列表内 Crawlo 版本覆盖）与能力匹配；Agent v1 Docker 运行时（官方 runner 镜像与依赖层 `crawlopilot/env:<env_key>` 缓存、代码只读挂载 `/app`、`/work` 工作目录、`--env-file`、`docker logs` 采集与脱敏、按标签重启接管、容器清理与镜像 LRU）；venv 支持 extras 并纳入环境缓存键；`docker/runner/` 镜像源。新增配置 `CRAWLO_DEFAULT_VERSION`、`CRAWLO_ALLOWED_VERSIONS`、`DOCKER_RUNNER_IMAGE_PREFIX` 等。
- **断点续爬**：爬虫 `checkpoint_enabled` 开启后注入 Crawlo `CHECKPOINT_*` 配置与固定检查点目录；`POST /runs/{id}/stop`（`keep_checkpoint=true`，发 SIGINT）与 `POST /runs/{id}/resume`（固定同服务器、同版本，不带 `--fresh`）；`has_checkpoint` 字段。
- Agent 协议 v1 可选扩展（`worker_id`、`cluster` 指令、`runtime.extras`、`spec.checkpoint`、`stop.signal` 等），旧 Agent 忽略未知字段。

#### Changed
- 运行详情 / 列表新增 `runtime`、`has_checkpoint`、`checkpoint_enabled`、`resume_from_run_id`、`degraded`、`workers` 等字段。
- 告警规则与记录列表改为 `{total, items}` 分页；规则与记录按团队隔离，告警渠道必须绑定到规则。
- 调度触发后先推进 `next_fire_at`（重叠跳过 / 失败也消费当前槽位）；`run-now` 返回 `run_id`，失败返回原因。
- 分布式 + Docker、分布式 + 断点续爬在 P4 不支持（创建时拒绝）。

#### Removed
- 旧进程内告警订阅、`services/alert_service.py` 与 `ALERT_WEBHOOK_URL`；APScheduler 内存调度 job 与调度选主锁。

### V3 P3 项目与代码（2026-12-15）

升级须知见 [docs/releases/upgrade-v3-p3.md](docs/releases/upgrade-v3-p3.md)。含迁移 `p3_code`、`p3_params`（head 为 `p3_params`）。

#### Added
- **项目代码源与版本**：项目带 `source_type`（git / upload）、`git_url`、`git_ref`、`git_credential_id`、`subdir`、`auto_sync`、`current_revision_id`、`default_settings`、`default_env`；`code_revision` 按项目编号且内容不可变（唯一 `(project_id, digest)` / `(project_id, seq)`，带 `spiders` 发现结果、`check_result`、`git_commit`、`message`、`requirements_digest`、`crawlo_version`）；新表 `revision_event`、`project_job`。
- Git 裸镜像同步（`POST /projects/{id}/sync` 后台作业；`fetch → ref 解析为 commit → git archive → 规范化确定性代码包`；凭据临时文件用完即清；`auto_sync` 定时检查）；上传即版本（`POST /projects/{id}/revisions`，必须含 `crawlo.cfg`，100 MB 流式上限，安全解压）。
- 发布与回滚（`POST /projects/{id}/revisions/{rid}/publish`，写 `revision_event`）、按版本只读浏览（`tree` / `content`，路径安全校验、单文件 ≤ 1 MB）、AST 静态爬虫发现（不执行用户代码；`POST /projects/{id}/discover`；版本中消失的爬虫标 `missing` 并禁用其调度）。
- **运行参数四层合并**（项目默认 → 爬虫默认 → 调度 → 单次运行，按 key 覆盖，某层值为 `null` 删除该键），最终快照写入运行记录；爬虫 `default_args` / `default_settings` / `default_env` / `timeout_seconds` / `retry_policy`；项目 `default_settings` / `default_env`；调度参数迁到独立列 `spider_args` / `settings` / `env`。
- **密钥 `secret`**（团队级 / 项目级，Fernet 加密、只写不读）与 `/api/v1/secrets` 接口；env 用 `secret:<name>` 引用，Agent v1 领取任务时解析注入，不落库明文；日志分页 / 下载 / SSE 输出时按值掩码为 `******`（原始日志与 offset 不变）；运行详情 env 中密钥引用与敏感键显示 `******`。
- **Git 凭据单表**：`scope`（personal / team / platform）、`owner_user_id`、`team_id`、`host`；个人凭据与爬虫内联凭据迁入表中；引用与使用时校验作用域与主机；`/auth/me/git-credentials` 读写个人凭据行。
- 前端：项目工作台（只读代码浏览、版本发布 / 回滚 / 同步 / 上传、发现的爬虫、设置含默认参数与密钥）、爬虫页瘦身（去除在线编辑与 Git 写操作，缺失 / 禁用提示）、密钥管理组件、Git 凭据按作用域与主机管理、运行与调度表单的参数键值表格与目标选择。

#### Changed
- 运行固定使用项目当前版本（无当前版本时兼容 P1/P2 按爬虫版本），发布新版本不影响旧版本上运行的任务。
- 爬虫创建改为项目下登记爬虫名；旧 `POST /spiders/{id}/upload`、`/clone` 转调项目版本；只读文件与 Git 状态接口保留。
- 日志掩码、密钥引用只对 Agent v1 生效；旧执行器只收到引用字面量。
- 修复：合并后项目引用 Git 凭据时同样校验作用域与主机；`project.default_settings` / `default_env` 由 `p3_code` 管理，回滚到 `p3_code` 时不再删除这两列。

#### Removed
- 在线编辑接口（`POST /spiders/{id}/files/content`、`/files/create`、`DELETE /spiders/{id}/files`）与 Git 写接口（提交 / 推送 / 拉取 / 切换分支）；`project_version` 与 `environment_config` 两张表（迁移 `p3_code`）；前端编辑器和 Git 写操作面板。

### V3 P2 执行面（2026-12-15）

升级须知见 [docs/releases/upgrade-v3-p2.md](docs/releases/upgrade-v3-p2.md)。P2 含数据库迁移（head `p2_merge`）。

#### Added
- **Agent 协议 v1**（`docs/designs/agent-protocol-v1.md`，`/api/agent/v1`）：注册令牌换节点令牌（`cpe_` / `cpn_`，只存哈希，可轮换）、hello / 心跳（能力、资源、槽位、本机运行对账、指令下发与确认、排空）、长轮询领取（等待不占数据库连接，原子领取，响应丢失重发同一尝试）、按内容摘要下载代码包（Range / ETag）、事件去重、日志按字节 offset 幂等追加、发布包下载、版本门槛（版本过低时心跳不拒绝，只标不兼容与提示升级）。
- **新版 Agent v1**（`agent/crawlo_agent_v1.py`，单文件纯标准库，Python ≥ 3.10）：令牌存 0600 文件、代码包校验解压后 tar 流摘要与安全解包、按环境键缓存的共享只读 venv（约束文件钉住 crawlo 版本）、进程组运行与文件日志、本地超时、停止 / 暂停指令、事件落盘重发、日志按 offset 续传、守护进程重启接管、缓存回收；`agent/crawlo-agent.service` 示例。
- **统一运行入口** `POST /api/v1/runs`（目标：服务器 / 标签 / 任意 / 旧节点；结构化 `settings`、`spider_args`、`env`、超时、资源），`GET /api/v1/runs`（分页与筛选）与 `GET /api/v1/runs/{id}`（指标、对比、时间线）；原入口、调度与重试统一经同一服务。
- **服务器管理**：`admin_state`（active / draining / maintenance / disabled，停用吊销令牌）、槽位、标签、团队；SSH 管理通道（不回显密文）；Agent v1 一键安装 / 升级 / 诊断改为后台作业，另提供一行安装命令；`POST /servers/{id}/enroll-token`。
- **日志与实时推送**：`LogStore`（新路径 `logs/{yyyymm}/run_{id}/{worker}.log`，单运行上限，终态 gzip 透明读取，保留期）；日志分页、级别与关键词过滤、多 worker 合并视图、流式下载；实时推送由 WebSocket 改为 SSE（`GET /api/v1/runs/{id}/events`）。
- **指标**：运行详情 `metrics` 分组（Crawlo 1.8 统计记录：结果、请求、状态码、下载异常、去重过滤、队列、爬虫异常、健康度分位值、入库）、与上次成功运行的对比、时间线；`GET /api/v1/spiders/{id}/runs/trend`。
- **进程拆分**：`PROCESS_ROLE`（`all` 默认 / `api` / `scheduler`），调度进程入口 `python -m app.worker`；调度定义每 15 秒从数据库增量同步；`GET /livez`、`GET /readyz`。
- **本机 Agent**：`scripts/setup_local_agent.py`、`agent/Dockerfile`、compose `scheduler` 与 `local-agent`（profile）服务；`LOCAL_EXECUTION_MODE`（默认 `agent`，有在线本机服务器时本地运行交由本机 Agent，否则回退旧执行器并提示）。
- 前端：服务器列表与详情、运行对话框（目标、键值表格、超时）、任务列表与详情改造（指标、对比、日志实时跟随、按权限隐藏按钮）、爬虫趋势小图。

#### Changed
- 迁移 `p2_servers`、`p2_merge`：服务器 Agent 字段、管理通道表、事件表；节点按主机归并为服务器，SSH 凭据迁为管理通道，旧 Agent 与 Docker 节点只做标记（旧令牌不迁移，旧 Agent 继续走旧接口直至升级）；只回填终态运行的 `server_id`。
- 运行回收：v1 运行按服务器心跳判定——服务器 60 秒无心跳标离线并写告警事件，离线超过 30 分钟才判其上任务失联；Agent 连续两次心跳未上报判失联，Agent 上报而控制面不认的下发清理。
- 成败判定：退出码为 0 且 Crawlo 结束原因属于正常结束（finished、closespider_*）才算成功。
- 修复：健康检查与心跳不再覆盖维护 / 排空（N3）；删除服务器 / 节点检查活跃运行并保留名称快照（N6）；批量部署不再阻塞事件循环（N7）；重新部署会重启服务（N8）；后端镜像补上 Agent v1 文件。
- 删除 WebSocket 通道（`websocket.py`、`log_broadcaster.py`、前端 `websocket.js`）。

### V3 P1 基座（2026-12-15）

升级须知见 [docs/releases/upgrade-v3-p1.md](docs/releases/upgrade-v3-p1.md)。**所有用户需重新登录；数据库需经 `migrate` 服务切换到新迁移基线。**

#### Changed
- **迁移基线重建**：alembic 迁移链改为单一 head（基线 `v3_baseline`），MySQL 与 SQLite 均可从空库升级；旧链归档到 `backend/alembic/versions_legacy/`。`scripts/migrate.py` 识别停在旧链上的库，只补齐能安全补齐的差异后切换到新基线，有无法自动处理的差异时打印清单、不改库并以 1 退出（`--check` 只看计划）。启动不再 `create_all`。CI 增加迁移检查（含 MySQL 8）。
- **运行模型**：`task_instance` 原地演进为 run（模型别名 `Run`），新增归属、来源（trigger / attempt / retry_of_run_id / scheduled_for）、代码版本、运行参数、期望状态、结束原因、统计列；新表 `run_worker`、`schedule_fire`、`event_outbox`、`code_revision`。状态写入统一经 `run_state.transition`（终态不可覆盖、写事件表）；新增"停止中""失联"状态。
- **回收**：心跳超期判失联、排队超时判失败、停止宽限期收敛，多实例单活；删除 Redis 心跳分支与"只在启动时对账一次"；并发守卫改为数据库原子操作。
- **代码版本**：每次派发前确定性打包代码并钉住版本，本地 / SSH / Docker 从代码包解出的工作目录运行，Agent 按真实内容摘要下载；重试沿用原版本（`use_latest_code=true` 时用最新代码）；代码包按引用计数与保留天数回收。
- **权限**：权限码与团队角色（viewer / developer / maintainer / owner）写在代码里，统一鉴权入口；项目、爬虫、代码、任务、调度、审计、用户、团队全部按权限码鉴权；节点、服务器、告警、共享凭据仍限平台管理员（`platform:*`）。移除 P0 的"默认团队"过渡规则。

#### Added
- 认证：JWT 带 `token_version`，改密 / 登出 / 禁用 / 重置密码立即吊销；登出、自助改密、修改资料接口；连续 5 次失败锁定 15 分钟；首次登录与被重置后强制改密；`TRUSTED_PROXIES`；开放注册产出"待审批"账号，由管理员审批。
- API Token（`cpt_<prefix>_<secret>`，只存哈希，可限定团队与作用域，内置 `metrics:read` 供 Prometheus 使用）；REST、WebSocket、`/metrics` 共用同一认证入口。
- 团队管理：团队增改与归档、成员管理（至少保留一个 owner）；前端顶栏团队切换、团队页、改密页、API Token 卡片、权限指令 `v-can`。
- 审计：每个写接口声明点分动作（CI 检查），业务内显式记录并脱敏 changes；拒绝记 denied；记录操作者类型、token、团队、结果、request_id；审计查询分页与多条件筛选，maintainer 只看本团队。

### V3 P0 止血版（2026-12-15）

V3 重构的第一阶段，计划见 [docs/v3-refactor-plan.md](docs/v3-refactor-plan.md)，升级须知见
[docs/releases/upgrade-v3-p0.md](docs/releases/upgrade-v3-p0.md)。**升级前务必阅读升级须知**：
密钥、compose、Agent 回连端口、本地执行开关都有不兼容变化。

#### Security
- 资源按团队归属校验：普通用户只能访问所属团队的项目及其爬虫、任务、调度、文件、Git、日志，越权一律 404；WebSocket 连接时校验用户状态与任务归属；审计日志仅管理员可读。（过渡：未加入任何团队的用户视为默认团队成员，P1 团队管理上线后移除）
- 代码包安全解压：拒绝链接、设备、FIFO、绝对路径与 `..`，限制解压大小与文件数，跳过 `.git`；上传流式读取，100 MB 上限。
- 文件接口改用 realpath + commonpath 判断，禁止 `.git`、符号链接、空路径与根目录；不再回退到相邻爬虫目录。
- Git：远程地址只允许 https / ssh / `user@host:path`，命令中 URL 前加 `--`，禁用仓库 hooks 与 fsmonitor，只允许 https/ssh 传输，错误回显脱敏。
- 节点接口不再返回 Agent 令牌（仅创建时返回一次，新增令牌轮换接口）；Agent 任务接口校验任务属于本节点；令牌常量时间比较。
- 响应脱敏：爬虫不再返回 Git 凭据，用户列表不再返回密码哈希与个人凭据，告警 Webhook 对非管理员脱敏；共享 Git 凭据仅管理员可引用。
- 本地执行器默认关闭（`LOCAL_EXECUTOR_ENABLED`），开启后仅管理员可用；子进程环境变量改为白名单，不再继承控制面密钥。
- 账号：重置密码改用请求体（query 方式弃用）；密码 8 位以上、72 字节以内；管理员不能停用自己或移除自己的管理员角色，系统至少保留一个启用的管理员；停用用户登录返回 403；未知用户名的登录失败只记录截断值；`/health` 不再暴露密钥告警与数据库错误（详情见管理员接口 `/monitoring/health/detail`）。
- 启动校验：拒绝示例密钥、长度不足 32 或两把密钥相同，DEBUG 模式不再放宽；初始管理员口令取 `INITIAL_ADMIN_PASSWORD` 或随机生成，不再是 admin123。
- 依赖升级：fastapi 0.168 / starlette 1.x、python-multipart 0.0.34、cryptography 51；PyJWT 替换 python-jose（并修正 token 实际有效期多出 8 小时的问题）；基础镜像 Python 3.12；前端 `npm audit` 生产依赖 0 漏洞。

#### Fixed
- 运行命令统一为 `python -m crawlo.cli run <spider>`（入口为空或 run.py），工作目录自动定位到 `crawlo.cfg` 所在目录：修复 Crawlo 1.8 项目"成功、0 条数据"；移除 SSH 中不存在的 crawlo 模块探测。
- 读取运行中任务的日志不再阻塞整个服务；日志过滤先过滤后截取，大文件从尾部读取。
- 任务超时可配置并真正下发到本地 / SSH / Docker / Agent（请求 → 爬虫配置 → `DEFAULT_TASK_TIMEOUT_SECONDS`，0 不限）；调度的超时字段生效。
- 指标解析合并为一份：errors 按 Crawlo 日志 ERROR 行统计，统计取最终值；Crawlo 关闭原因为 error 时判为失败（即使退出码为 0）。
- 停止任务找不到进程时不再误标为已取消；排队中的 Agent 任务可直接取消；暂停中的任务可停止。
- 间隔调度以创建时间为锚点（重启不再重置）；立即执行失败时返回原因；编辑调度可清空节点。
- 告警事件名与规则类型对齐，任务失败 / 超时规则可触发，任务类规则按爬虫冷却；告警引擎在启动对账前注册。
- Agent：无输出时停止指令也能及时生效；依赖安装失败直接判失败；无任务时按轮询间隔休眠；日志增量上报不再重复；本地判超时。
- 节点连接测试失败时误报成功；仪表盘不再读取死表。
- 前端：WebSocket 有界重连，任务终态 / 鉴权失败 / 离开页面后不再重连；远程任务继续轮询日志；401 区分"密码错误"与"登录过期"；统一错误提示（不再重复弹出）。

#### Changed
- docker-compose：必填密钥（`:?`）、移除 MySQL/Redis 宿主机端口映射、Redis 改为可选 profile 并启用密码、不再挂载源码、uploads 命名卷、新增一次性 migrate 服务、健康检查不依赖 curl；后端 18000 不再对外暴露，统一经 nginx 8080。
- 后端镜像非 root 运行；nginx 上传上限 120m、代理 `/ws`、`/api` 关闭缓冲与长超时、安全响应头。
- `.env.example` 密钥留空、`DEBUG=false`、移除 MinIO；`start-dev.sh` 的 `--local` 改为 SQLite 模式、不再吞错、不再按端口强杀进程。
- 备份脚本同时备份 uploads 并输出凭据加密密钥指纹（不再复制 `.env`）。
- 前端 Element Plus 与 highlight.js 按需引入（入口包 1060 KB → 270 KB）；构建需要 Node ≥ 20.19。
- 分布式运行暂不可用（返回 501），V3 重做。
- 新增进程内测试框架 `backend/tests/`（SQLite + TestClient，276 例），CI 运行。

#### Removed
- 部署模块（`/deploy/*`）、项目文件接口（`/projects/{id}/files*`）、项目版本接口（`/projects/{id}/versions`）、`log_collector`、`spider-runner/` 与 `docker/spider-runner/`、`docker/mysql/init.sql`；MinIO 配置；未使用的 python-jose、passlib、minio、boto3 与前端 echarts、monaco 依赖。
- `examples/ofweek_standalone`（含真实凭据，见升级须知），新增最小 Crawlo 1.8 示例 `examples/hello_crawlo`。

### Added

- **任务对账模块 `task_reconciler.py`（V2 计划 A1/A2/A3）**：`lifespan` 启动时扫描遗留
  PENDING/RUNNING 任务，按 deploy_mode 分发探活（local PID / docker 容器 / ssh 远程 PID /
  agent 超龄）；超龄 24h（`TASK_STALE_HOURS` 可配）兜底标记 FAILED；调度守卫排除僵尸，
  防止类似 F1 的任务永久阻断调度触发
- **密钥配置体检（A4）**：`config.validate_secrets()` 开发模式发 WARNING 不阻断启动，
  `/health` 新增 `warnings` 字段展示当前密钥配置缺陷（JWT/凭据共用 + 两者均未独立设置）
- **Agent venv 模板缓存（A6）**：`~/.crawlo-agent/template_venv/` 预装 crawlo，
  任务 venv 直接复制（~0.5s vs 原来 30s+）；安装阶段（venv/crawlo/requirements）
  每步检查 `stop_requested`，停止 ≤5s 内生效；Agent 版本 0.1.0 → 0.2.0
- **代码分发排除 .git + 摘要缓存（A6.1/A6.2）**：Agent `/code` 和 SSH 分发打包时
  排除 `.git/__pycache__/.DS_Store`；控制面 `_code_digest()` 计算文件清单 sha256 摘要，
  Agent 本地 `~/.crawlo-agent/code-cache/{digest}/` 命中则跳过下载；旧 agent 无
  `code_digest` 字段兼容不变
- **Agent 版本握手（A7）**：Node model 新增 `protocol_version` 列（alembic 迁移
  a7b8c9d0e1f2，幂等）；Agent register 上报 `protocol_version`；NodeResponse 新增
  `agent_compatible`（protocol_version ≥ REQUIRED=1 → True，否则 False）；
  旧版 agent（NULL/0）→ 不兼容，前端可标黄提示重新部署
- **执行模式使用指南 `docs/guides/execution-modes.md`**：本地/SSH/Docker/Agent 四种模式
  的前置条件、接入步骤、验证方法与排错速查表（含代码分发机制说明与 API 最小示例）；
  `modules/05-nodes.md` §4 操作流程收敛为指针，消除双处维护
- **Agent 模式端到端回归测试 `tests/agent_flow_test.py`**（A5）：真实拉起
  `agent/crawlo_agent.py` 子进程直连本地控制面，26 项断言覆盖 register/heartbeat/
  领任务/下载代码/执行/日志上报/终态回报/停止指令全部端点，并固化 F5（协议一致性）
  /F6（无自我续命）两条回归线
- Agent 新增测试逃生阀：`CRAWLO_AGENT_SKIP_CRAWLO_INSTALL=1` 跳过每任务 crawlo 安装
- V2 下一阶段开发任务计划：`docs/v2-development-plan.md`（Wave A–E 排期 + F1–F7 实证）
- 新增 `tests/v1_walkthrough.py`：V1 主链路 API 走查脚本（25 项，含指标解析、
  停止/重试、调度 run-now/历史），作为常规回归资产

### Fixed

- **Agent 模式回报断裂**（实测发现）：`/nodes/agent/tasks/{id}/logs` 与 `/report` 的
  body schema 仍要求必填 `token`，与已 Bearer 化的 agent 脚本不匹配，导致全新部署的
  Agent 任务日志上报与终态回报全部 422、任务永久卡 running；移除两个 schema 中的
  `token` 字段（鉴权仅走 header，旧版 agent 多传的 token 字段默认忽略，双向兼容）
- **Agent 节点永不离线**：轻量健康检查在判定 online 后回写 `last_heartbeat = now`，
  形成"自我续命"——死掉的 Agent 永远无法离线、调度仍会选中该节点；改为心跳只由
  Agent 真实上报，健康检查仅依据其新鲜度判定状态
- `tests/full_flow_test.py` 爬虫文件保存断言改为 body 传输（对齐 cf97469 的接口变更，
  消除联调 40/41 假失败）

### Changed

- crawlo 升级到 1.7.3（与 PyPI 最新一致）：Docker 基础镜像
  `crawlopilot/base:1.7.3` 随任务构建自动生成/复用

### Removed

- 移除 Celery 死代码：`app/workers/` 任务模块（无任何活跃调用方）、
  `CELERY_*` 配置项、Prometheus Celery 指标；部署 / 回滚 / 重试改为
  FastAPI BackgroundTasks 直调 `DeployService`
- 移除 Redis 依赖：`/health` 与监控探针、登录限流死代码（原已注释停用）、
  `REDIS_*` 配置项、Compose redis 服务与 `docker/redis/` 配置；
  平台运行时外部依赖收敛为仅 MySQL

### Security

- 节点 SSH 凭据（`ssh_pwd` / `ssh_key`）改为 Fernet 加密落库：
  写入经 `encrypt_if_plain`、读取经 `decrypt_or_plain`（兼容存量明文），
  与 Git 凭据加密同源；`migrate_node_credentials.py` 幂等迁移存量数据

## [1.0.0] - 2026-08-07

首次正式发布：爬虫部署管理平台 V1 全链路打通。

### Added

- 用户认证与权限：JWT + RBAC（用户 / 角色 / 团队 / 权限码），用户管理 admin 鉴权
- 项目管理：项目 CRUD、版本管理、代码文件上传与在线编辑
- 爬虫管理：爬虫 CRUD、代码文件树与 Monaco 编辑器、运行与停止
- 代码来源：Git 仓库克隆（保留完整 `.git`）、ZIP/TAR 上传、空模板
- Git 工作流：提交 / 推送 / 拉取 / 切换分支，凭据单次注入不落盘
- Git 凭据体系：个人凭据（Fernet 加密）与团队机器人凭据池
- 任务执行：本地进程 / SSH 远程 / Docker 直连 / Agent 节点四种执行模式
- Server 实体：真实服务器管理，下辖 SSH / Docker / Agent 三种执行通道
- 任务全生命周期：状态机、实时日志（WebSocket）、暂停 / 恢复 / 停止 / 重试 / 删除
- 运行统计：解析爬虫指标（pages / items / errors）回写运行记录
- 定时调度：进程内 APScheduler，cron / interval / once 三种触发，
  并发守卫、触发幂等、启停 / 立即执行 / 预览 / 历史
- 仪表盘：项目 / 爬虫 / 任务 / 节点概览
- CI/CD：GitHub Actions（测试 / 代码质量 / 安全扫描 / Docker 构建）

### Fixed

- 修复依赖冲突：`aiohttp` / `httpx` 与 crawlo 1.7.2 要求冲突，放宽版本并补充缺失依赖
- 升级被 GitHub 下架的过时 Actions（upload-artifact v3 → v4 等）
- 修复 docker-build 使用 secrets 的方式（映射到 job 级 env 判断）
- `/users` 管理接口补全 admin 鉴权
- 修复 uvicorn 双监听问题

### Security

- 爬虫内联 Git 凭据改为 Fernet 加密落库（兼容存量明文）
- 全库测试脚本明文凭据脱敏
