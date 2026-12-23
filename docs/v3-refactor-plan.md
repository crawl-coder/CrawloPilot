# CrawloPilot V3 重构计划

> 依据：2026-12-14 至 12-15 对 `develop`（62db310）的两轮只读评估。
> 第一轮按横向维度：后端架构与执行面、安全、与 Crawlo 1.8 的适配、前端。
> 第二轮按功能逐个评估：账号与治理、项目与代码、运行与观测、节点与执行基础设施，以及功能缺口。
> 结论都对照代码核实；标注"实测"的条目在本地实际运行验证过，其余来自读代码走通链路。
> 问题编号：S / R / C 见附录 A，N 见附录 B。
> **2026-12-15 修订**：P0–P5 实施后对照代码复核，与原计划不同的决定、移出 3.0 的事项见第 12 节；正文中被修订的条目标注"（见 12.x）"。

---

## 1. 结论

**V3 是一次大版本重构，不是推倒重写。** 表结构大部分原地演进，前端页面大部分保留，Agent 的思路保留。要重做的是四件事：

1. **执行面**：服务器是唯一的运行目标，Agent 是唯一的执行通道。SSH 降为管理通道，Docker 降为运行环境，本地执行改为本机 Agent。控制面不再持有进程，可以无状态、多实例部署。
2. **代码模型**：项目是一个代码源（一个 Crawlo 项目），版本是不可变的代码包，爬虫从版本中自动发现，每次运行钉住一个版本。
3. **租户与权限**：资源归属团队，成员按团队内角色操作，所有接口走同一个鉴权入口。
4. **与 Crawlo 的边界**：怎么运行、分布式协调、统计口径交给 Crawlo 1.8 的 CLI；平台不再猜入口文件、不再解析日志、不再自己做暂停和集群控制。

**当前版本不适合让不可信用户登录**：任何登录用户都能在控制面主机执行任意代码，拿到全部密钥和凭据（S1–S6）。在 V3 完成前，先发一个止血版本（第 7 节 P0）。

**工作量**：一人约 18 周，两人并行约 10–11 周。第一轮评估给出的"7–10 周"偏低，当时没有计入代码模型重做、告警引擎重做和功能缺口。

## 2. 现状：逐功能结论

"可用"指端到端走得通；"半成品"指有表或接口，但链路不通或没有界面。

| 功能 | 现状 | 决定 |
|---|---|---|
| 登录 / 注册 / token | 登录可用。不能改密、不能吊销、没有限流；注册按钮常显但开关默认关（必然 403）；被禁用的用户仍可连 WebSocket | 修补 |
| 用户管理 | 可用。列表泄露密码哈希，重置密码走 URL，没有"最后一个管理员"保护 | 修补 |
| 角色与权限 | 四张表只表达"是否管理员"；18 个权限码没有任何读取方 | **重做** |
| 团队与成员 | 只有一个只读下拉框；成员表为空，没有接口和界面；前端把团队写死为 1 | **重做** |
| 个人资料 | 资料只读；个人 Git 凭据在创建爬虫时被复制，之后轮换不生效 | 修补 |
| 登录日志 | 可用；没有迁移、没有保留期、IP 可伪造 | 修补 |
| 操作审计 | 约 76 个写接口只记了 10 个；IP 恒为空；读接口没有权限校验 | **重做** |
| 项目 | CRUD 可用，但项目是空壳，代码、凭据、分支都挂在爬虫上 | **重做语义** |
| 项目版本 / 环境配置表 | 与执行链路无关，没有界面 | 删除 |
| 项目文件接口 | 死代码（依赖的目录永远不存在） | 删除 |
| 爬虫 | CRUD 可用；"超时""重试次数"存了没人读；入口命令四个执行器各猜一套 | **重做** |
| 运行参数 | 能用；存在统计列和重试策略列里；没有密钥概念 | **重做** |
| Git 克隆 | 可用；每个爬虫各克隆一份完整仓库；只能克隆一次 | **重做** |
| 压缩包上传 | 可用；无法更新代码；链接逃逸（S3） | **重做** |
| 空模板 | 未实现，选了之后走不通 | 先隐藏，后用 `crawlo startproject` 重做 |
| 文件树 / 在线编辑 | 可用；路径可逃逸（实测）；直接改运行目录 | **收缩为只读** |
| Git 提交 / 推送 / 拉取 / 分支 | 没有 fetch，"落后"恒为 0，冲突后卡死（实测） | 删除写操作，只留"同步" |
| Git 凭据 | 可用；三种存储形态；没有团队和主机绑定 | 合并为单表 |
| 部署模块（蓝绿） | 死代码，镜像从未构建，没有界面 | 删除 |
| 手动运行 | 可用（Crawlo 1.7）；两个入口参数互缺；非 Agent 任务有 1 小时硬超时 | **重做入口** |
| 任务状态机 / 停止 | 统一入口没落地；停止不收敛；重启后僵尸任务 | **重做** |
| 暂停 / 恢复 | 只有本地执行器支持（SIGSTOP） | 单机删除，分布式改走 `crawlo cluster` |
| 重试 | 手动可用，但丢失参数；没有自动重试 | 修补 + 新增 |
| 任务列表与详情 | 可用；字段缺失，逐行查询 | 修补 |
| 日志 | 只能看末尾 500 行；实时推送只对本地执行器有效 | **重做** |
| 指标 | 4 份日志正则，错误数恒为 0 | **重做** |
| 定时调度 | 单实例可用；间隔调度重启后重置相位；跳过和失败不可见 | **引擎重做** |
| 分布式运行 | 不可用（一走就报错），没有界面入口 | 删除后重做 |
| 仪表盘 | 可用；成功率口径错，含死表数据 | 接口重做 |
| 告警 | 规则基本不触发（事件名对不上）；通知渠道没有界面 | **引擎重做** |
| 服务器 / 通道（节点） | CRUD 与连接测试可用；维护和排空不生效 | **合并重做** |
| Agent | 主路径能通；长轮询只挂 1 秒，无输出的任务停不掉，重启即杀掉全部任务 | **重做** |
| Agent 一键部署 | root + systemd 下可用；阻塞整个 API；重新部署不升级 | 修补并扩展 |
| 运行环境（venv / 镜像） | 依赖安装失败被吞掉；crawlo 版本不统一；改一行代码就重建镜像 | **重做** |
| 平台部署（compose） | 按现状起不来（密钥校验失败、不建管理员、健康检查恒失败） | **重做** |
| 前端 | 接口路径全部对得上，能构建；实时日志不可用；包体约 1 MB | 修补，随后端改造 |

**值得保留的实现**：
- 终态写入的条件 UPDATE、Agent 原子领取任务；
- Agent 的单文件纯标准库、代码摘要缓存、tar 成员校验；
- SSH 连接封装（TOFU known_hosts）；
- 调度启动恢复逻辑；
- 前端的页面骨架与路由守卫。

## 3. 目标架构

```mermaid
flowchart TB
    UI[Web UI] --> API[控制面 API<br/>无状态，可多实例]
    CI[CI / 脚本<br/>API Token] --> API
    API --> DB[(MySQL)]
    API --> STORE[代码包 / 日志存储]
    SCH[调度进程 单活<br/>定时触发 / 重试 / reaper / 告警评估] --> DB
    subgraph 服务器
        AG[Agent 守护进程<br/>非 root]
        AG --> RUN[任务进程或容器<br/>python -m crawlo.cli run]
    end
    AG -- HTTPS 长轮询：领取 / 心跳 / 增量日志 / 事件 --> API
    RUN -. 分布式模式 .-> REDIS[(Redis<br/>Crawlo 集群)]
```

