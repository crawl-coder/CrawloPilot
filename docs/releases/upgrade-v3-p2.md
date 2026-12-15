# 升级须知：V3 P2

> 草稿：本文件目前只包含进程拆分 / 本机 Agent / compose 拆分部分（P2-5），其余变更由其他部分补充。
> 变更明细见 [CHANGELOG](../../CHANGELOG.md)。

适用于从 V3 P1 升级到 P2。P2 改动了数据库结构（运行入口 "目标"、服务器合并等迁移，单一 head 仍为 `p2_merge`），
请先按 [P1 升级须知](upgrade-v3-p1.md) 的方式备份数据库、uploads 卷与 `.env`。

## 1. 调度进程拆分（`PROCESS_ROLE`、`scheduler` 服务）

P2 把调度器、运行回收（reaper）、代码包回收、节点健康检查、任务日志清理、数据治理从 api 进程拆到独立的
`scheduler` 服务。`docker-compose.yml` 已经更新，**升级后 `docker compose up -d --build` 即生效**，一般不需要手工操作：

- `api-server` 设置为 `PROCESS_ROLE=api`：只提供 HTTP API，不再运行调度器与周期任务。调度定义的创建 / 修改 / 启停 / 删除
  仍经接口完成，但只写入数据库；调度进程每 `SCHEDULER_SYNC_INTERVAL_SECONDS`（默认 15）秒按 `updated_at` 增量同步，
  修改最多延迟一个同步周期生效（原来立即生效）。
- `scheduler` 服务（同一后端镜像，`command: ["python", "-m", "app.worker"]`，`PROCESS_ROLE=scheduler`）：
  运行调度器 + 周期任务，不提供 HTTP。**只应运行一个副本**（多副本时 MySQL 选主锁只让一个实例触发调度，
  但 reaper、健康检查等周期任务会重复执行）。它挂载同一个 `uploads` 卷（调度触发时打包爬虫代码、回收代码包）。
- "立即执行"（`POST /schedules/{id}/run-now`）改为在 api 进程直接创建运行，不依赖调度进程。
- 告警引擎（进程内事件订阅）在 api 与 scheduler 两个角色里都会注册。

**自建部署 / 不走 compose 的**：可以继续不设置 `PROCESS_ROLE`（默认 `all`，单进程部署行为兼容 P1）；
要拆分时把提供 HTTP 的进程设为 `PROCESS_ROLE=api`，另起一个进程 `PROCESS_ROLE=scheduler python -m app.worker`
（或 `python scripts/run_scheduler.py`）。不要在 `.env` 里设置 `PROCESS_ROLE`——`.env` 会覆盖进程环境变量，
`start-dev.sh --with-scheduler` 与 compose 的 `environment:` 注入会因此失效。`SCHEDULER_HEARTBEAT_FILE` 可指定心跳文件路径
（`python -m app.worker --healthcheck` 检查）。

**scheduler 健康检查**：compose 里用 `python -m app.worker --healthcheck`（读 `SCHEDULER_HEARTBEAT_FILE`，
每轮同步写入，含是否选主的主实例；超过 `max(30, 3 × 同步周期)` 秒未更新即不健康）。

**健康接口**：新增 `GET /livez`（进程存活）与 `GET /readyz`（数据库可用 + 迁移版本等于代码期望的 head；
本进程运行调度器时另检查同步循环）。`/readyz` 不就绪返回 503，compose 的 `api-server` 健康检查改为它；
`/health` 保留兼容。

## 2. 本机 Agent（`local-agent` profile）与 `LOCAL_EXECUTION_MODE`

P2 用本机 Agent（Agent v1，跑在控制面所在机器上）取代旧的本地执行器。compose 新增两个可选服务，都在
`local-agent` profile 下，不启用时行为与 P1 相同：

- `setup-local-agent`：一次性，运行 `scripts/setup_local_agent.py`，在库里确保存在一台本机服务器（`server.is_local=true`，
  名称 `LOCAL_AGENT_SERVER_NAME`，默认 `local`），未注册时生成注册令牌写到命名卷 `local-agent-state` 的 `enroll_token`；
  已注册时不写。幂等。
