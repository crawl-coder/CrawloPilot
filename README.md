# 🕷️ CrawloPilot

> [Crawlo](https://github.com/crawl-coder/Crawlo) 爬虫框架的部署管理平台：项目版本化发布，Agent 在你的服务器上执行，调度、告警、分布式与日志一站式管理。

![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python](https://img.shields.io/badge/Python-3.12-blue.svg)
![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688.svg)
![Vue 3](https://img.shields.io/badge/Frontend-Vue3-4FC08D.svg)
![Crawlo](https://img.shields.io/badge/Crawlo-1.8-purple.svg)

> **当前版本：3.0.0rc1（候选版）**。V3 是一次大版本重构，从 V2 升级前请先阅读 [升级](#-从-v2-升级)；
> rc1 中尚未在真实环境验证的部分见 [发布说明](docs/releases/v3.0.0rc1.md)。

## 目录

- [特性](#-特性)
- [架构](#-架构)
- [生产部署（Docker Compose）](#-生产部署docker-compose)
- [上手：从服务器到第一次运行](#-上手从服务器到第一次运行)
- [本地开发](#-本地开发)
- [关键配置](#-关键配置)
- [从 V2 升级](#-从-v2-升级)
- [备份与恢复](#-备份与恢复)
- [测试](#-测试)
- [文档导航](#-文档导航)
- [项目结构](#-项目结构)

## ✨ 特性

- **项目与版本**：一个项目就是一个 Crawlo 项目（Git 仓库或上传的压缩包）。每次同步或上传生成一个不可变的版本，发布即切换当前版本，回滚即指回旧版本；运行钉住版本，发布不影响正在跑的任务。爬虫从版本中自动发现，代码可按版本只读浏览。
- **执行**：服务器上安装 Agent，Agent 主动连接平台领取任务（服务器无需公网 IP、无需开放端口），支持 venv 与 Docker 两种运行环境、依赖缓存、Crawlo 版本钉住、超时、停止 / 暂停、失联判定。
- **运行参数与密钥**：项目 → 爬虫 → 调度 → 单次运行四层参数合并；环境变量可写 `secret:<名称>` 引用密钥，密钥只在任务领取时注入，日志输出时自动打码。
- **调度**：cron / 间隔 / 一次性，时区、重叠策略、错过补偿、触发记录、按爬虫配置的自动重试。
- **分布式**：一次运行多个 worker（Crawlo 分布式模式），集群暂停 / 恢复 / 停止，死信查看与重投。
- **断点续爬**：按爬虫开启，"停止并保留断点"后可在同一台服务器从断点继续。
- **观测**：日志实时推送（SSE）、检索与下载，Crawlo 统计指标与历史对比，按团队与时间范围的仪表盘。
- **告警**：运行失败 / 超时 / 失联、连续失败、0 条数据、数据量下降、错误率、时长异常、长时间未成功、调度未触发、服务器离线等规则；钉钉、飞书、企业微信、邮件、Webhook 渠道；去重、恢复通知、静默。
- **团队与权限**：资源归属团队，viewer / developer / maintainer / owner 四档角色，每个接口按权限码鉴权；API Token（可限定作用域）、审计日志、登录保护。

## 🏗️ 架构

```mermaid
flowchart LR
    UI["Web UI<br/>Vue3 + nginx"] --> API["api<br/>HTTP API（可多副本）"]
    API --> DB[(MySQL)]
    SCH["scheduler<br/>调度 / 回收 / 告警 / 作业"] --> DB
    API --> VOL["uploads 卷<br/>代码包 · Git 镜像 · 日志"]
    subgraph 你的服务器
        AG["Agent v1<br/>venv / Docker 运行 Crawlo"]
    end
    AG -- "HTTPS 长轮询：领取任务、上报事件与日志" --> API
    AG -. 分布式模式 .-> R[(Redis)]
```

- **api**：无状态 HTTP 服务；**scheduler**：调度触发、自动重试、心跳超时回收、告警评估与通知、项目同步与 Agent 安装作业；**migrate**：一次性迁移与初始化。
- **Agent v1** 是唯一的执行通道，协议见 [docs/designs/agent-protocol-v1.md](docs/designs/agent-protocol-v1.md)。控制面机器上也可以运行一个本机 Agent。
- 平台只运行 Crawlo 项目：统一执行 `crawlo run <爬虫名>`，成败与统计读 Crawlo 的统计记录，分布式控制交给 `crawlo cluster`。
- Redis 只在使用 Crawlo 分布式时需要，平台自身不依赖。

## 📦 生产部署（Docker Compose）

要求 Docker Compose v2.20+。

```bash
git clone git@github.com:crawl-coder/CrawloPilot.git
cd CrawloPilot
cp .env.example .env
# 编辑 .env，至少填写（为空时 compose 会直接报错）：
#   JWT_SECRET_KEY、CREDENTIAL_ENCRYPTION_KEY（两者不同，各用下面的命令生成一次）
#     python -c "import secrets; print(secrets.token_urlsafe(48))"
#   MYSQL_PASSWORD、MYSQL_ROOT_PASSWORD、INITIAL_ADMIN_PASSWORD
docker compose up -d --build
```

浏览器打开 `http://<主机>:8080`（`FRONTEND_PORT` 可改），用 `admin` 和 `INITIAL_ADMIN_PASSWORD` 登录，首次登录需改密。

| 服务 | 说明 |
|------|------|
| `mysql` | MySQL 8（命名卷 `mysql-data`），不映射宿主机端口 |
| `migrate` | 一次性迁移与初始化，成功后退出；`api-server` 等它成功后才启动 |
| `api-server` | HTTP API（`PROCESS_ROLE=api`），就绪检查 `/readyz` |
| `scheduler` | `python -m app.worker`（`PROCESS_ROLE=scheduler`），**必须运行**：调度、回收、告警、作业都在这里 |
| `frontend` | nginx 静态文件与反向代理（上传上限 120 MB，SSE 与 Agent 长轮询已放宽超时） |
| `redis` | 可选，`--profile distributed`，必须设置 `REDIS_PASSWORD` |
| `local-agent` | 可选，`--profile local-agent`：控制面主机上的本机 Agent（独立镜像、非 root、不挂 `.env` 与 `docker.sock`） |

- 源码不挂载进容器，升级：`git pull && docker compose up -d --build`（`migrate` 每次启动幂等执行）。
- `uploads` 是命名卷（容器内 `/data/uploads`），存放代码包、Git 镜像与运行日志。
- HTTPS 配置示例见 `frontend/nginx.conf` 文末；完整说明见 [docs/designs/production-deployment.md](docs/designs/production-deployment.md)。

## 🚀 上手：从服务器到第一次运行

1. **添加服务器并安装 Agent**：在「服务器」页新建服务器，进入详情的 Agent 面板。配置了 SSH 管理通道时点「一键安装」，由平台通过 SSH 安装（systemd、非 root 运行）；否则点「生成一行安装命令」，复制到服务器上执行。Agent 上线后服务器显示为在线。
2. **建项目**：在「项目」页新建项目，代码源选 Git（填仓库地址、分支或 tag、可选 Git 凭据和子目录）或上传（zip / tar.gz，根目录必须有 `crawlo.cfg`）。最小示例见 [examples/README.md](examples/README.md)。
3. **生成并发布版本**：Git 项目点「从 Git 同步」，上传项目直接上传压缩包；在「版本」页发布，爬虫会从版本中自动发现。
4. **运行**：在爬虫上点「运行」，选择目标服务器（或按标签 / 任意在线服务器），按需填 `-a` / `-s` 参数与环境变量；在运行详情里看实时日志与统计。
5. **定时与告警**：为爬虫建调度；在「告警」中配置通知渠道并把规则绑定到渠道。

升级部署后，先打开「升级待办」页（平台管理员或团队 maintainer 可见），处理被暂停的调度、未装 Agent 的服务器等事项。

## 💻 本地开发

前置：Python 3.12、Node.js 20.19+（推荐 22）、MySQL 8.0+（或 `--local` 用 SQLite）。

```bash
./start-dev.sh                      # 首次运行从 .env.example 生成 .env（随机密钥），迁移并启动前后端
./start-dev.sh --local              # 同上，使用本机 SQLite，无需 MySQL
./start-dev.sh --with-scheduler     # 调度与周期任务以独立子进程运行（后端 PROCESS_ROLE=api）
./start-dev.sh --with-local-agent   # 起本机 Agent 子进程（状态目录 .local-agent/）
./start-dev.sh --restart | --stop
```

- 前端 http://localhost:3000，API 文档 http://localhost:18000/docs，健康检查 `/readyz`、`/livez`。
- 不设置 `PROCESS_ROLE`（默认 `all`）时一个进程同时提供 API 与调度。
- 脚本只停止自己启动的进程（`logs/*.pid`），端口被占用时直接报错退出。

手动启动：

```bash
cd backend && pip install -r requirements.txt
python scripts/migrate.py                       # 迁移 + 初始化（幂等）
uvicorn app.main:app --port 18000 --reload --reload-dir app
cd ../frontend && npm ci && npm run dev         # vite 代理 /api
```

## ⚙️ 关键配置

完整列表与注释见 [`.env.example`](.env.example) 和 `backend/app/core/config.py`。

| 变量 | 说明 |
|------|------|
| `JWT_SECRET_KEY` | 登录令牌签名密钥，**必须设置**，至少 32 字符；更换后所有用户需重新登录 |
| `CREDENTIAL_ENCRYPTION_KEY` | 凭据与密钥的加密密钥，**必须设置且长期固定**，与上一项不同。**丢失 = 库中凭据不可恢复** |
| `INITIAL_ADMIN_PASSWORD` | 首次初始化时 `admin` 的口令 |
| `MYSQL_PASSWORD` / `MYSQL_ROOT_PASSWORD` / `MYSQL_DATABASE` | 数据库口令与库名（默认 `crawlopilot`） |
| `ALLOW_OPEN_REGISTER` | 开放注册，默认 `false`；开启后新账号需管理员审批 |
| `PROCESS_ROLE` | `all`（默认）/ `api` / `scheduler`。**只跑 `api` 时必须另有 `scheduler` 进程** |
| `AGENT_PUBLIC_URL` | 安装 Agent 时写入的平台地址（服务器能访问到的地址） |
| `TRUSTED_PROXIES` | 反向代理的 IP 或网段，用于记录真实客户端 IP |
| `CRAWLO_DEFAULT_VERSION` / `CRAWLO_ALLOWED_VERSIONS` | 钉住或限定 Agent 安装的 Crawlo 版本（空 = 不钉住） |
| `DEFAULT_TASK_TIMEOUT_SECONDS` | 任务默认超时，默认 3600 秒（爬虫或单次运行可覆盖，0 = 不限） |
| `RUN_LOG_RETENTION_DAYS` / `TASK_RETENTION_DAYS` | 运行日志 / 运行记录保留天数 |
| `SCHEDULER_TICK_INTERVAL_SECONDS` | 调度引擎检查到期调度的周期，默认 5 秒 |
| `RUN_PAUSE_MAX_SECONDS` | 单机暂停的最长时间，超过自动停止，默认 24 小时（0 = 不限） |
| `JOB_STALE_SECONDS` | 项目同步、Agent 安装等作业超过此时长仍未结束则标为失败，默认 1800 |
| `LOCAL_EXECUTOR_ENABLED` | "本地"运行开关，默认 `false`（仅管理员）；有本机 Agent 时交给它执行 |
| `LEGACY_EXECUTORS` | V2 旧执行器（SSH / Docker / 旧 Agent 节点），默认 `false`，3.1 删除 |

## ⬆️ 从 V2 升级

V3 是不兼容升级（迁移基线切换、存量项目拆分合并、在线编辑与 Git 写操作下线、旧执行器默认关闭）。**务必先在测试环境用生产库副本演练**，并按顺序阅读：

1. [P0 止血版](docs/releases/upgrade-v3-p0.md) → 2. [P1 基座](docs/releases/upgrade-v3-p1.md) → 3. [P2 执行面](docs/releases/upgrade-v3-p2.md) → 4. [P3 项目与代码](docs/releases/upgrade-v3-p3.md) → 5. [P4 调度、告警、分布式与运行环境](docs/releases/upgrade-v3-p4.md) → 6. [P5 治理与收尾](docs/releases/upgrade-v3-p5.md)

迁移前可运行 `python scripts/migrate.py --check` 查看结构差异、存量项目拆分清单与没有团队归属的资源；迁移细节见 [docs/guides/migrations.md](docs/guides/migrations.md)。

## 💾 备份与恢复

```bash
BACKUP_MODE=compose ./scripts/backup_database.sh                                         # 备份
BACKUP_MODE=compose ./scripts/restore_database.sh backups/crawlopilot_<时间> --dry-run   # 只校验
BACKUP_MODE=compose ./scripts/restore_database.sh backups/crawlopilot_<时间>             # 恢复
```

每次备份生成一个目录：数据库 `database.sql.gz`、uploads `uploads.tar.gz` 和清单 `manifest.txt`（迁移版本、文件 SHA-256、加密密钥指纹）。恢复前校验清单与密钥指纹，恢复后运行 `migrate.py --check`。

> **密钥丢失 = 凭据不可恢复。** 请把 `.env`（尤其是 `CREDENTIAL_ENCRYPTION_KEY`）与备份**分开**妥善保存。

频率建议、恢复演练与 MySQL 注意事项见 [docs/guides/backup-restore.md](docs/guides/backup-restore.md)。

## ✅ 测试

```bash
cd backend && python -m pytest -q          # 进程内测试（SQLite + TestClient，不需要外部服务）
cd frontend && npm ci && npm run build     # 前端构建
```

Agent 端到端测试需要一个装有 Crawlo 1.8 的 Python：设置 `CRAWLO_TEST_PYTHON`（及示例站点 `CRAWLO_DEMO_SERVER`）后运行，未设置时自动跳过。MySQL 迁移测试需要 `CRAWLOPILOT_MIGRATION_MYSQL_URL`。

## 📚 文档导航

| 文档 | 说明 |
|------|------|
| [v3.0.0rc1 发布说明](docs/releases/v3.0.0rc1.md) | 本版本内容、升级要点与未验证项 |
| [变更记录](CHANGELOG.md) | 逐阶段变更明细 |
| [V3 重构计划](docs/v3-refactor-plan.md) | 设计依据；第 12 节为实施后的修订与后续规划 |
| [Agent 协议 v1](docs/designs/agent-protocol-v1.md) | Agent 与平台之间的协议 |
| [生产部署](docs/designs/production-deployment.md) | compose 部署细节 |
| [备份与恢复](docs/guides/backup-restore.md) | 备份内容、恢复与演练 |
| [迁移指南](docs/guides/migrations.md) | 数据库迁移与基线切换 |
| [示例项目](examples/README.md) | 最小 Crawlo 1.8 项目与打包上传 |
| [文档索引](docs/README.md) | 全部文档入口 |

## 📁 项目结构

```text
CrawloPilot/
├── backend/            # FastAPI 后端
│   ├── app/            # api / services / models / worker（scheduler 进程入口）
│   ├── alembic/        # 数据库迁移（单一 head）
│   └── scripts/        # migrate.py、备份恢复演练、维护脚本
├── frontend/           # Vue3 前端（nginx.conf 为部署配置）
├── agent/              # Agent v1（crawlo_agent_v1.py，纯标准库）与镜像
├── docker/             # runner/：Docker 运行时官方镜像；mysql/：索引优化 SQL
├── scripts/            # 备份 / 恢复脚本
├── docs/               # 计划、设计、指南与发布说明
├── examples/           # 最小示例项目（hello_crawlo）
├── tests/              # 需要运行中实例的端到端脚本（进程内测试在 backend/tests）
└── docker-compose.yml
```

## 🤝 贡献

欢迎提交 Issue 和 Pull Request。开发前请先阅读 [V3 重构计划](docs/v3-refactor-plan.md) 第 12 节，了解当前的取舍与后续规划。

## 📄 License

[MIT](LICENSE)