### 3.1 平台与 Crawlo 的边界

| 交给 Crawlo | 平台只做 |
|---|---|
| 怎么运行：`python -m crawlo.cli run <spider> --mode … -s K=V -a K=V` | 代码源与版本、凭据、密钥 |
| 运行模式、队列、去重配置 | 运行环境：venv 或镜像，统一钉住 crawlo 版本 |
| 分布式协调、failover、暂停 / 恢复 / 停止（`crawlo cluster`） | 服务器与 Agent 管理、任务排队与分发、超时 |
| 死信（`crawlo dead-letter`） | 跨服务器定时调度（运行时注入 `-s CRON_ENABLED=False`） |
| 统计口径（运行结束写出的统计记录） | 日志收集；成败判定（退出码 + 结束原因） |
| 项目模板、爬虫发现与校验（`startproject` / `list --json` / `check --json`） | 任务级告警、审计、团队权限、界面 |
| 断点续爬（检查点） | 触发"停止并保留断点""从断点继续" |

**平台不支持非 Crawlo 爬虫。** 指标、成败判定、分布式控制都依赖 Crawlo 的约定；通用化会把这些全部退回到解析日志。协议里的 `command.kind` 留了扩展位，V3 只实现 `crawlo`（见第 9 节决策 2）。

### 3.2 进程与部署

- `api`：无状态，可多副本。路由用同步 `def`，业务在 services 层。（路由同步化移到 3.0.x，见 12.3）
- `scheduler`：单活（DB 租约）（实际改为可多活，见 12.1）。负责定时触发、自动重试、心跳超时回收、告警评估与通知发送。
- `migrate`：一次性任务，执行迁移和幂等的初始化；首个管理员口令来自环境变量或启动时随机生成。
- `local-agent`（可选）：控制面机器上的 Agent，独立容器、独立用户，不挂控制面的密钥。
- `mysql`、`nginx`；Redis 只在使用 Crawlo 分布式时需要，平台自身不依赖。
- 存储：代码包与日志先用本地卷，代码里抽出存储接口，对象存储留到有多实例需求时再做；删除 MinIO 配置与依赖。

## 4. 核心数据模型

只列关键字段。除新增表外，其余在现有表上演进。

### 4.1 账号与治理

```text
user          + is_superuser, status(active|disabled|pending), token_version,
                must_change_password, failed_login_count, locked_until,
                auth_provider, external_id；password_hash 可空
team          + slug, created_by, archived_at
team_member   role 改为枚举 owner|maintainer|developer|viewer；唯一键 (team_id, user_id)
api_token     user_id, team_id?, name, prefix, token_hash, scopes, expires_at,
              last_used_at, revoked_at                                   【新增】
audit_log     + actor_type(user|api_token|system|scheduler|agent), team_id,
                action(点分枚举), result(success|denied|failed), changes, request_id
login_log     + method, failure_code；补迁移
删除：role, user_role, permission, role_permission
```

- **权限码与角色预设写在代码里**（`core/permissions.py`），不存数据库。
- 平台管理员（`is_superuser`）隐含全部权限，可跨团队。
- 团队内四档角色：

| 角色 | 能做什么 |
|---|---|
| viewer | 只读 |
| developer | + 改爬虫设置、同步代码、运行和停止任务、管理调度、使用服务器和凭据 |
| maintainer | + 增删项目和爬虫、删除任务、管理告警和凭据、管理成员、读审计 |
| owner | + 管理团队本身和团队自有服务器 |

- 鉴权只有一个入口：`authorize(principal, perm, team_id)`，配合 `get_owned(model, id, principal, perm)` 和 `scope_query`。使用 API Token 时，有效权限 = 用户权限 ∩ token 的 scopes。

### 4.2 项目、代码与爬虫

```text
project        team_id, name(唯一: team_id+name), source_type(git|upload),
               git_url, git_ref, git_credential_id, subdir, auto_sync,
               current_revision_id, default_settings, default_env
code_revision  project_id, seq, digest(sha256), artifact_key, size,
               source(git|upload|template|migrated), git_commit, message,
               requirements_digest, python_version, crawlo_version,
               spiders(JSON: crawlo list --json), check_result,
               status(building|ready|failed), build_log, created_by       【新增，不可变】
spider         project_id, name(唯一: project_id+name，即 Crawlo 的 spider name),
               module, class_name, missing, enabled,
               default_args(-a), default_settings(-s), default_env,
               max_concurrent, timeout_seconds, retry_policy
git_credential team_id?, owner_user_id?, name, host, auth_type, username,
               secret_enc, known_host_key
secret         team_id, project_id?, name, value_enc                       【新增】
删除：project_version, environment_config, deploy, container
删除列：spider.git_*、entry_file、spider_name、spider_type、config、code_path；
        user.git_credentials
```

- **发布与回滚**：把某个版本设为项目的当前版本就是发布；指回旧版本就是回滚。不设"部署"实体。
- **爬虫发现**：`crawlo list --json` 会导入用户代码，不能在控制面执行，作为"构建作业"由 Agent 在隔离环境里运行并回报。
- **参数四层合并**：项目 → 爬虫默认 → 调度覆盖 → 单次运行覆盖。合并后的快照写入运行记录，保证可复现。
- **密钥**：加密存储，只写不读，由 Agent 注入为环境变量，日志上传前按值掩码。

### 4.3 运行、调度与告警

```text
run（由 task_instance 改名，ID 沿用）
    归属    team_id, project_id, spider_id
    来源    trigger(manual|schedule|api|retry|resume), triggered_by, schedule_id,
            scheduled_for, retry_of_run_id, resume_from_run_id, attempt
    目标    target(指定服务器|标签|任意), server_id(领取后回填)
    版本    revision_id, crawlo_version
    参数    spider_args, settings, env, secret_names, mode, workers,
            timeout_seconds, resources
    状态    status, desired_state(run|pause|stop|stop_checkpoint),
            finish_reason, exit_code, failure_class
    时间    queued_at, claimed_at, started_at, finished_at, last_heartbeat_at
    统计    stats(JSON 全量) + requests, responses, items, errors, bytes
    唯一键  (schedule_id, scheduled_for, attempt)
run_worker     run_id, server_id, worker_id, status, exit_code,
               last_heartbeat_at, log_path, log_bytes                       【新增】
schedule       + target, overlap_policy(skip|queue|allow),
                 misfire_policy(skip|run_once), timezone, anchor_at,
                 next_fire_at(UTC), revision_policy(follow_current|pinned),
                 spider_args / settings / env, timeout_seconds
schedule_fire  schedule_id, scheduled_for, outcome, run_id, message         【新增】
event_outbox   type, payload, created_at, processed_at                      【新增】
alert_rule     + team_id, scope(团队|项目|爬虫|服务器标签), 渠道多对多
alert_channel  + team_id；密钥加密存储，接口脱敏
```

- 爬虫和调度上的 `run_count`、`success_count` 等累加列删除，改为从 `run` 表聚合。
- 一次分布式运行是一个 `run` 加 N 个 `run_worker`；单机运行也有一行 `run_worker`，日志和心跳走同一条路径。

### 4.4 服务器

```text
server（合并原 Server 与 Agent 类 Node）
    基本    team_id?(空 = 全平台共享), name, host, region, labels, is_local
    人设    admin_state(active|draining|maintenance|disabled)
    Agent   agent_state(never_enrolled|online|offline|incompatible|upgrading),
            agent_id, agent_version, protocol_version, last_heartbeat_at
    令牌    token_prefix, token_hash, prev_token_hash, enroll_token_hash
    能力    capabilities(os, arch, pythons, runtimes, docker_version, browsers)
    容量    slots_total, resources(最新快照)
server_access  server_id, port, user, auth_type, secret_enc,
               host_key_fingerprint                                         【新增】
删除：node, container
```