- `local-agent`：独立镜像 `agent/Dockerfile`（`python:3.12-slim`、非 root `crawlo-agent`、装 `git`），状态目录为
  命名卷 `local-agent-state`（`/var/lib/crawlo-agent`）。**不挂载控制面的 `.env`、不挂 `docker.sock`、不连接 MySQL**，
  只通过 `http://api-server:18000` 访问控制面；健康检查读 `<state-dir>/heartbeat`（Agent 每次心跳成功后写入时间戳）。

启用：

```bash
# .env：允许"本地"运行（仍然仅管理员）
LOCAL_EXECUTOR_ENABLED=true
docker compose --profile local-agent up -d --build
docker compose ps     # setup-local-agent 应为 exited (0)，local-agent healthy
```

"本地"运行（不选服务器 / 节点）的规则（`LOCAL_EXECUTION_MODE`，默认 `agent`）：

- `LOCAL_EXECUTOR_ENABLED=true` 且操作者是平台管理员（P0 限制不变）时：
  - `LOCAL_EXECUTION_MODE=agent` 且本机服务器在线（`agent_state=online`、心跳未超时、`admin_state=active`）：
    创建目标为本机服务器的 **Agent v1 运行**（`server_id` 为本机服务器、`deploy_mode=agent`），不再走旧的本地执行器；
  - 没有在线的本机 Agent：回退旧的本地执行器（响应带 `hint`，日志提示建议部署本机 Agent）；
  - `LOCAL_EXECUTION_MODE=legacy`：始终使用旧的本地执行器。
- 本机服务器只有平台管理员能显式指定为目标（`{"server_id": <本机服务器>}`，其他用户 403），且不参与标签 / 任意目标的匹配。
- 调度进程里没有本机 Agent 时，"本地"目标的调度触发会失败（请部署本机 Agent 或给调度选择服务器）。

**注意**：`local-agent` 与 `api-server` 之间的内部地址是 HTTP（`--insecure`），只在 compose 内部网络使用。
`local-agent-state` 卷丢失而库里已注册时，用 `--reenroll` 重新签发：

```bash
docker compose run --rm setup-local-agent python scripts/setup_local_agent.py \
  --token-file /var/lib/crawlo-agent/enroll_token --reenroll
docker compose --profile local-agent up -d
```

`agent/Dockerfile` 与后端镜像新增复制 `agent/crawlo_agent_v1.py`（`.dockerignore` 已放行）：升级后需重新 build。

## 3. 本地开发（`start-dev.sh`）

默认行为不变（单个后端进程，`PROCESS_ROLE=all`）。新增两个可选参数：

- `--with-scheduler`：后端以 `PROCESS_ROLE=api` 运行，另起调度进程子进程（`PROCESS_ROLE=scheduler python -m app.worker`）；
- `--with-local-agent`：起本机 Agent 子进程（状态目录 `.local-agent/`，已加入 `.gitignore`），先调用
  `scripts/setup_local_agent.py` 准备本机服务器与注册令牌。

`--stop` / `--restart` 会一并停止这两个子进程。

## 4. 新增 / 变化的环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `PROCESS_ROLE` | `all` | `all` / `api` / `scheduler`；compose 中由 `docker-compose.yml` 固定，不要在 `.env` 设置 |
| `SCHEDULER_SYNC_INTERVAL_SECONDS` | `15` | 调度进程从数据库增量同步调度定义的周期 |
| `SCHEDULER_HEARTBEAT_FILE` | 系统临时目录 | 调度进程心跳文件 |
| `LOCAL_EXECUTION_MODE` | `agent` | "本地"运行：`agent`（有在线本机 Agent 时交给它）/ `legacy`（强制旧本地执行器） |
| `LOCAL_AGENT_SERVER_NAME` | `local` | `setup_local_agent.py` 新建本机服务器时的名称 |
| `LOCAL_AGENT_SLOTS` | `2` | compose `local-agent` 的并发运行数 |
| `AGENT_PUBLIC_URL` | 空 | Agent v1 安装时写入的控制面地址（远程服务器可访问的地址） |

`.env.example` 已补充以上项。
