# Changelog

本文件记录 CrawloPilot 的显著变更，格式遵循
[Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循
[语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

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