- `admin_state` 由人设置，`agent_state` 由心跳推导，两者互不覆盖。
- `server_access` 是 SSH 管理通道，只用于安装、升级、卸载、诊断 Agent，不执行任务。

## 5. 执行面设计

### 5.1 Run 状态机

```text
                 ┌──────────── 用户取消（控制面直接写）────────────┐
                 │                                                 ▼
[QUEUED] ─Agent 原子领取→ [PREPARING] ─进程已启动→ [RUNNING] ──→ [SUCCEEDED]
   │                          │                      │  ▲         [FAILED]
   │ 超过排队时限             │ 环境准备失败          │  │         [TIMEOUT]
   ▼                          ▼               pause  ▼  │ resume  [CANCELLED]
[FAILED: no_capacity]     [FAILED: env_error]     [PAUSED]        [LOST]
                                                 （仅分布式）
[PREPARING / RUNNING / PAUSED] ─stop 指令→ [STOPPING] ─Agent 回报→ [CANCELLED]
```

| 状态 | 谁可以写 | 超时与心跳 |
|---|---|---|
| QUEUED | 控制面（API、调度进程） | 超过排队时限（默认 10 分钟）判失败并告警 |
| PREPARING | Agent | 准备阶段限时（默认 15 分钟） |
| RUNNING | Agent（进程启动后才写 `started_at`） | 心跳 15 秒；运行超时由 Agent 本地执行，reaper 兜底 |
| PAUSED | Agent | 暂停时长不计入运行超时 |
| STOPPING | 控制面 | 宽限期（默认 60 秒）后 Agent 强杀 |
| 终态 | Agent；LOST 只由 reaper 写 | 终态不可被覆盖 |

规则：
- 所有写入走 `transition(run_id, from_set, to)`，条件 UPDATE，返回是否生效。
- 用户操作只改 `desired_state`。控制面只直接做两种转换：排队中取消、进入 STOPPING。
- **成败判定**：退出码为 0 且 Crawlo 统计里的结束原因属于正常结束，才算成功（解决 C7）。
- 每次状态转换写一条 `event_outbox`，供告警和前端实时推送使用。

### 5.2 Agent 协议 v1

传输用 **HTTPS + JSON + 长轮询**，不用 WebSocket。理由：Agent 保持纯标准库单文件；每个请求独立，控制面可以无状态多实例；只有出站连接，过 NAT 和防火墙最稳。停止指令的延迟通常小于 1 秒。

前缀 `/api/agent/v1`。

| 端点 | 用途 | 幂等与重试 |
|---|---|---|
| `POST /enroll` | 用一次性注册令牌换节点令牌 | 同一 `agent_id` 重复调用返回同一结果 |
| `POST /hello` | 每次启动上报版本、能力、槽位、本机运行中的任务 | 低于最低版本返回 426 并附升级信息 |
| `POST /heartbeat` | 资源、槽位、任务列表、指令确认；响应带指令和排空标记 | 按 `seq` 丢弃乱序 |
| `POST /runs/claim` | 长轮询（≤25 秒）领取任务 | DB 原子领取；响应丢失时原样重发同一个 `(run_id, attempt)` |
| `GET /artifacts/{sha256}` | 下载代码包，支持断点续传 | Agent 校验摘要 |
| `POST /runs/{id}/events` | 状态事件；结束事件带退出码、结束原因、统计 | 按 `(run_id, attempt, seq)` 去重 |
| `PUT /runs/{id}/logs?offset=N` | 增量上传日志 | offset 不符时返回期望值，Agent 回退重传 |
| `POST /token/rotate` | 轮换节点令牌 | 旧令牌有宽限期 |
| `GET /releases/{version}` | 下载 Agent 发布包 | — |

要点：
- **鉴权**：节点令牌只存哈希，明文只在签发时出现一次；所有按 `run_id` 的接口校验该任务属于本服务器（解决 S6）。
- **任务规格是结构化的**：爬虫名、模式、`settings`、`args`、`env`、运行环境、限额。由 Agent 拼出命令，控制面不下发任意 shell 字符串。
- **指令**：`stop`、`kill`、`cancel`、`pause`、`resume`，随领取和心跳的响应下发，Agent 确认前一直重发。分布式的暂停和恢复不发信号，改为执行 `crawlo cluster pause|resume`（解决 C8）。
- **对账**：Agent 每次心跳上报本机全部任务。控制面认为在跑而 Agent 连续两次没有列出的，判 LOST；Agent 列出而控制面不认的，下发清理。
- **失联**：服务器心跳超时后标记离线并告警，其上的任务保持原状态；超过宽限期（默认 30 分钟）才判 LOST。失联期间任务继续运行，日志和事件落盘，恢复后续传。
- **版本**：协议版本在 URL 里；低于最低 Agent 版本的服务器不再派发新任务；支持自升级和失败回滚。

### 5.3 Agent 本机

- **进程模型**：一个守护进程；每个任务一个独立进程组或容器。任务输出直接写文件，不用管道，所以 Agent 重启不影响任务，重启后扫描运行目录接管（解决 N2、N15）。
- **缓存**：
  - 代码包按内容摘要缓存，下载后校验，原子改名。
  - 运行环境按"平台 + Python 版本 + crawlo 版本 + 依赖内容"缓存，多个任务只读共享。
  - 依赖安装带约束文件钉住 crawlo 版本；任一步失败即回报环境错误，不继续运行（解决 N12、C5）。
  - 按最近使用时间和磁盘水位回收。
- **权限**：守护进程以专用用户运行，不是 root；任务默认以另一个用户运行，读不到节点令牌；任务的环境变量按白名单构造。无法做到双用户时退化为单用户模式，界面明确标注"任务与 Agent 同权限"。
- **超时与清理**：运行超时在本地判定；清理一律对进程组操作，有 cgroup v2 时用它保证不漏子进程。
- **日志**：按 offset 分块上传，已确认的位置持久化；单任务日志有大小上限；内存中不保留全文。

### 5.4 运行环境

| | venv（默认） | Docker（可选） |
|---|---|---|
| 适用 | 可信团队、纯 HTTP 爬虫 | 需要系统库或浏览器、硬资源限制、多团队共用服务器 |
| 隔离 | 用户级 | 容器级 |
| 前提 | 服务器有 Python ≥ 3.10 | 服务器有 Docker，Agent 声明该能力 |

- 镜像分三层：官方 runner 镜像（含 crawlo，另有带浏览器的变体）→ 依赖层（按环境摘要缓存）→ 代码（只读挂载，**不进镜像**）。改代码不触发任何构建。
- Docker 由 Agent 调本机 `docker` 命令，不再从控制面连远程 2375。
- crawlo 版本由平台设置统一钉住，项目可在允许范围内覆盖。
- 浏览器：venv 模式下浏览器二进制装在共享目录；系统库需要 root，作为管理通道的显式动作，或改用 Docker 运行时。

### 5.5 调度与任务分发

- **延迟绑定**：任务先排队，由在线、有空槽、能力满足、团队可见的服务器来领取。离线的机器不会来领取，所以不会派给死节点。
- **目标**：指定服务器、按标签、任意。分布式的 N 个 worker 默认打散到不同服务器。
- **调度引擎**：调度进程循环查询到期的调度，在同一事务里计算下一次触发时间、创建运行、写触发记录。数据库里的 `next_fire_at` 是唯一事实来源，不再有内存任务和热同步。
- **重叠策略**：跳过（默认）、排队一个、允许并行。
- **错过补偿**：跳过（默认）或补跑一次。
- **触发记录**：每次触发都留一行，跳过和失败由此可见，并可接告警。
- **时区**：按调度保存，时间存 UTC。
- **自动重试**：默认关闭。可配置次数、退避、针对哪些失败类型（默认只针对节点丢失和环境准备失败）。Crawlo 已有请求级重试和死信，整任务重跑可能重复入库，不应默认开启。

