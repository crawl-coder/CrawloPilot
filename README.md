# 🕷️ CrawloPilot

> Crawlo 爬虫框架的管理部署平台 —— 本地 / SSH / Docker / Agent 跨节点分发，项目、爬虫、代码、调度、日志一站式管理。

![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python](https://img.shields.io/badge/Python-3.12-blue.svg)
![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688.svg)
![Vue 3](https://img.shields.io/badge/Frontend-Vue3-4FC08D.svg)
![Crawlo](https://img.shields.io/badge/Crawlo-%E2%89%A51.7.5%EF%BC%88%E6%8E%A8%E8%8D%90%201.8%EF%BC%89-purple.svg)

CrawloPilot 是围绕 [Crawlo](https://github.com/crawl-coder/Crawlo) 爬虫框架构建的管理部署平台，
支持本地 / SSH / Docker / Agent 四种执行模式分发爬虫任务。在 Web 界面上完成
项目与爬虫管理、代码克隆 / 上传 / 在线编辑、定时调度、任务管控，并查看任务状态、日志与运行指标。

> **Crawlo 版本要求**：`crawlo ≥ 1.7.5`，**推荐 1.8**。平台后端本身不依赖 crawlo，
> crawlo 只安装在执行环境里（Agent 的任务 venv、Docker 任务镜像、SSH 节点的解释器）。

> **⚠️ 当前状态（V3 重构中）**：本版本是 V3 重构的 **P0 止血版**，已修复严重的安全问题并让
> compose 部署可用，但仍**不适合让不可信用户登录**。已知问题、逐功能现状与重构计划见
> **[docs/v3-refactor-plan.md](docs/v3-refactor-plan.md)**。

## 目录

- [特性](#-特性)
- [架构](#-架构)
- [快速开始（本地开发）](#-快速开始本地开发)
- [生产部署（Docker Compose）](#-生产部署docker-compose)
- [备份与恢复](#-备份与恢复)
- [爬虫部署流程](#-爬虫部署流程)
- [测试](#-测试)
- [文档导航](#-文档导航)
- [项目结构](#-项目结构)

## ✨ 特性

- **认证**：JWT 登录；用户管理；登录日志。权限目前只区分"管理员 / 普通用户"（团队与细粒度 RBAC 见 V3 计划）
- **项目与爬虫**：项目 / 爬虫 CRUD，爬虫代码文件树与在线编辑，运行与停止
- **代码来源**：Git 仓库克隆 / ZIP·TAR 上传（上限 100 MB）
- **Git 工作流**：提交 / 推送 / 拉取 / 切换分支，凭据单次注入不落盘
- **Git 凭据**：个人凭据（加密存储、创建爬虫时自动填充）+ 管理员维护的共享凭据
- **定时调度**：cron / 间隔 / 一次性触发，并发守卫与触发幂等，启停 / 立即执行 / 运行预览
- **四种执行模式**：本地进程（默认关闭）/ SSH 远程 / Docker 直连 / Agent 节点
- **任务管控**：状态、日志、停止 / 重试 / 删除；本地执行器支持实时日志推送（WebSocket）与暂停 / 恢复
- **服务器与节点**：真实服务器 × SSH / Docker / Agent 执行通道，支持批量部署 Agent
- **仪表盘**：项目 / 爬虫 / 任务 / 节点概览

## 🏗️ 架构

```mermaid
flowchart TB
    UI["Web UI (Vue3 + nginx)"] --> API[FastAPI 控制面]
    API --> DB[(MySQL)]
    API --> FS[uploads 卷：代码与日志]
    SCH[APScheduler 调度器<br/>进程内] --> API

    subgraph 执行面
        LOCAL[LocalExecutor<br/>本机子进程，默认关闭]
        SSH[SSH 节点<br/>SshExecutor]
        DOCKER[Docker 节点<br/>DockerExecutor]
        AGENT[Agent 节点<br/>crawlo_agent.py]
    end

    API -- deploy_mode 分发 --> LOCAL
    API -- deploy_mode 分发 --> SSH
    API -- deploy_mode 分发 --> DOCKER
    API -- 任务领取/回报 --> AGENT
```

控制面只做编排，执行面负责运行。四种执行方式实现同一套执行器契约，业务层按任务 `deploy_mode`
分发；定时调度与手动运行共用同一条任务创建链路（`task_service.create_and_run_task`）。
V3 的目标架构（服务器为唯一运行目标、Agent 为唯一执行通道）见 [V3 计划第 3 节](docs/v3-refactor-plan.md#3-目标架构)。

## 🚀 快速开始（本地开发）

前置：Python 3.12、Node.js 20.19+（推荐 22）、MySQL 8.0+（或用 `--local` 走 SQLite）。

```bash
git clone git@github.com:crawl-coder/CrawloPilot.git
cd CrawloPilot
./start-dev.sh              # 首次运行从 .env.example 生成 .env（自动填入随机密钥），迁移并启动前后端
./start-dev.sh --local      # 同上，但首次生成的 .env 使用本机 SQLite，无需 MySQL
./start-dev.sh --restart    # 重启
./start-dev.sh --stop       # 停止（含下面两个可选子进程）
./start-dev.sh --with-scheduler     # 可选：调度器与周期任务以独立子进程运行（后端 PROCESS_ROLE=api）
./start-dev.sh --with-local-agent   # 可选：起本机 Agent 子进程（状态目录 .local-agent/），"本地"运行交给它
```

- 前端：http://localhost:3000（账号 `admin`，口令见 `.env` 中的 `INITIAL_ADMIN_PASSWORD`）
- API 文档：http://localhost:18000/docs
- 健康检查：http://localhost:18000/readyz（就绪）、`/livez`（存活）、`/health`（兼容）

脚本只停止自己启动（记录在 `logs/*.pid`）的进程；18000 / 3000 端口被其他进程占用时直接报错退出，
不会按端口强杀。迁移或初始化失败也会直接退出并显示错误。

手动启动：

```bash
cd backend
pip install -r requirements.txt
python scripts/migrate.py                  # 迁移 + 初始化（幂等，可重复运行）
uvicorn app.main:app --host 0.0.0.0 --port 18000 --reload --reload-dir app
# 可选拆分：PROCESS_ROLE=api uvicorn ...  +  PROCESS_ROLE=scheduler python -m app.worker

cd ../frontend
npm ci
npm run dev                                # vite 已代理 /api 与 /ws
```

## 📦 生产部署（Docker Compose）

要求 Docker Compose v2.20+。

```bash
cp .env.example .env
# 编辑 .env，至少填写以下必填项（为空时 compose 会直接报错）：
#   JWT_SECRET_KEY、CREDENTIAL_ENCRYPTION_KEY（两者不同，分别用下面的命令生成）
#     python -c "import secrets; print(secrets.token_urlsafe(48))"
#   MYSQL_PASSWORD、MYSQL_ROOT_PASSWORD、INITIAL_ADMIN_PASSWORD
docker compose up -d --build
# 可选：本机 Agent（在控制面主机上运行爬虫，取代旧的本地执行器；需 .env 中 LOCAL_EXECUTOR_ENABLED=true）
docker compose --profile local-agent up -d --build
```

服务（V3 P2 进程拆分）：

| 服务 | 说明 |
|------|------|
| `mysql` | MySQL 8（命名卷 `mysql-data`） |
| `migrate` | 一次性迁移与初始化，成功后退出 |
| `api-server` | HTTP API（`PROCESS_ROLE=api`），健康检查 `/readyz`（数据库可用 + 迁移版本等于代码的 head） |
| `scheduler` | 同一镜像 `python -m app.worker`（`PROCESS_ROLE=scheduler`）：调度器、运行回收、代码包回收、健康检查、日志清理、数据治理；**单副本**，健康检查读心跳文件 |
| `frontend` | nginx 静态文件 + 反向代理 |
| `redis` | 可选（`distributed` profile） |
| `setup-local-agent` / `local-agent` | 可选（`local-agent` profile）：一次性写注册令牌 / 本机 Agent v1（独立镜像 `agent/Dockerfile`，非 root，不挂 `.env`、不挂 `docker.sock`、不连 MySQL） |

启动顺序：`mysql`（健康）→ `migrate`（一次性迁移与初始化，成功后退出）→ `api-server`（健康）与 `scheduler` → `frontend`；
`local-agent` profile：`migrate` → `setup-local-agent` → `local-agent`（等待 `api-server` 健康）。
浏览器打开 http://<主机>:8080（端口可用 `FRONTEND_PORT` 修改），用 `admin` 与 `INITIAL_ADMIN_PASSWORD` 登录。

要点：

- **MySQL / Redis 不映射宿主机端口**，只在 compose 内部网络可达；
- **源码不挂载进容器**，升级时 `git pull && docker compose up -d --build`；`migrate` 每次启动都会幂等执行；
- **uploads 为命名卷**（容器内 `/data/uploads`），存放爬虫代码与任务日志；
- **后端以非 root 用户运行**，健康检查不依赖 curl；
- **nginx**：上传上限 120 MB，`/ws/` 已配置 WebSocket 升级，`/api/` 关闭缓冲并放宽超时（Agent 长轮询）；
  HTTPS 配置示例见 `frontend/nginx.conf` 文末；
- **Redis 可选**：只有 Crawlo 分布式模式需要。在 `.env` 设置 `REDIS_PASSWORD` 与
  `REDIS_URL=redis://:<REDIS_PASSWORD>@redis:6379/0` 后执行 `docker compose --profile distributed up -d`；
- **"本地"运行默认关闭**（`LOCAL_EXECUTOR_ENABLED=false`），开启后仅管理员可用。V3 P2 起有在线的本机 Agent 时
  "本地"运行交给它（Agent v1 运行，`LOCAL_EXECUTION_MODE=agent`，默认）；没有时回退旧本地执行器（在平台进程内运行用户代码）
  并提示部署本机 Agent；`LOCAL_EXECUTION_MODE=legacy` 强制旧执行器；
- **单进程部署仍可用**：不设置 `PROCESS_ROLE`（默认 `all`）时一个进程同时提供 API 与调度。升级说明见
  [docs/releases/upgrade-v3-p2.md](docs/releases/upgrade-v3-p2.md)。

> **迁移说明（V3 P1）**：迁移链已重建为单一 head（基线 `v3_baseline`，旧链归档在 `backend/alembic/versions_legacy/`）。
> `backend/scripts/migrate.py`：空库与新链 `alembic upgrade head`；停在旧链上的存量库先对比结构、补齐可安全补齐的差异，
> 再改记到新基线（有无法自动处理的差异时不做任何修改并以非 0 退出），然后幂等运行 `init_db.py`。
> 应用启动时不再 `create_all`。详见 [docs/guides/migrations.md](docs/guides/migrations.md)。

完整说明见 [docs/designs/production-deployment.md](docs/designs/production-deployment.md)。

### 关键配置

| 变量 | 说明 |
|------|------|
| `JWT_SECRET_KEY` | 登录令牌签名密钥，**必须设置**；更换后所有用户需重新登录 |
| `CREDENTIAL_ENCRYPTION_KEY` | Git / SSH 凭据加密密钥，**必须设置且长期固定**。**密钥丢失 = 凭据不可恢复** |
| `INITIAL_ADMIN_PASSWORD` | 首次初始化时 admin 的口令，**必须设置** |
| `MYSQL_PASSWORD` / `MYSQL_ROOT_PASSWORD` | 数据库口令，**必须设置** |
| `MYSQL_DATABASE` | 库名，默认 `crawlopilot` |
| `DEBUG` | 生产必须为 `false`；`true` 会让密钥等启动校验退化为只打 WARNING |
| `ALLOW_OPEN_REGISTER` | 开放注册，默认 `false`（只有管理员能建账号）；登录页按此显示注册入口 |
| `LOCAL_EXECUTOR_ENABLED` | "本地"运行开关，默认 `false`（开启后仅管理员） |
| `LOCAL_EXECUTION_MODE` | "本地"运行的去向：`agent`（默认，有在线本机 Agent 时交给它）/ `legacy`（强制旧本地执行器） |
| `LEGACY_EXECUTORS` | 旧执行器（SSH / Docker / 旧 Agent 节点），3.0 起默认 `false`（3.1 删除）：拒绝 node 目标的运行，调度进程自动暂停仍指向旧节点 / 没有 Agent v1 的服务器的调度（见"升级待办"页）。不影响"本地"运行 |
| `PROCESS_ROLE` | 进程角色 `all`（默认）/ `api` / `scheduler`；compose 中由 `docker-compose.yml` 固定 |
| `SCHEDULER_SYNC_INTERVAL_SECONDS` | 调度进程从数据库同步调度定义的周期，默认 15 秒 |
| `AGENT_PUBLIC_URL` | Agent v1 安装时写入的控制面地址（远程服务器可访问的地址） |
| `DEFAULT_TASK_TIMEOUT_SECONDS` | 任务默认超时（秒） |
| `UPLOAD_DIR` | 代码 / 日志根目录；compose 中固定为 `/data/uploads` |
| `RUN_LOG_RETENTION_DAYS` / `TASK_RETENTION_DAYS` | 运行日志 / 任务记录保留天数（旧名 `TASK_LOG_RETENTION_DAYS` 已弃用） |
| `REDIS_URL` | 可选，Crawlo 分布式模式使用 |
| `ALERT_WEBHOOK_URL` | 可选，任务失败 / 超时告警 Webhook |

## 💾 备份与恢复

```bash
BACKUP_MODE=compose ./scripts/backup_database.sh   # compose 部署
./scripts/backup_database.sh                       # 本机 MySQL（DB_HOST / DB_USER / DB_PASS）
```

每次备份生成一个目录 `backups/crawlopilot_<时间>/`：数据库 `database.sql.gz`（`--single-transaction`）、
uploads `uploads.tar.gz`（代码包、Git 镜像、日志）与清单 `manifest.txt`（迁移版本、文件大小与 SHA-256、
凭据加密密钥指纹 = SHA-256 前 12 位，不含密钥本身）。

> **密钥丢失 = 凭据不可恢复。** 库里的 Git / SSH 凭据用 `CREDENTIAL_ENCRYPTION_KEY` 加密，
> 只恢复数据库而没有同一把密钥，全部凭据都解不开。请把密钥与备份**分开**妥善保存。

```bash
BACKUP_MODE=compose ./scripts/restore_database.sh backups/crawlopilot_<时间> --dry-run   # 只校验
BACKUP_MODE=compose ./scripts/restore_database.sh backups/crawlopilot_<时间>             # 恢复
```

恢复脚本先校验清单与文件摘要、核对密钥指纹（不一致拒绝，除非 `--force`），再恢复数据库与 uploads，
最后运行 `scripts/migrate.py --check`。频率建议、演练方法（`backend/scripts/backup_restore_drill.py`）与 MySQL
注意事项见 [docs/guides/backup-restore.md](docs/guides/backup-restore.md)。

## 🔁 爬虫部署流程

```mermaid
flowchart LR
    A[创建项目] --> B[创建爬虫]
    B --> C["代码来源：Git 克隆 / 压缩包上传<br/>uploads/project_{id}/spider_{id}/"]
    C --> D{触发方式}
    D -->|手动运行| R[创建任务]
    D -->|定时调度| R
    R --> E{节点类型}
    E -->|无节点| L[本地进程（需开启）]
    E -->|ssh| S[SSH 上传 + 远程运行]
    E -->|docker| K[构建镜像 + 容器运行]
    E -->|agent| G[Agent 领取任务并执行]
```

- **代码**：一个爬虫对应一个 Crawlo 项目目录（根目录有 `crawlo.cfg`），存放在 `uploads/project_{id}/spider_{id}/`。
  最小示例与打包上传步骤见 [examples/README.md](examples/README.md)。
- **启动命令**：入口文件留空（推荐）时执行 `crawlo run <爬虫名>`；填写入口文件时执行 `python <入口文件>`。
- **依赖**：代码目录下的 `requirements.txt` 会在运行前安装。
- **超时**：爬虫表单中的"超时时间"作为任务超时。
- **日志**：统一落盘 `uploads/_task_logs/task_{id}.log`。实时推送目前只有本地执行器支持；
  SSH / Docker / Agent 任务在详情页通过轮询刷新日志。
- **Git 凭据**：只在单次命令执行时注入，不写回 `.git/config`。

各执行模式的接入步骤见 [执行模式使用指南](docs/guides/execution-modes.md)；调度设计见
[docs/designs/scheduling.md](docs/designs/scheduling.md)；节点与服务器见
[docs/modules/05-nodes.md](docs/modules/05-nodes.md)。

## ✅ 测试

```bash
# 后端进程内测试（SQLite + TestClient，不需要外部服务）
cd backend && python -m pytest -q

# 前端构建
cd frontend && npm ci && npm run build
```

`tests/` 下另有需要运行中实例的端到端脚本（`full_flow_test.py`、`git_credentials_test.py`、
`agent_flow_test.py` 等），说明见 [docs/modules/08-testing.md](docs/modules/08-testing.md)。

## 📚 文档导航

| 文档 | 说明 |
|------|------|
| [V3 重构计划](docs/v3-refactor-plan.md) | **现状评估、已知问题与分阶段计划（以此为准）** |
| [文档索引](docs/README.md) | 全部文档入口 |
| [变更记录](CHANGELOG.md) | 版本变更记录 |
| [生产部署](docs/designs/production-deployment.md) | compose 部署、迁移、备份 |
| [执行模式使用指南](docs/guides/execution-modes.md) | 四种执行模式的接入与排错 |
| [模块文档](docs/modules/README.md) | 各模块实现说明（状态标注以 V3 计划为准） |
| [Agent 使用说明](agent/README.md) | 节点 Agent 部署手册 |
| [示例项目](examples/README.md) | 最小 Crawlo 1.8 项目与打包上传 |

## 📁 项目结构

```text
CrawloPilot/
├── backend/            # FastAPI 后端（API / 服务 / 模型 / 执行器）
│   ├── app/
│   ├── alembic/        # 数据库迁移
│   └── scripts/        # migrate.py（迁移 + 初始化）、维护脚本
├── frontend/           # Vue3 前端（nginx.conf 为部署用配置）
├── agent/              # 节点 Agent 程序（纯标准库）
├── docker/             # 数据库索引优化 SQL 等
├── scripts/            # 备份 / 恢复脚本
├── docs/               # V3 计划、设计与模块文档
├── examples/           # 最小示例爬虫（hello_crawlo）
├── tests/              # 端到端脚本（需运行中实例）
└── docker-compose.yml
```

## 🤝 贡献

欢迎提交 Issue 和 Pull Request。开发前请先阅读 [V3 重构计划](docs/v3-refactor-plan.md)。

## 📄 License

[MIT](LICENSE)