### 5.6 日志、指标与告警

- **日志**：
  - Agent 按字节 offset 增量上传，服务端幂等写入，结束后压缩；与运行记录同生命周期。
  - 界面支持翻页、关键词与级别过滤、下载，以及多 worker 的合并视图。
  - 实时推送改用 SSE：控制面从存储按 offset 跟读，与执行方式和实例数无关。
  - 删除 WebSocket 通道。原通道的三个问题（token 在 URL 里、代理没配、无限重连）随之消失。
- **指标**：
  - 运行结束后读取 Crawlo 写出的统计记录，整体存入 `run.stats`，删除 4 份正则。
  - 展示分组：结果、请求、状态码分布、下载异常、去重与过滤、队列、爬虫异常、健康度（事件循环延迟等分位值）、入库。
  - 详情页给出"与上次成功运行相比"的差值，爬虫页给出最近 30 次的趋势。
  - 运行中进度：分布式可读 Crawlo 每 10 秒写入 Redis 的进度；单机需要 Crawlo 配合（第 10 节），在此之前只显示时长和日志。
- **告警**：
  - 状态转换、心跳超时、调度触发都写入事件表，由调度进程评估规则并发送，带重试。
  - 规则类型：运行失败 / 超时 / 丢失、连续失败、0 条数据、数据量下降、错误率、时长异常、长时间未成功、调度被跳过、服务器离线、队列积压与死信（分布式）。
  - 去重按"规则 + 对象"（爬虫或服务器），不是按单次运行；支持恢复通知和静默；服务器进入维护时自动静默。
  - 渠道：钉钉和飞书（支持加签）、企微、邮件、通用 webhook；按团队配置，规则绑定渠道，可测试发送。

### 5.7 断点续爬

按爬虫显式开启，V3.0 只支持同一台服务器上恢复。
- "停止并保留断点"：Agent 发信号让 Crawlo 保存检查点，运行结束为已取消，并标记有断点。
- "从断点继续"：新建一次运行，固定到同一台服务器。
- 其他所有运行都显式带 `--fresh`，避免项目自己开了检查点时，残留断点被静默续上。

## 6. 逐功能重构清单

工作量：S ≈ 1–2 天，M ≈ 3–5 天，L ≈ 1–2 周。

### 6.1 账号与治理

| 功能 | 做什么 | 量 |
|---|---|---|
| 认证 | 自助改密；`token_version` 实现吊销与登出；登录限流和锁定；首次登录强制改密；换 PyJWT 并修正过期时间；REST、SSE、`/metrics` 走同一个鉴权函数；注册改为待审批；`/auth/config` 公开开关供前端判断 | M |
| 用户管理 | 响应脱敏；重置密码走请求体；去掉"删除"只留禁用；保护最后一个管理员；可在编辑时管理团队成员关系 | S |
| 角色与权限 | 权限码和角色预设写进代码；单一鉴权入口；删除四张旧表 | M |
| 团队与成员 | 团队增删改、成员管理接口与页面；顶栏团队切换器；资源补 `team_id` 并回填 | L |
| 个人资料 | 可改资料和密码；最近登录；API Token；个人 Git 凭据并入统一凭据表 | S |
| 登录日志 | 补迁移、失败原因枚举、保留期；并入"安全审计"页 | S |
| 操作审计 | 服务层显式记录，与业务同事务；记录结果和变更前后的值；拒绝也记；CI 检查每个写接口都声明了审计动作；分页、筛选、导出 | M |
| API Token | 新增；可限定团队和权限范围；内置 `metrics:read` | S–M |
| SSO | V3 不做，只预留字段 | — |

### 6.2 项目、代码与爬虫

| 功能 | 做什么 | 量 |
|---|---|---|
| 项目 | 承载代码源；详情页成为主工作台（代码、版本、爬虫、设置）；删除时级联停用调度、停止任务、清理代码 | M |
| 代码版本 | 新增不可变代码包；每次运行钉住版本；发布与回滚 | L |
| Git 同步 | 控制面每个项目只保留一个裸镜像，不保留工作区；"同步"= fetch → 解析提交 → 打包 → 生成版本；后台作业；可选自动同步 | M |
| 上传 | 每次上传生成一个新版本；流式落盘；安全解压；同时支持 CI 用 API Token 上传 | M |
| 爬虫 | 由版本自动发现；统一运行命令；平台侧只保留启停、默认参数、并发上限、超时、重试策略 | L |
| 运行参数与密钥 | 结构化三类参数、四层合并、密钥表；界面用键值表格并预览最终命令 | M |
| 代码浏览 | 按版本只读浏览；删除写文件接口 | S |
| Git 凭据 | 合并为单表，绑定团队与主机；爬虫不再复制凭据 | M |
| 项目模板 | 新建项目时由 Agent 执行 `crawlo startproject` 生成第一个版本 | S |
| 删除 | 项目版本表、环境配置表、项目文件接口、部署模块、Git 写操作、`entry_file` 与命令推断 | S |

### 6.3 运行与观测

| 功能 | 做什么 | 量 |
|---|---|---|
| 运行入口 | 合并为 `POST /runs`；旧接口保留一个版本作别名 | M |
| 状态机 | 统一转换入口、心跳超时回收、指令通道 | L |
| 暂停 / 恢复 | 单机删除；分布式走 `crawlo cluster` | S |
| 断点续爬 | 见 5.7 | M |
| 重试 | 手动重跑完整复制参数并关联原运行；自动重试默认关闭 | S + M |
| 列表与详情 | 统一分页和筛选；详情页分区：概览、时间线、指标、日志、worker、历史对比 | M |
| 日志 | 见 5.6 | L |
| 指标 | 见 5.6 | M |
| 调度 | 见 5.5；界面补运行预览、时区、重叠策略、超时 | L + M |
| 分布式运行 | `run_worker`、集群连接（团队级加密保存 Redis 地址）、`crawlo cluster` 控制、死信页、运行中增加 worker | L |
| 仪表盘 | 按团队和时间范围的汇总接口；趋势图；去掉容器和部署卡片 | S–M |
| 告警 | 见 5.6；渠道管理界面 | L + M |
| 结果预览 | V3.0 不做，用各管道的入库统计替代 | — |

### 6.4 服务器、Agent 与平台运维

| 功能 | 做什么 | 量 |
|---|---|---|
| 服务器 | 与节点合并；人工状态与 Agent 状态分离；排空和维护真正生效；有活跃任务时不能删除 | M |
| Agent 协议 v1（服务端） | 见 5.2；契约测试覆盖重复领取、响应丢失、乱序事件、日志重叠与空洞 | L |
| Agent v1 | 见 5.3 | L |
| 管理通道 | 安装、升级、卸载、诊断，改为后台作业；一次性注册令牌；另提供一行安装命令（无 SSH 场景） | M |
| 运行环境 | 环境缓存与版本钉住；官方 runner 镜像（含浏览器变体）；Docker 运行时 | M + M |
| 本机 Agent | 取代本地执行器 | S |
| 平台部署 | compose 与镜像重做；`/livez`、`/readyz`；启动时迁移版本落后则拒绝服务；nginx 上传上限、SSE 与长轮询超时 | M |
| 备份与升级 | 一条命令备份数据库、代码包和密钥指纹；恢复时校验；每版给出最低兼容的 Agent 版本 | S |
| 删除 | SSH、Docker、本地三个执行器与注册表；`spider-runner/run_spider.py`、`docker/spider-runner/`；MinIO 配置与依赖；`task_state_store` 的 Redis 分支 | S |

### 6.5 横切

| 项 | 做什么 | 量 |
|---|---|---|
| 迁移基线 | 合并两个 head，重建 baseline；CI 加"空库升级到最新"；启动时不再 `create_all` | M |
| API 层 | 同步路由；业务下沉 services；统一分页和错误格式；显式脱敏响应模型 | 随各功能 |
| 测试 | 进程内 pytest；每个接口一条越权用例；状态机竞态、调度、reaper；Agent 协议契约测试；真实 Crawlo 1.8 端到端 | L |
| 前端 | 权限指令 `v-can`；团队切换；列表分页与远程搜索；错误提示去重；拆分大组件；按需引入 | L |
| 文档 | 更正与代码不符的"已完成"标注；模块文档随功能重写 | S |

## 7. 分阶段计划

每个阶段结束都可以发版。

### P0 止血版（2.x，约 1.5 周）

目标：堵住严重漏洞，在 Crawlo 1.8 下能跑通单机任务，compose 能起来。不改数据模型。

- **安全**：
  - 本地执行器默认关闭，子进程环境变量白名单（S1）；
  - 项目、爬虫、任务、日志、调度、文件、Git 的访问加归属校验（S2 最小版）；
  - 解压拒绝链接（S3）；Git URL 白名单与 `--`（S4）；
  - 文件路径改用 `realpath` 判断，禁止 `.git`、空路径（S5）；
  - 不再返回节点令牌，Agent 接口校验任务归属（S6）；
  - 响应脱敏；审计读接口加管理员校验；默认管理员强制改密；密钥强度校验。
- **依赖**：升级 fastapi、python-multipart、cryptography，换 PyJWT，Python 3.12。
- **Crawlo 1.8**：四个执行器统一用 `python -m crawlo.cli run <spider>`；新建爬虫入口文件默认留空；删除泄露凭据的 `examples/`，并轮换那些凭据。
- **可用性**：
  - 读日志不再阻塞（R1）；
  - 超时可配置并真正下发；
  - 间隔调度加锚点；
  - 告警事件名与规则类型对齐；
  - 代理 `/ws`，同时修前端"连上后不再轮询远程任务日志"的逻辑，修无限重连。
- **部署**：compose 能启动（密钥、迁移、初始化、健康检查、上传上限）；去掉数据库和 Redis 的端口映射与默认口令。
- **清理**：删除部署模块、项目文件接口、项目版本接口、日志采集死代码；隐藏"空模板"和无效的"超时 / 重试次数"表单项。

### P1 基座（约 3 周）

- 迁移基线重建。
- 认证加固；团队与成员模型、权限码、统一鉴权入口；回填 `team_id`。
- `run` 模型与迁移；状态转换统一入口；心跳超时回收。
- `code_revision` 与代码包存储。先让每次派发前自动把当前目录打成一个版本，行为与现在兼容，但已经可复现。
- 进程内测试框架。

### P2 执行面（约 4 周）→ 3.0 beta

- Agent 协议 v1 服务端与契约测试。
- Agent v1：文件日志与重启接管 → 环境缓存与版本钉住 → 本地超时 → 资源上报 → 非 root 双用户。
- 本机 Agent 取代本地执行器；compose 拆出 `scheduler`、`migrate`、`local-agent`。
- 服务器与节点合并迁移；管理通道（安装、升级、诊断）。
- 日志按 offset 上传、SSE、检索与下载；指标改读统计记录；`POST /runs`。
- 前端：服务器列表、任务列表与详情改造。

### P3 项目与代码（约 3 周）

- 项目承载代码源；Git 镜像同步；上传即版本；发布与回滚。
- 构建作业：爬虫自动发现与部署前校验。
- 参数结构化与分层；密钥；凭据合表。
- 代码只读浏览；删除在线编辑和 Git 写操作。
- 前端：项目工作台、运行对话框。

### P4 调度、告警与分布式（约 4 周）

- 调度进程、触发记录、重叠与错过策略、自动重试。
- 事件表与告警引擎、渠道界面。
- 分布式运行、集群控制、死信页；Docker 运行时与官方 runner 镜像。
- 断点续爬。

### P5 治理与收尾（约 2.5 周）→ 3.0 正式版

- 权限码落到每个接口，同一次改动里声明审计动作；团队页面；API Token。
- 仪表盘；前端包体优化与死代码清理。
- 旧执行器默认关闭；仍指向没有 Agent 的服务器的调度自动暂停并列出待办。
- 文档、升级指南、备份恢复演练。

### 3.1 清理

删除旧执行器代码、旧 Agent 接口、`node` 等旧表和旧列（先备份）。可选功能：结果采样预览、出站 Webhook、团队并发配额、用量统计。

**里程碑**：P0（2.x 止血）→ P2 结束发 3.0 beta → P5 结束发 3.0 → 3.1 清理。合计约 18 周（一人）。P1 之后，"执行面"（P2）与"项目与代码"（P3）可以两人并行，约 10–11 周。

## 8. 数据迁移

迁移脚本都带 dry-run 报告，先加列回填、后删除，前五步可回滚。

| 对象 | 办法 |
|---|---|
| 用户与角色 | 原 admin 角色 → 平台管理员；所有启用用户加入现有团队：admin → owner，`user` 角色 → developer，**无角色的自助注册用户 → viewer** |
| 资源归属 | 爬虫、调度、运行的 `team_id` 从项目回填；找不到项目的归到默认团队并输出清单；服务器、凭据、告警渠道留空（全平台共享），行为与现在一致 |
| 项目与爬虫 | 同一旧项目下 Git 地址和分支相同的爬虫，合并为一个 V3 项目；其余各拆成一个项目，命名"旧项目名/爬虫名"。爬虫行原地改造，任务和调度的关联不变 |
| 代码 | 每个现有代码目录的当前内容（含未提交改动）打包为第一个版本，保证不丢代码 |
| 凭据 | 爬虫上的内联凭据按"主机 + 用户名 + 密文"去重后生成团队凭据；个人凭据转成一行 |
| 参数 | 调度和任务里借用其他列存放的参数，迁到新列；解析不了的放进只读的兼容字段 |
| 节点 | Agent 类节点并入服务器，令牌转为哈希后清空明文（旧 Agent 仍可用原令牌）；SSH 类节点转为管理通道；Docker 类节点只留下"可能有 Docker"的标记 |
| 旧执行器 | 3.0 beta 期间用开关保留并提示弃用；3.0 默认关闭；3.1 删除 |
| 令牌 | 发版后所有旧登录 token 失效，用户重新登录一次 |

## 9. 需要决策的点

每项给出建议；确认后计划才能定稿。

| # | 问题 | 建议 | 影响 |
|---|---|---|---|
| 1 | 是否下线在线编辑和 Git 写操作（提交、推送、切分支） | **下线**。现有实现离可用差得远，是多个漏洞的来源，且与不可变版本冲突。改为一键同步 + CI 上传 | 不能再"线上改一行立即重跑" |
| 2 | 是否支持非 Crawlo 爬虫（自定义命令） | **不支持**。老项目中用脚本入口的，迁移期只读兼容，3.1 移除 | 存量脚本入口的爬虫需要改造 |
| 3 | 单机模式的暂停 / 恢复是否保留 | ~~删除~~ **保留**（见 12.1），另提供"停止并保留断点" | — |
| 4 | Docker 运行时代码是否进镜像 | **不进**，只读挂载。改代码不重建镜像 | 与原实现"按代码摘要打镜像"不同 |
| 5 | 无法以 root 安装 Agent 时的单用户模式，能否用于多团队共用的服务器 | **不允许**，只能用于团队自有服务器 | 多团队共用的服务器必须能做双用户或用 Docker |
| 6 | 服务器失联多久判任务丢失；丢失后是否自动重试 | 30 分钟；默认不重试，避免重复采集 | — |
| 7 | 无角色的自助注册用户迁移后降为只读 | 接受，发版前公告，由管理员按需提升 | 这些用户暂时不能运行任务 |
| 8 | 旧项目的拆分与命名规则（见第 8 节） | 按建议执行，迁移前先出 dry-run 清单确认 | — |
| 9 | 数据结果预览 | V3.0 不做，3.1 视 Crawlo 是否提供采样输出再定 | — |
| 10 | 是否先发 P0 止血版 | **是**，立即开始 | — |

## 10. 需要 Crawlo 侧配合

| # | 事项 | 用途 | 时机 |
|---|---|---|---|
| 1 | `crawlo run` 在结束原因为错误时返回非零退出码 | 成败判定 | 1.8.0 前 |
| 2 | `crawlo run --json` 输出结束原因与核心统计 | 成败判定 | 1.8.0 前 |
| 3 | 单机模式周期性写统计快照 | 运行中进度 | 1.8.x |
| 4 | `crawlo cluster state`、`crawlo dead-letter list / stats` 支持 `--json` | 集群状态与死信页 | 1.8.x |
| 5 | 通知系统增加通用 webhook 渠道 | 运行时告警汇入平台 | 1.8.x |
| 6 | 确认 SIGTERM 路径下是否保存检查点 | 断点续爬 | 1.8.x |
| 7 | 可用 `-s` 开启的条目采样输出 | 结果预览（3.1） | 以后 |

第 1、2 项不做的话，平台只能靠读统计文件兜底判断成败。

## 11. 不做的事

- 模板市场、成本核算、浏览器池与代理池管理（属于 Crawlo 侧）。
- 任务依赖与工作流（A 成功后触发 B）：需要时用运行结束事件的 webhook 在外部拼接。
- 日志全文检索引擎、结构化日志、数据存储与导出。
- LDAP；SSO 只预留字段。
- 国际化：V3 只要求新代码的后端错误带错误码。

## 12. 实施修订（2026-12-15）

P0–P5 完成后，按本计划逐条对照代码复核（两路独立只读审查）。结论：主干按计划落地；下面记录与原计划不同的决定、发版前补修的问题，以及移出 3.0 的事项。

### 12.1 接受的调整（代码为准，正文据此理解）

| 原计划 | 实际 | 理由 |
|---|---|---|
| scheduler 单活，DB 租约（3.2） | 可多活：`SELECT … FOR UPDATE SKIP LOCKED` + 条件 UPDATE 占槽 + 运行槽位唯一键 `(schedule_id, scheduled_for, attempt)` | 不需要租约续期与切换，多副本不会重复触发；compose 仍只起一个副本 |
| 爬虫发现由 Agent 在隔离环境跑 `crawlo list --json`（4.2、P3） | 控制面对代码包做 AST 静态解析，不执行用户代码，不依赖 Agent | 更安全、无需构建环境；代价是运行时动态注册的爬虫发现不了，可在项目下手工登记爬虫名 |
| 日志上传前按值掩码（4.2） | 读取时掩码：日志查询、下载、SSE 输出时把密钥值替换为 `******`，磁盘原始日志不改 | 保持 offset 与原始字节一致；原始日志只在服务器与控制面卷上，按卷权限保护 |
| 新增 QUEUED / PREPARING 状态（5.1） | 用 PENDING + `claimed_at` 是否为空区分排队与准备 | 不扩状态枚举，前端与告警无需适配 |
| 单一 `authorize` 入口配合 `get_owned` / `scope_query`（4.1） | 按资源拆开的 `get_*_for_user` / `scope_*`（`core/access.py`），每个接口用 `@requires` 声明权限并有覆盖测试 | 语义相同，便于逐资源处理 404/403 |
| 删除单机暂停（决策 3） | 保留 SIGSTOP 暂停；暂停期间超时计时冻结、心跳上报 paused、超过 `RUN_PAUSE_MAX_SECONDS` 自动停止 | 有实际使用场景；分布式仍用 `crawlo cluster pause` |
| `task_instance` 改名为 `run`（4.3） | 表名不变，模型别名 `Run` | 改表名涉及全部外键与旧接口，收益小；3.1 再定 |

### 12.2 发版前补修（复核发现，均已修复，见 CHANGELOG「发版前补修」与 P5 升级须知第 7 节）

- 项目更换 `git_url` 时不复核已绑定 Git 凭据的作用域与主机，同步时也不校验，凭据可被发往任意主机（A.2 只修了一半）。
- 删除项目不级联：调度仍触发、爬虫仍可运行（B.3）。
- 调度触发的占槽、建运行、写触发记录不在同一事务，崩溃会丢一次触发。
- 旧 Agent 协议与旧节点周期任务不受 `LEGACY_EXECUTORS` 控制；旧 Agent 令牌明文存储（第 8 节）。
- API 仍可新建脚本入口爬虫（决策 2）。
- 单用户隔离的服务器未在界面提示"任务与 Agent 同权限"，且可设为共享（决策 5）。
- `run_count` / `success_count` 等累加列仍在写；`runtime_alert` / `dead_letter` 告警规则没有数据来源。
- 项目同步、服务器安装等作业跑在 API 进程线程里，重启后卡在运行中。
- 存量项目拆分合并缺 dry-run 清单（决策 8）；找不到项目的资源没有输出清单。
- 若干前端残留：无效的"使用最新代码"开关、坏的"查看令牌"按钮、`/ws` 代理、下拉框 `limit: 1000`。

### 12.3 移出 3.0

| 事项 | 去向 |
|---|---|
| API 路由同步化（`async def` → `def`，R2） | 3.0.x |
| 停止指令随 claim 响应下发（当前随心跳，最长约 15 秒） | 3.0.x（已完成：协议 6.4，进程内唤醒 + 轮询兜底） |
| 分布式 worker 默认打散到不同服务器；运行中进度（读 Redis 或 Crawlo 周期快照） | 3.0.x（打散已完成：`DISTRIBUTED_SPREAD_WAIT_SECONDS`；运行中进度未做） |
| 缺统计记录时的成败判定（当前只看退出码） | 3.0.x，待 Crawlo 侧第 10 节 #1、#2 |
| `crawlo startproject` 项目模板、预览最终命令 | 3.0.x（已完成：`POST /projects/from-template`、`POST /runs/preview`） |
| Agent 自升级与失败回滚；任务以另一用户运行（双用户）、cgroup v2 | 3.1 |
| 运行中增加 worker | 3.1 |
| 审计导出、登录日志保留期与并入安全审计页、按 IP 登录限流 | 3.1 |
| 项目 `(team_id, name)`、爬虫 `(project_id, name)` 数据库唯一约束（当前应用层查重） | 3.1（需先清理存量重名） |
| 代码包存储抽象（日志已有 `LogStore`） | 有多实例需求时 |
| 默认钉住 Crawlo 版本、默认压缩已结束的运行日志 | 1.8.0 正式版发布后设默认值 |

### 12.4 3.1 清理补充

在第 7 节"3.1 清理"之外补充：无调用方的 `GitService` / `FileService` 写方法、`task_state_store.py`、`upload_service.py`、`crawlo_distributed_adapter.py` 中的死代码、`crawlo_metrics` 的正则兜底、旧爬虫代码目录 `uploads/project_*/spider_*`（删除爬虫 / 项目时不清理，R11）、`/spiders/{id}/git/status|branches` 在旧代码目录上执行 git 的分支、`backend/Dockerfile` 中旧 `crawlo_agent.py`、`role` / `user_role` / `permission` / `role_permission` 旧表。另：`p3_code` 已删除 `project_version` 与 `environment_config` 两张表（P0 起无读写），升级前必须备份。

---

## 附录 A：问题清单（整体评估）

### A.1 安全：严重

| # | 问题 | 位置 |
|---|---|---|
| S1 | 本地执行器在控制面进程环境里运行用户代码，`os.environ.copy()` 继承 `JWT_SECRET_KEY`、`CREDENTIAL_ENCRYPTION_KEY`、`MYSQL_PASSWORD`，并使用后端 venv 的解释器 | `services/local_executor.py:104-111,174-182`，`task_service.py:109-115` |
| S2 | 没有任何团队隔离：所有接口只校验"已登录"，`require_permission` 没有被调用；任何用户都能读写、运行、删除他人的项目、爬虫、任务、日志、调度 | `api/v1/*` 全部；`core/dependencies.py:82` |
| S3 | TAR 解压不拒绝符号链接或硬链接，之后 `copytree` 会跟随链接，可在控制面任意读写文件 | `api/v1/spiders.py:759-783` |
| S4 | Git URL 不校验，命令中没有 `--`；以 `-` 开头的 URL 会被 git 当作选项执行；pull/push 允许 `file://` 读取其他仓库 | `spiders.py:163,580,640`，`git_service.py:246,271` |
| S5 | 文件 API 可以写 `.git/hooks`、`.git/config`，之后 commit/status 会执行其中的命令 | `file_service.py:51-68`，`git_service.py:209-237` |
| S6 | 节点详情接口向任何用户返回 `agent_token`；Agent 接口不校验任务归属，可下载任意代码、篡改任意任务的状态和日志 | `api/v1/nodes.py:213-232`，`api/v1/agent.py:313-419` |

### A.2 安全：高

- 共享凭据池可以被任意用户引用，并通过把 URL 指向自己的主机外发出去（`spiders.py:164-176`）。
- 列表、创建等接口直接返回 ORM 对象，泄露凭据密文；用户列表泄露 `password_hash`（`spiders.py:73`，`users.py:61`）。
- `.env.example` 带有公开已知的默认密钥，且能通过启动校验；`DEBUG=true` 会让所有校验退化为只打 WARNING。
- 远程 Docker 只支持不带 TLS 的 2375 端口。
- docker-compose 把 MySQL（`root123`）和 Redis（无密码）映射到宿主机端口，源码以可写方式挂载进容器。
- 依赖有已知漏洞：fastapi 0.109 / starlette、python-multipart 0.0.6、python-jose 3.3.0、cryptography 41；npm audit 报 9 个 high。

还有 10 条中危、9 条低危（WebSocket 只做基本鉴权且 token 放在 URL、SSH 主机密钥校验不一致、默认 admin/admin123 等），详见评估记录。

### A.3 正确性与可靠性

| # | 问题 | 实测 / 证据 |
|---|---|---|
| R1 | 读取运行中 Local 任务的日志会阻塞整个服务（`stdout.read()` 读到 EOF，而路由是 async） | 对睡 25 秒的任务调 `/logs`：21 秒后才返回，`/health` 同时被卡住 20 秒 |
| R2 | 113 个 `async def` 路由里使用同步 SQLAlchemy，吞吐实际串行 | `api/v1/*` |
| R3 | 分布式模式不可用：`UnboundLocalError`、缺 import（500）；`--settings x.ini` 不是 Crawlo 的参数，且 INI 写在控制面本机 /tmp，远端节点上不存在 | `task_service.py:131,234`，`crawlo_settings.py` |
| R4 | 配置 Redis 后，`heartbeat()` 没有调用方，reaper 会把运行超过 3 分钟的任务全部判为失败 | `task_state_store.py:107,125` |
| R5 | 重启后的僵尸任务只修了一半：对账只在启动时执行一次，无人接管存活进程；并发守卫不排除僵尸任务（A3 未实现） | `main.py:123`，`scheduler_service.py:231` |
| R6 | 多实例调度：备节点不重试抢锁；调度变更只热更新到收到请求的那个进程；锁连接没有保活；幂等键带微秒，跨实例无法去重 | `scheduler_service.py:87,243` |
| R7 | 停止的兜底逻辑无条件写 CANCELLED，真实进程或容器继续运行；PAUSED 状态的任务停不掉 | `execution.py:271`，`websocket.py:199`，`spiders.py:359` |
| R8 | Agent 每 2 秒上报最近 200 行日志，服务端追加写入，导致重复和丢行；输出保留在内存且没有上限；没有超时，离线后的任务也不会收敛 | `agent/crawlo_agent.py:311`，`api/v1/agent.py:146` |
| R9 | 超时配置不生效（`Schedule.timeout_seconds` 是死字段）；远程监控遇到一次瞬时网络错误就判任务失败 | `scheduler_service.py:253`，`docker_executor.py:452`，`ssh_executor.py:976` |
| R10 | alembic 有两个 head，空库 `upgrade head` 失败；启动时 `create_all` 掩盖了模型与迁移的漂移 | `alembic heads` |
| R11 | 资源泄漏：删除爬虫或项目不清理代码目录；日志没有大小上限；Agent 代码缓存从不清理 | — |
| R12 | 死代码：`log_collector.py`、`deploy_service` 加 Deploy/Container（与执行链路脱节）、`docker/spider-runner/`（构建必然失败）、`upload_service` 中不安全的 `extractall` | — |

### A.4 与 Crawlo 1.8 的适配

| # | 问题 | 影响 |
|---|---|---|
| C1 | 四种执行器默认执行 `python run.py`，不带爬虫名；1.8 的 `run.py` 不带参数时只列出爬虫，并以退出码 0 结束 | 1.8 生成的项目全部显示"成功、0 条数据" |
| C2 | SSH 的探测与兜底命令 `python -m crawlo`、`python -m crawlo.crawler run` 在任何版本都不存在 | SSH 永远不会走 crawlo 分支（1.7 下同样是坏的） |
| C3 | 通过 `--settings x.ini` 注入分布式配置无效；`PROJECT_NAME=proj:spider` 会导致键名重复叠加 | 分布式从未生效 |
| C4 | 示例项目导入 `crawlo.config`、`crawlo.network`、`crawlo.bot`，这些在 1.8 已不存在，settings 导入失败直接终止；**示例 settings 提交了真实的 MySQL 密码、钉钉 webhook 与加签密钥、手机号** | 示例不可用；凭据需要轮换 |
| C5 | crawlo 版本没有统一钉住：Docker 钉 1.7.3，SSH、Agent、spider-runner 不钉版本 | 1.8 发布后会出现 1.7 与 1.8 的 worker 混跑 |
| C6 | 指标靠 4 份日志正则解析：errors 恒为 0（日志格式不匹配）；`LOG_LEVEL=WARNING` 时全部指标为 0；运行超过 60 秒时取到的值最多滞后 60 秒 | 指标不可信 |
| C7 | 只看退出码判断成败；Crawlo 在 `reason=error` 时退出码仍是 0 | 失败任务被记为成功 |
| C8 | 用 SIGSTOP 暂停分布式任务会触发 failover | 暂停会打乱集群状态 |
| C9 | 1.8 只从当前目录向上查找 `crawlo.cfg`；平台以仓库根目录作为 cwd | 嵌套目录结构的项目找不到配置 |

### A.5 前端

- **高**：开发环境的 vite 和部署用的 nginx 都没有代理 `/ws`，实时日志实际不可用，只能退回 3 秒轮询。WebSocket 关闭后会无条件重连，离开页面、任务结束、鉴权失败时都停不下来；带 token 的 URL 会打到控制台。
- **中**：
  - 任务状态接口不返回指标，详情页的指标永远不刷新；
  - 节点连接测试失败时弹绿色"成功"提示；
  - 下拉框请求 1000 条，被后端上限 200 静默截断；
  - 调度、告警、审计三个列表没有分页；
  - 登录时密码错误被提示为"登录已过期"；
  - 有 43 处重复的错误提示；
  - 重置密码时明文出现在 URL 中。
- **低**：主包 1 MB（Element Plus 全量引入）、highlight.js 全量引入；死代码（echarts 和 monaco 依赖未使用、18 个没有调用方的 API 函数）；`Nodes.vue` 有 1323 行。

## 附录 B：第二轮评估的新发现

### B.1 节点、Agent 与部署

| # | 问题 | 位置 |
|---|---|---|
| N1 | Agent 的长轮询实际只挂 1 秒：`long_poll=1` 被当成秒数；无任务时不休眠。每个 Agent 约 0.5 次请求每秒，并几乎常驻占用一个数据库连接（连接池只有 10 个） | `agent/crawlo_agent.py:144,509-524`；`api/v1/agent.py:263,310` |
| N2 | 无输出的任务停不掉：`readline()` 一直阻塞，检查停止标记的分支走不到 | `agent/crawlo_agent.py:312-343` |
| N3 | 维护和排空状态在 60 秒内被后台健康检查和 Agent 心跳冲掉 | `node_service.py:427`；`api/v1/agent.py:234` |
| N4 | 排空只对 Docker，且只查死代码才会写入的表；对 SSH 和 Agent 节点会卡在排空中 | `node_service.py:466-504` |
| N5 | 健康检查对 Docker 节点探的是 22 端口 | `node_service.py:85,420-421` |
| N6 | 删除节点或服务器不检查运行中的任务；有历史任务时外键会让删除直接报错 | `node_service.py:566-576`；`server_service.py:115-127` |
| N7 | 批量部署 Agent 在 async 路由里同步执行，每台最多等 90 秒，期间整个 API 被卡住 | `api/v1/servers.py:57-70` |
| N8 | 重新部署不会升级 Agent：对已运行的服务不重启 | `agent_deploy_service.py:147-150` |
| N9 | Agent 以 root 运行，令牌明文写在启动命令行里；任务子进程继承全部环境变量 | `agent_deploy_service.py:79-93` |
| N10 | 一键部署硬性依赖 root SSH 和 systemd；不校验远端 Python 版本 | `agent_deploy_service.py:52-71` |
| N11 | Agent 从不上报资源，Agent 节点的 CPU、内存、磁盘永远是 0 | `agent/crawlo_agent.py:101-128` |
| N12 | 依赖安装失败被吞掉，仍打印"安装完成"并继续运行 | `agent/crawlo_agent.py:477-498` |
| N13 | 环境缓存的有效性标记是 Agent 版本而不是 crawlo 版本；项目依赖每个任务重装一次 | `agent/crawlo_agent.py:386-493` |
| N14 | 代码摘要算的是路径、大小、修改时间，不是内容；领取和下载各算一次；Agent 缓存写入非原子 | `api/v1/agent.py:112-135,301,356-367` |
| N15 | 任务输出用管道，Agent 重启即杀掉全部任务，且无人回报 | `agent/crawlo_agent.py:203,290-300` |
| N16 | 领取即置运行中，没有租约；Agent 领取后崩溃，任务永久运行中 | `api/v1/agent.py:280-289` |
| N17 | 每个运行中的任务每秒调一次状态接口查停止标记 | `agent/crawlo_agent.py:319-320` |
| N18 | 服务器探测写死 22 和 2375 端口；没有端口、团队、并发槽字段 | `server_service.py:150,173-176` |
| N19 | 镜像按代码摘要缓存，改一行代码就重建并重装依赖；兜底镜像没有任何地方构建 | `docker_executor.py:41-204` |
| N20 | docker-compose 按现状起不来：密钥校验直接报错退出 | `docker-compose.yml:15`；`core/config.py:109-114` |
| N21 | compose 的其他问题：镜像里没有 curl，健康检查恒失败；不跑迁移也不建管理员；MinIO 只有配置；库名与备份脚本不一致 | `docker-compose.yml`；`backend/Dockerfile` |
| N22 | nginx 没设上传上限（默认 1 MB，传代码包会被拒），没有 TLS 和超时配置 | `frontend/nginx.conf` |
| N23 | `start-dev.sh --local` 指向不存在的文件；迁移失败被吞掉 | `start-dev.sh:31,201` |
| N24 | 备份只导数据库，不含代码、日志和凭据加密密钥；只恢复数据库时全部凭据解不开 | `scripts/backup_database.sh` |

### B.2 运行与观测

- **告警规则基本不触发**：任务失败和超时发布的事件名是 `failed` / `timeout`，规则类型是 `task_failed` / `task_timeout`，引擎按名字相等匹配，永远对不上（`task_updater.py:100`，`alert_engine.py:52`）。连续失败和成功率没有任何地方发布事件。实际能发出去的只有旧的全局 webhook。
- **通知渠道没有界面**，只能用 API 创建。
- **非 Agent 任务有 1 小时硬超时**，用户改不了；Agent 任务则完全没有超时（`task_service.py:272`）。
- **修好 `/ws` 代理后，远程任务的日志反而不再刷新**：实时推送只有本地执行器在做，而前端连上后会停止轮询。
- **间隔调度每次重启或编辑都重置相位**（`scheduler_service.py:202`）。
- **"立即执行"被并发守卫拦截时仍返回成功**（`api/v1/schedules.py:467-468`）。
- **重试丢失参数、环境变量、超时**，与原任务没有关联（`api/v1/execution.py:606-641`）。
- **停止 Agent 任务只写标记就返回成功**；Agent 离线时任务永远运行中；排队中的任务被标记后仍会被领取。
- **日志的级别和时间过滤在截取末尾 N 行之后才做**，等于只在最后 N 行里搜。
- **仪表盘的成功率是全量历史口径**，"容器"和"部署"统计来自死表。

### B.3 项目与代码

- **实测**：文件接口能读到相邻爬虫的目录；重命名能把文件移出代码目录；删除时路径留空会删掉整个代码目录。
- **实测**：远程有新提交时"落后"仍为 0；看不到远程新建的分支；拉取遇到未提交改动或冲突后没有放弃的入口。
- 推送时带凭据的地址会被写进 `.git/config`（`git_service.py:246`）。
- 压缩包和 Git 克隆都只能做一次，目录非空即拒绝，平台没有清空入口。
- 编辑爬虫时只要开着调度开关就会新建一条调度，没有更新分支（`SpiderFormDialog.vue:692-715`）。
- 软删除项目后，其下的爬虫仍可运行，调度仍会触发。

### B.4 账号与治理

- 自助注册的用户没有角色，却拥有全部非管理员能力。
- 签发后的 token 无法吊销；改密后旧 token 仍有效；按库的行为推断，有效期实际约 32 小时而不是 24 小时。
- 用户名不存在的登录失败会原样记录用户输入；用户误把密码填进用户名框时，密码会明文留在库里。
- 容器部署下不会运行初始化脚本，很可能没有任何管理员账号。
- 管理员可以通过更新接口禁用自己或摘掉自己的管理员角色，系统可能失去最后一个管理员。
