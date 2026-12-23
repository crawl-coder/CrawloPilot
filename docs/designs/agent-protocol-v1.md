# Agent 协议 v1

状态：**定稿（P2 服务端已实现）**。服务端实现：`backend/app/api/agent_v1/routes.py`（路由）、
`backend/app/services/agent_v1.py`（逻辑）；契约测试：`backend/tests/test_agent_protocol_v1.py`。
来源：`docs/v3-refactor-plan.md` 4.4（服务器模型）、5.1（状态机）、5.2（协议）、5.3（Agent 本机）、附录 B.1（N1–N24）。

本文是新版 Agent 的实现依据：字段、类型、状态码、重试语义以本文为准；本文与实现不一致时以契约测试为准并修正本文。
本文没有写明、实现时又必须做决定的地方，统一列在第 15 节"待定"，不要自行猜测。

---

## 1. 总览

- 传输：**HTTPS + JSON + 长轮询**。Agent 只发起出站请求；不使用 WebSocket。
- 前缀：`/api/agent/v1`（协议主版本在 URL 里）。
- 鉴权：节点令牌（Bearer），与用户 JWT / API Token 完全独立。
- 控制面无状态：每个请求独立，多实例可并存；长轮询等待期间不持有数据库连接。

| 方法与路径 | 用途 | 鉴权 | 版本门槛 | 幂等 / 重试 |
|---|---|---|---|---|
| `POST /enroll` | 注册令牌换节点令牌 | 注册令牌 `cpe_` | 是 | 首次 hello 前同一 `agent_id` 可重试（每次重新签发） |
| `POST /hello` | 每次守护进程启动：版本、能力、槽位、本机全部运行 | 节点令牌 | 是 | 可重试 |
| `POST /heartbeat` | 资源、槽位、本机全部运行、指令确认；响应带指令、清理、排空 | 节点令牌 | 是 | 按 `seq` 丢弃乱序 |
| `POST /runs/claim` | 长轮询（≤25 s）领取一个运行 | 节点令牌 | 是 | 响应丢失时原样重发同一 `(run_id, attempt)` |
| `GET /artifacts/{sha256}` | 下载代码包（Range、ETag） | 节点令牌 | 否 | 天然幂等 |
| `POST /runs/{run_id}/events` | 状态事件 | 节点令牌 | 否 | 按 `(run_id, attempt, seq)` 去重 |
| `PUT /runs/{run_id}/logs?attempt=&offset=` | 日志分块 | 节点令牌 | 否 | 按字节 offset 幂等 |
| `POST /token/rotate` | 轮换节点令牌 | 节点令牌（含宽限期内旧令牌） | 否 | 响应丢失可用旧令牌重试 |
| `GET /releases/{version}` | 下载 Agent 发布包 | 节点令牌 | 否 | 天然幂等 |

另有一个**管理接口**（用户 JWT，需要 `platform:nodes`）：`POST /api/v1/servers/{server_id}/enroll-token`（第 4.1 节）。

---

## 2. 生命周期

```text
安装 ──► enroll（一次）──► 保存节点令牌 ──► 守护进程启动
                                              │
                                              ▼
                              hello（每次启动，上报本机全部运行）
                                              │
                    ┌─────────────────────────┼──────────────────────────┐
                    ▼                         ▼                          ▼
          heartbeat 循环（15 s）     claim 循环（长轮询）         每个运行：
          上报资源/运行/确认          有空槽且未排空时调用         下载代码包 → 准备环境 → 启动
          执行 commands / kill_runs   领到后立即 accepted          → events / logs 上报
```

- `agent_id`：每个安装生成一次（建议 `uuid4().hex`，8–64 位 `[A-Za-z0-9._:-]`，以字母或数字开头），持久化，重装才变。
- `boot_id`：守护进程每次启动新生成（建议 `uuid4().hex`，8–64 位）。heartbeat 的 `boot_id` 必须等于最近一次 hello 的值，否则 409 `hello_required`。
- 守护进程重启**不影响运行中的任务**（任务输出直接写文件、独立进程组，计划 5.3）；重启后扫描本机运行目录接管，在 hello 的 `runs` 里全部上报。

---

## 3. 通用约定

### 3.1 请求头

| 头 | 何时必需 | 说明 |
|---|---|---|
| `Authorization: Bearer <token>` | 全部端点 | enroll 用注册令牌 `cpe_...`；其余用节点令牌 `cpn_...` |
| `X-Agent-Version: <semver>` | `heartbeat`、`runs/claim` 必需；其余建议都带 | Agent 版本，如 `1.0.0`。heartbeat 缺省时按最近一次 hello 上报的版本判定 |
| `X-Agent-Protocol: 1` | 建议都带 | 出现且不等于 1 → 426 `protocol_unsupported` |
| `X-Request-Id` | 可选 | 1–64 位 `[A-Za-z0-9._-]`；服务端沿用并在响应头 `x-request-id` 回传，便于对日志 |
| `Content-Type` | 有请求体时 | JSON 端点 `application/json`；日志端点 `application/octet-stream` |

### 3.2 数据类型

- JSON，UTF-8。整数 ID（`run_id`、`server_id`）是 64 位整数。
- **服务端时间**（`server_time`、`claimed_at`、`expires_at` 等）：ISO 8601，**无时区后缀，UTC+8**（沿用平台现状）。Agent 不得用它做本地超时判定，只用于展示与估算时钟偏差。
- **Agent 时间**（事件的 `at`）：建议带时区的 ISO 8601；服务端原样保存（≤40 字符），不参与判定。
- 时长一律为**秒**（整数），字段名以 `_s` 结尾。

### 3.3 大小限制

| 项 | 限制 |
|---|---|
| 日志单块 | `AGENT_LOG_CHUNK_MAX_BYTES`（默认 1 MiB），超过 413 |
| 单任务日志 | `AGENT_RUN_LOG_MAX_BYTES`（默认 200 MiB），超出部分丢弃并标记截断（8.4） |
| 一次 events 请求 | 1–100 条事件 |
| heartbeat `acks` | ≤1000 条 |
| `slots_total` | 0–1024 |

### 3.4 错误响应与状态码

协议错误的响应体：

```json
{"code": "lease_lost", "detail": "任务已是终态 success", "run_status": "success"}
```

`code` 是机器可读的错误码，`detail` 是给人看的说明，其余字段随错误码不同（见下表）。
请求体校验失败是 FastAPI 的标准 422：`{"detail": [{"loc": [...], "msg": "...", "type": "..."}]}`（没有 `code`）。

| 状态 | `code` | 含义 | Agent 应该 |
|---|---|---|---|
| 400 | `agent_version_required` | 缺 `X-Agent-Version` 且服务端也没有记录 | 修正请求，属于实现缺陷 |
| 401 | `token_missing` / `token_invalid` | 节点令牌缺失、错误、已轮换出宽限期、服务器已删除或已被重新注册 | 停止领取；运行中的任务继续跑、日志落盘；每 60 s 用同一令牌重试 heartbeat；持续失败时提示管理员重新生成注册令牌 |
| 401 | `enroll_token_invalid` / `enroll_token_expired` | 注册令牌错误、已用掉（已 hello）或过期 | 不重试，提示重新生成 |
| 404 | `artifact_not_found` / `release_not_found` | 代码包不属于本服务器的活跃运行 / 发布版本不存在 | 不重试该运行的下载；运行按 env_error 结束（7.6） |
| 409 | `hello_required` | 未 hello，或 heartbeat 的 `boot_id` 与最近一次 hello 不同 | 立即 hello |
| 409 | `agent_id_mismatch` | hello 的 `agent_id` 与注册时不同 | 不重试，需重新注册 |
| 409 | `enroll_token_used` / `agent_id_conflict` | 注册令牌已被另一个 `agent_id` 使用 / 该 `agent_id` 已绑定到其他服务器 | 不重试 |
| 409 | `lease_lost` | 运行不属于本服务器、`attempt` 不符、已终态或未被领取；附 `run_status`（可能为 null） | 停止该运行的事件上报（日志见 8.4），按第 9 节清理 |
| 409 | `log_offset_mismatch` | 日志 offset 超过已接收字节数；附 `expected_offset` | 从 `expected_offset` 重新上传 |
| 410 | `artifact_gone` | 代码包已被回收 | 运行按 env_error 结束 |
| 413 | `log_chunk_too_large` | 单块超限；附 `max_bytes` | 拆小重传 |
| 422 | `agent_id_invalid` 或 FastAPI 校验错误 | 请求体不合法 | 实现缺陷，不重试 |
| 426 | `agent_upgrade_required` / `protocol_unsupported` | 版本低于门槛 / 协议版本不支持；附 `min_agent_version`、`latest_agent_version`、`protocol_version`，前者另附 `release_url` | 见第 11 节 |
| 429 / 5xx / 网络错误 | — | 暂时性失败 | 指数退避重试：1、2、4 … 60 s 封顶，±20% 抖动；请求体原样重发（各端点的幂等保证见第 5 节） |

### 3.5 HTTPS 与代理

- 生产必须 HTTPS；Agent 默认校验证书，允许配置自定义 CA。HTTP 仅限本机或开发环境。
- 控制面前面的反向代理需要：`/api/agent/v1/runs/claim` 读超时 ≥ 35 s；`PUT .../logs` 请求体上限 ≥ `AGENT_LOG_CHUNK_MAX_BYTES`；不要缓冲长轮询响应。
- Agent 侧 claim 的读超时应为 `wait_s + 10` 秒；其他请求 30 秒。

---

## 4. 鉴权

### 4.1 注册令牌（管理员签发）

`POST /api/v1/servers/{server_id}/enroll-token`（用户 JWT，权限 `platform:nodes`，审计动作 `server.agent.enroll_token`）

请求体（可省略）：`{"ttl_seconds": 3600}`（60 – 604800，默认 `AGENT_ENROLL_TOKEN_TTL_SECONDS` = 3600）

响应 200：

```json
{"server_id": 3, "enroll_token": "cpe_<43 位 urlsafe>", "expires_at": "2026-12-15T10:00:00", "enroll_path": "/api/agent/v1/enroll"}
```

- 明文只在这一次响应里出现；库里只存 SHA-256（`server.enroll_token_hash`）。
- 再次生成会覆盖之前未使用的注册令牌。
- 已注册的服务器再生成注册令牌、新 Agent 用它注册后，旧 Agent 的节点令牌立即失效（重装 / 换机的流程）。

### 4.2 节点令牌

- 格式：`cpn_<prefix>_<secret>`；`prefix` 是 10 位小写字母数字，**每台服务器固定，轮换不变**；`secret` 是 43 位 urlsafe base64。
- 存储：`server.token_prefix`（唯一）+ `server.token_hash`（SHA-256 十六进制）。明文只在 enroll / rotate 的响应里出现一次。
- 校验：按 `prefix` 查行 → 对整串令牌做 SHA-256 → 与 `token_hash`（以及宽限期内的 `prev_token_hash`）`hmac.compare_digest`。
- Agent 侧：令牌写入只有 Agent 用户可读的文件（0600），不放命令行、不放环境变量、不传给任务进程（计划 5.3、N9）。

### 4.3 轮换

- 用当前令牌调用 `POST /token/rotate`：签发新令牌；当前令牌进入宽限期（`AGENT_TOKEN_ROTATE_GRACE_SECONDS`，默认 600 s）。
- **新令牌第一次被使用时，旧令牌立即失效**；否则到宽限期结束失效。
- 轮换响应丢失：用旧令牌（仍在宽限期内）再调一次 rotate，会再签发一张新令牌；上一张从未用过的新令牌作废；旧令牌的宽限期不延长。
- Agent 必须先把新令牌原子写盘（写临时文件 → fsync → rename），再用新令牌发下一个请求。
- 何时轮换由 Agent 决定（建议每 30 天一次，或管理员要求时）——见"待定"。

---

## 5. 端点

以下示例省略公共头。所有成功响应都是 200（`artifacts` 另有 206 / 304）。

### 5.1 `POST /enroll`

`Authorization: Bearer cpe_...`

请求：

| 字段 | 类型 | 必需 | 说明 |
|---|---|---|---|
| `agent_id` | string(8–64) | 是 | 见第 2 节 |
| `agent_version` | string(1–32) | 是 | 低于 `AGENT_MIN_VERSION` → 426 |
| `hostname` | string(≤128) | 否 | 记入 `server.labels.hostname` |

响应：

```json
{
  "server_id": 3, "server_name": "bj-crawl-01",
  "token": "cpn_k3j9x0abcd_<secret>", "token_prefix": "k3j9x0abcd",
  "heartbeat_interval_s": 15,
  "protocol_version": 1, "min_agent_version": "1.0.0", "latest_agent_version": "1.0.0"
}
```

幂等与重试：
- 注册令牌有效、尚未被 hello 消耗时，**同一 `agent_id` 重复调用**返回同一台服务器、同一 `token_prefix`，但**重新签发** `token`（之前签发的立即失效）。因此 Agent 只保存最后一次成功响应里的令牌。
- 首次 hello 成功后注册令牌失效（之后再 enroll → 401 `enroll_token_invalid`）。
- 另一个 `agent_id` 使用已被使用的注册令牌 → 409 `enroll_token_used`。
- 注册成功后：从未注册过的服务器 `agent_state` 变为 `offline`（已注册、未 hello；重新注册的服务器保持原值直到 hello）；`boot_id` 清空（必须 hello 才能 heartbeat / claim）。
- 审计：`server.agent.enroll`（操作者类型 agent，不含令牌）。

### 5.2 `POST /hello`

请求：

| 字段 | 类型 | 必需 | 说明 |
|---|---|---|---|
| `agent_id` | string | 是 | 必须等于注册时的值，否则 409 `agent_id_mismatch` |
| `boot_id` | string(8–64) | 是 | 本次启动的 ID |
| `agent_version` | string | 是 | 版本门槛（第 11 节） |
| `protocol_version` | int | 否，默认 1 | 不等于 1 → 426 `protocol_unsupported` |
| `hostname` / `os` / `os_version` / `arch` | string | 否 | 写入 `capabilities`，`os`/`os_version` 同时写 `server.os_type`/`os_version` |
| `capabilities` | object | 否 | 见下 |
| `slots_total` | int(0–1024) | 否 | Agent 配置的并发上限 → `server.slots_reported` |
| `resources` | object | 否 | 同 heartbeat（5.3） |
| `runs` | RunReport[] | 否，默认 [] | **本机全部运行**（第 9 节） |

`capabilities`（已知键；可以多带，服务端原样保存）：

```json
{
  "runtimes": ["venv"],            // 可用运行时：venv | docker；缺省视为 ["venv"]
  "pythons": ["3.10", "3.11"],     // 可用的 Python 版本
  "docker_version": "26.1.4",      // 无 Docker 时省略
  "browsers": ["chromium"],        // 浏览器能力（P2 不参与匹配）
  "isolation": "single_user",      // 任务隔离：single_user（任务与 Agent 同权限）| dual_user（守护用户 + 任务用户）
  "dual_user": false,              // 与 isolation == "dual_user" 一致（兼容字段，计划 5.3）
  "cgroup_v2": true
}
```

`isolation` 必须如实上报（Agent 1.0.x 不切换用户，恒为 `single_user`）。控制面据此：服务器列表 / 详情返回 `isolation`
与 `isolation_shared_conflict`；单用户隔离的服务器**不能设为全平台共享**（`PATCH /servers/{id}/admin` 把 `team_id`
改为 null 时 400，本机服务器除外）；已共享的列入升级待办 `single_user_shared_servers`（计划决策 5）。
单用户模式下节点令牌文件（`<data-dir>/token`，0600）虽在任务运行目录之外、也不进任务环境变量，但任务代码仍可读到。

`RunReport`：

| 字段 | 类型 | 必需 | 说明 |
|---|---|---|---|
| `run_id` | int | 是 | |
| `attempt` | int ≥1 | 是 | 来自 run spec |
| `state` | `preparing` \| `running` \| `paused` \| `stopping` \| `exited` | 是 | Agent 侧状态；`exited` = 进程已结束、事件或日志还没传完 |
| `pid` | int | 否 | 进程组 leader |
| `log_offset` | int ≥0 | 否 | 已被服务端确认的日志 offset（仅诊断用） |
| `paused_s` | int ≥0 | 否 | `state=paused` 时本次暂停已持续的秒数（增量字段，仅诊断；暂停上限以控制面 `paused_at` 为准，见 9.4） |

响应（hello 与 heartbeat 相同的"控制响应"）：

```json
{
  "server_id": 3, "server_name": "bj-crawl-01", "server_time": "2026-12-15T09:00:00",
  "heartbeat_interval_s": 15, "claim_wait_s": 25,
  "admin_state": "active", "drain": false,
  "commands": [ /* 第 9.1 节 */ ],
  "kill_runs": [ /* 第 9.2 节 */ ],
  "limits": {"log_chunk_max_bytes": 1048576, "run_log_max_bytes": 209715200},
  "protocol_version": 1, "min_agent_version": "1.0.0", "latest_agent_version": "1.0.0"
}
```

服务端行为：`agent_state=online`（从 offline / incompatible / upgrading 恢复时写 `server.online` 事件）；`heartbeat_seq` 清空；消耗注册令牌；对账（第 9 节，hello 也计入"连续未上报"次数）。
版本不达标时：`agent_state=incompatible`，返回 426。重试：可重试，无副作用累积。

### 5.3 `POST /heartbeat`

间隔：响应里的 `heartbeat_interval_s`（默认 15 s）。

请求：

| 字段 | 类型 | 必需 | 说明 |
|---|---|---|---|
| `boot_id` | string | 是 | 等于最近一次 hello，否则 409 `hello_required` |
| `seq` | int ≥0 | 是 | 本次启动内单调递增（hello 后从 1 开始） |
| `resources` | object | 否 | 见下；整份覆盖 `server.resources` |
| `slots` | `{"total": int, "used": int}` | 否 | `total` → `server.slots_reported` |
| `runs` | RunReport[] | 否，默认 [] | **本机全部运行**，空数组也要发 |
| `acks` | string[] | 否 | 已执行的指令 `id`（9.1） |

`resources`（已知键；`cpu_count`、`memory_total`、`disk_total` 同时写入 `server.cpu_cores` / `memory_total` / `disk_total`）：

```json
{"cpu_count": 8, "cpu_percent": 37.5, "load1": 2.1,
 "memory_total": 16777216000, "memory_used": 8000000000, "memory_percent": 47.7,
 "disk_total": 500000000000, "disk_free": 200000000000, "disk_percent": 60.0,
 "work_dir_bytes": 1234567}
```

响应：控制响应（5.2），另加 `"stale": bool`。

- `seq` ≤ 本次启动已处理的最大值 → `stale: true`：不更新资源、不处理 `acks`、不对账，但照常返回 `commands`（不返回 `kill_runs`）。
- 401 / 409 见 3.4；版本低于门槛时**不返回 426**，照常处理并在响应里带 `upgrade_required: true`（见第 11 节）。429 / 5xx / 网络错误：**不要重发旧的心跳**，到下一个周期用新的 `seq` 发最新状态。
- 心跳 = 服务器在线证明，也是其上运行中任务的心跳（v1 运行没有单任务心跳）。

### 5.4 `POST /runs/claim`

请求：

| 字段 | 类型 | 必需 | 说明 |
|---|---|---|---|
| `wait_s` | int(0–60) | 否，默认 25 | 长轮询等待；服务端取 `min(wait_s, AGENT_CLAIM_MAX_WAIT_SECONDS=25)` |
| `slots_free` | int ≥0 | 否 | Agent 本地空槽数；省略时只按服务端计数 |
| `holding` | `[{"run_id": int, "attempt": int}]` | 否 | Agent 已持有、**尚未发出 accepted** 的运行（见 6.3） |
| `want_commands` | bool | 否，默认 false | 3.0.x 增量：响应带 `commands`，并在出现新指令时提前返回（见 6.4） |
| `seen_commands` | `[str]`（≤500） | 否 | 3.0.x 增量：Agent 最近已收到的指令 `id`；这些指令不会让长轮询提前返回 |

响应：

```json
{"run": { /* run spec，第 7 节 */ }, "redelivered": false, "drain": false}
```

- 有可领取的运行：立即返回，`run` 非空。一次只返回一个；Agent 仍有空槽时立即再次调用。
- 等到超时仍没有：`{"run": null, "redelivered": false, "drain": false}`。
- 服务器排空中（第 10.2 节）：立即返回 `{"run": null, "redelivered": false, "drain": true}`，Agent 应改为只发心跳，`drain` 变回 false 后再领取。
- 3.0.x：请求带 `want_commands=true` 时，响应另带 `commands`（与心跳响应同一套、同一 `id`，见 9.1、6.4）；此时排空中**不**立即返回，照常等指令，响应 `drain: true`。
- 未 hello：409 `hello_required`。版本不达标：426。
- 重试：网络错误、超时直接再调；若上次其实已经领到（响应丢失），这次会以 `redelivered: true` 返回同一个运行（6.3）。
- 客户端断开时服务端停止等待（不会在断开后继续领取）。
- V3 P4 分布式：一次分布式运行（`mode=distributed`）有 N 个 `run_worker`，每次 claim 只领取其中一个；
  响应里的 run spec 带 `worker_id`（`w0`..`w{N-1}`）与 `worker_index`（见 16 节）。`holding` 的每一项可带可选
  `worker_id`（缺省 `w0`）。

### 5.5 `GET /artifacts/{sha256}`

- `sha256`：run spec 里的 `artifact.sha256`（64 位小写十六进制）。
- 只允许下载**被本服务器某个活跃运行（PENDING / RUNNING / PAUSED / STOPPING 且 `server_id` 是本服务器）引用**的代码包；其他一律 404 `artifact_not_found`（不区分"不存在"与"无权"）。代码包被回收：410 `artifact_gone`。
- 响应：`200`，`Content-Type: application/gzip`，`ETag: "<sha256>"`，`Accept-Ranges: bytes`，`X-Artifact-Sha256: <sha256>`。
- 断点续传：`Range: bytes=<start>-[<end>]` → `206` + `Content-Range`；配合 `If-Range: "<sha256>"` 使用。`If-None-Match: "<sha256>"` → `304`。
- **校验**：`sha256` 是**解压后 tar 流**的 SHA-256（`gzip -dc file | sha256sum`），不是 `.tar.gz` 文件的。Agent 下载完成后必须解压计算并比对；不一致 → 删除缓存重新下载一次，仍不一致按 env_error 结束运行。
- 代码包格式：tar.gz，顶层目录固定为 `code/`；按路径排序、mtime 固定、无符号链接。Agent 解包时**拒绝**绝对路径、`..`、符号链接与硬链接、设备文件。
- 缓存：按 `sha256` 缓存，下载到临时文件 → 校验 → 原子改名（计划 5.3、N14）。

### 5.6 `POST /runs/{run_id}/events`

请求：

```json
{"attempt": 1, "worker_id": "w0", "events": [{"seq": 1, "type": "accepted", "at": "2026-12-15T09:00:01+08:00", "data": {}}]}
```

`worker_id` 为 V3 P4 可选增量字段（缺省 `w0`）：分布式运行按 `(run_id, attempt, worker_id, seq)` 去重，
各 worker 的 `seq` 各自从 1 开始；单机请求可省略。

| 字段 | 类型 | 说明 |
|---|---|---|
| `attempt` | int ≥1 | 来自 run spec |
| `events[].seq` | int ≥1 | 该 `(run_id, attempt)` 内单调递增，Agent 持久化计数器 |
| `events[].type` | 见 8.1 | |
| `events[].at` | string | Agent 本机时间 |
| `events[].data` | object | 按类型，见 8.1 |

响应：

```json
{"results": [{"seq": 1, "result": "applied"}], "run_status": "pending", "desired_state": "run"}
```

`result`：
- `applied`：已应用；
- `duplicate`：该 `(run_id, attempt, seq)` 已收到过（**即使运行已终态也返回 200**，所以 finished 的重发是安全的）；
- `stale`：`seq` 小于已收到的最大 `seq`，记录但不应用；
- `ignored`：记录了，但在当前状态下不产生转换（如对 RUNNING 再报 started）。

处理顺序：服务端按 `seq` 升序逐条处理；某条触发 409 时，之前的已经生效，之后的未处理。
**Agent 必须按 `seq` 顺序串行发送**（同一运行同一时间只有一个 events 请求在途），失败原样重发。
409 `lease_lost`：运行不属于本服务器、`attempt` 不符、已终态（且该事件不是重复）、或未被领取。附 `run_status`。

### 5.7 `PUT /runs/{run_id}/logs?attempt=<int>&offset=<int>[&worker_id=<str>]`

请求体：原始字节（`application/octet-stream`），≤ `AGENT_LOG_CHUNK_MAX_BYTES`。`offset` 是这块数据第一个字节在该运行日志流里的位置。
分布式运行用可选查询参数 `worker_id` 指定 worker（缺省 `w0`），日志分别落在 `run_worker` 对应文件。

响应：`{"next_offset": 1234, "truncated": false}`。规则见 8.4。

### 5.8 `POST /token/rotate`

请求体：空。响应：

```json
{"token": "cpn_k3j9x0abcd_<new>", "token_prefix": "k3j9x0abcd", "prev_token_expires_at": "2026-12-15T09:10:00"}
```

规则见 4.3。审计：`server.agent.token_rotate`。

### 5.9 `GET /releases/{version}`

- `version`：`latest` 或具体版本号。
- P2：返回控制面仓库里 `agent/crawlo_agent_v1.py`（v1 协议的 Agent）的当前文件（`Content-Type: text/x-python`），只有 `latest` 或与该文件 `AGENT_VERSION` 相同的版本号可用，其他 404 `release_not_found`。
- 响应头：`X-Release-Version`、`X-Release-Sha256`（文件内容的 SHA-256）、`ETag: "<sha256>"`。Agent 必须校验 `X-Release-Sha256`。
- 正式的发布包格式、签名、回滚流程见"待定"。

---

## 6. 领取规则

### 6.1 候选

一个运行可以被服务器 S 领取，当且仅当：

1. `status = PENDING` 且 `claimed_at IS NULL`（计划 5.1 的 QUEUED）；
2. **目标匹配**：
   - `task_instance.server_id = S`（创建时指定了服务器），或
   - `server_id IS NULL` 且 `node_id IS NULL` 且 `deploy_mode = agent`（未指定服务器的 Agent 模式运行：`POST /api/v1/runs` 的 `{"any": true}` / `{"labels": {...}}` 目标），且
     `task_instance.target` 若为 `{"labels": {...}}`，服务器 `labels` 必须包含全部键值（值按字符串比较，`agent_v1.target_matches`，在 Python 侧判断）。
   绑定了旧 `node_id` 的运行留给旧 Agent（`/api/v1/nodes/agent/tasks`），v1 不领取；本地 / SSH / Docker 模式的运行也不领取。
3. **团队可见**：`server.team_id IS NULL`（全平台共享）或 `server.team_id = run.team_id`；
4. **能力满足**：运行环境由运行对应爬虫 / 项目的 `runtime` 配置决定（爬虫覆盖项目，缺省 `venv`）：
   `venv` 要求 `capabilities.runtimes` 含 `venv`（缺省 `["venv"]`），且 `runtime.python` 非空时
   `capabilities.pythons` 必须包含该小版本；`docker` 要求 `capabilities.runtimes` 含 `docker`；
5. **有空槽**：`容量 − 本服务器持有数 > 0`，且（若请求带了）`slots_free > 0`。
   - 容量 = `server.slots_total`（管理员设置，>0 时生效）否则 `server.slots_reported`（Agent 上报），都没有时为 1；
   - 持有数 = 本服务器上 RUNNING / PAUSED / STOPPING，加上已领取的 PENDING；
6. **爬虫并发上限**：`spider.max_concurrent > 0` 时，该爬虫已领取或运行中（不含本运行）的数量 < 上限；
7. 服务器不在排空中（第 10.2 节）。

排序：指定了本服务器的优先，其次按 `queued_at`（缺省 `created_at`）、`id` 升序。每次最多看 20 个候选。

### 6.2 原子领取

```sql
UPDATE task_instance
   SET server_id = :S, claimed_at = now, last_heartbeat_at = now, deploy_mode = 'agent'
 WHERE id = :run AND status = 'PENDING' AND claimed_at IS NULL
   AND (server_id IS NULL OR server_id = :S)
```

影响行数为 1 才算领到，否则看下一个候选。MySQL 下爬虫并发计数前 `SELECT ... FOR UPDATE` 锁爬虫行；SQLite 退化为进程内互斥。
领到后：`run_worker` 记 `server_id`、`log_path`；写 `event_outbox(run.claimed)`；状态仍是 PENDING（= PREPARING），等 Agent 的 `started`。
代码版本无法取得（无版本且无法打包、代码包已回收）的运行在领取时直接判 FAILED（`failure_class=env_error`），继续找下一个。

### 6.3 响应丢失与重发

- 领到但**还没有收到该 `(run_id, attempt)` 的任何事件**的运行，视为"未确认"。
- 每次 claim 先检查本服务器的未确认运行：不在请求的 `holding` 里的，原样重发（同一 `run_id`、`attempt`、`claimed_at`，`redelivered: true`）。
- 因此 Agent 领到运行后必须：**先把它记入本地运行表（持久化），再发 `accepted` 事件**；`accepted` 发出前若再次 claim，要把它放进 `holding`。
- 未确认的运行不参与"少报 → LOST"的对账；如果 Agent 一直不确认，由准备超时（`RUN_PREPARE_TIMEOUT_SECONDS`，默认 900 s，自 `claimed_at` 或最近一次 `preparing` 事件起算）判 FAILED(`prepare_timeout`)。

---

### 6.4 指令随 claim 下发（3.0.x 增量，向后兼容）

停止 / 强杀 / 暂停 / 恢复 / cluster 指令原先只随心跳下发（间隔 15 s），停止最长约 15 s 才生效。3.0.x 起指令也随 claim 长轮询下发：

- 请求带 `want_commands: true`（与可选 `seen_commands`）时，每次重查都同时按 9.1 推导本服务器的 `commands`；
  出现**不在 `seen_commands` 里**的指令即提前返回（`run` 可为 null）。响应总带 `commands`（可能为空）。
- 运行的 `desired_state` 变化（停止、停止并保留断点、暂停、恢复、暂停超时转停止、项目删除转停止）时，
  控制面在事务提交后**唤醒本进程内**该运行所在服务器（分布式为各 worker 所在服务器）挂起中的长轮询，立即重查；
  长轮询挂在其他 API 副本上时，靠 `AGENT_CLAIM_POLL_INTERVAL_SECONDS`（默认 2 s）的数据库轮询兜底。
  因此指令下发时延：单副本约为一次查库，多副本 ≤ 轮询间隔。
- 确认仍走 heartbeat 的 `acks`（9.1），claim 不处理确认；未确认的指令在 claim 与心跳里都会重发同一 `id`，
  Agent 按 `id` 去重（本地 `handled_cmds`），两条通道收到同一指令只执行一次。
- Agent 不能领新任务（槽位满、排空、`--once` 已领过）但本机有运行中的任务时，仍以 `slots_free=0` 发 claim 长轮询收指令
  （控制面不会分配新任务，只会重发本机已领取未确认的运行）。
- 兼容：旧 Agent 不带 `want_commands`，响应没有 `commands` 字段，行为与之前完全一致；新 Agent 连旧控制面时，
  响应里没有 `commands` 字段即判定不支持，不再用 claim 收指令（只靠心跳）。
- `kill` 升级（STOPPING 超过 `grace_s + heartbeat_interval_s`）是按时间推导的，不触发唤醒，由轮询兜底下发。

## 7. run spec

```json
{
  "run_id": 123,
  "attempt": 1,
  "claimed_at": "2026-12-15T09:00:00",
  "project_id": 7, "spider_id": 42, "team_id": 2,
  "spider": "news",
  "mode": "standalone",
  "desired_state": "run",
  "command": {
    "kind": "crawlo",
    "spider": "news",
    "fresh": true,
    "settings": {"CRON_ENABLED": "False", "STATS_RECORD_DIR": "${RUN_DIR}/stats"},
    "spider_args": {},
    "args": ["-s", "LOG_LEVEL=INFO"]
  },
  "cwd_rel": "proj",
  "env": {"FOO": "bar", "CRAWLOPILOT_RUN_ID": "123", "CRAWLOPILOT_RUN_ATTEMPT": "1", "CRAWLOPILOT_TASK_TIMEOUT": "600"},
  "runtime": {"kind": "venv", "python": null, "extras": [], "image": null,
              "crawlo_version": "1.8.0", "requirements_digest": null},
  "checkpoint": {"enabled": true, "dir": "checkpoints/7/42", "keep_runs": 5},
  "artifact": {"sha256": "<64 hex>", "url": "/api/agent/v1/artifacts/<64 hex>", "size": 18342, "format": "tar.gz", "root": "code"},
  "limits": {"timeout_s": 600, "stop_grace_s": 30, "memory": null, "cpus": null,
             "pids_limit": 512, "log_max_bytes": 209715200}
}
```

### 7.1 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `run_id`, `attempt` | int | 之后所有按运行的请求都带这一对；`attempt` 是该运行的尝试序号（P1 的重试会新建运行并 +1） |
| `mode` | string | `standalone` 或 `distributed`（V3 P4） |
| `worker_id` | string | 可选（V3 P4 增量，缺省 `w0`）：分布式 worker 标识 `w0..w{N-1}` |
| `worker_index` | int | 可选（V3 P4 增量，缺省 0）：worker 序号 |
| `cluster` | object | 仅 `mode=distributed`：`{"project_name", "spider", "redis_url"}`，供 Agent 执行 `crawlo cluster` 控制命令 |
| `desired_state` | string | 领取时的期望状态，通常 `run`；之后的变化走指令 |
| `command` | object | 结构化命令（7.2），**不下发 shell 字符串** |
| `cwd_rel` | string | 进程工作目录，相对于代码包解出的 `code/` 目录；`""` 表示 `code/` 本身。不允许 `..`（Agent 校验） |
| `env` | object<string,string> | 运行参数里的环境变量 + 平台注入项（7.3） |
| `runtime.kind` | `venv` \| `docker` | 运行环境：venv（共享只读 venv）或 Docker（官方 runner + 依赖层镜像，代码只读挂载） |
| `runtime.python` | string \| null | 要求的 Python 小版本（如 `3.11`）；venv 时 null = Agent 默认，docker 时服务端补平台默认（默认 `3.12`） |
| `runtime.extras` | string[] | Crawlo extras（仅允许已知集合，如 `render` / `stealth`）；venv 安装 `crawlo[extras]` 并计入环境缓存键，docker 选择 `-browser` runner（含 render/stealth 时） |
| `runtime.image` | string \| null | 高级选项：项目自带 Dockerfile 或现成镜像；P4 仅保存与展示，Agent 不使用 |
| `runtime.crawlo_version` | string \| null | 钉住的 crawlo 版本（平台默认 + 允许列表内项目 / 爬虫覆盖）；null = 未钉住，Agent 用代码包 requirements 约束或默认版本 |
| `runtime.requirements_digest` | string \| null | 代码版本的依赖摘要（目前可能为 null），Agent 环境缓存键的一部分 |
| `checkpoint` | object | 仅按爬虫开启断点续爬且单机运行时出现：`{"enabled": true, "dir": "checkpoints/<project_id>/<spider_id>", "keep_runs": 5}`（相对 Agent data_dir 的固定检查点目录） |
| `artifact` | object | 5.5；`url` 是相对控制面根地址的路径 |
| `limits.timeout_s` | int | 运行超时，0 = 不限；Agent 自进程启动起本地计时，暂停时长不计入 |
| `limits.stop_grace_s` | int | stop 后等待多久强杀（也用于超时后的 SIGTERM → SIGKILL） |
| `limits.memory` / `limits.cpus` | string \| float \| null | 资源限制（如 `"512m"`、`1.5`）；venv 运行时为尽力而为（cgroup v2 可用时生效） |
| `limits.log_max_bytes` | int | 单任务日志上限，与 8.4 一致 |

### 7.2 command 与 argv

两种 `kind`：

**`crawlo`**（`entry_file` 为空或是 `run.py`）：

```text
argv = [<python>, "-m", "crawlo.cli", "run", <spider>]
       + ["--mode", <mode>]                        若 command.mode 存在（分布式 = distributed）
       + ["--fresh"]                               若 fresh 为 true
       + ["-s", "K=V"] 对 settings 按 K 升序逐个    V 中的 "${RUN_DIR}" 替换为运行目录绝对路径
       + ["-a", "k=v"] 对 spider_args 按 k 升序逐个
       + args（原样追加，旧的整串参数已按 shlex 切分）
```

**`script`**（旧项目的自定义入口，非 `run.py`）：

```text
argv = [<python>  或  "bash"（interpreter=bash 时）, <file>] + args
```

- 不经 shell 执行（`execve` 语义），参数里的空格、引号、`;` 都只是普通字符。
- `<python>` 是 Agent 为该运行准备好的环境里的解释器绝对路径。
- `settings`、`spider_args` 的值都已是字符串（布尔为 `True`/`False`，None 为 `None`，对象为紧凑 JSON）。
- 平台强制项：`STATS_RECORD_DIR=${RUN_DIR}/stats`（Crawlo 结束时把统计记录写成 JSON，8.2 读取）、`CRON_ENABLED=False`；与用户 settings 同名时平台覆盖。**不加** `STATS_BACKEND`。
- `fresh`：除断点恢复（`trigger=resume`）外都为 true，避免残留断点被静默续上（计划 5.7）。
  分布式运行的**每个 worker 都带 `--fresh`**（Crawlo 的 `--fresh` 只清除该 worker 工作目录下本地的检查点文件，
  去重指纹与队列在共享 Redis，各 worker 同时带无副作用；`trigger=resume` 时所有 worker 都不带）。
- 断点续爬（V3 P4）：爬虫 `checkpoint_enabled=true` 或 `trigger=resume` 且运行带 `checkpoint_dir` 时，
  `settings` 额外注入平台强制项 `CHECKPOINT_ENABLED=True`、`CHECKPOINT_SAVE_ON_SIGNAL=True`、
  `CHECKPOINT_DIR=<节点 data_dir>/checkpoints/<project_id>/<spider_id>`（`settings` 值里写作
  `${AGENT_DATA_DIR}/...`，由 Agent 替换为节点 data_dir；Docker 容器内替换为 `/agent-data` 并挂载宿主
  `<data_dir>/checkpoints`）。检查点目录不在运行工作目录内（运行目录会被回收）。
  `CRAWLO 1.8` 的 schema 没有 `CHECKPOINT_SAVE_INTERVAL`，本版本不注入该键。
- Docker 运行时（V3 P4）：Agent 先确保依赖层镜像 `crawlopilot/env:<env_key>` 存在（`from runner` +
  `pip install -r requirements.txt -c constraints.txt`，构建失败即 `env_error`），再 `docker run -d`
  （标签 `crawlopilot.run_id/attempt/worker_id`、`--cap-drop ALL --security-opt no-new-privileges --init
  --pids-limit`、资源限额、浏览器 `--shm-size`、`--env-file <run_dir>/container.env`（0600）、
  `-v <run_dir>/code:/app:ro -v <run_dir>:/work [-v <data_dir>/checkpoints:/agent-data/checkpoints]`），
  容器内命令为 `python -m crawlo.cli run ...`（`${RUN_DIR}` 解析为 `/work`）。
  Docker 日志用 `docker logs --follow --timestamps [--since]` 采集到 `output.log`（脱敏 Redis 凭据等）；
  重启时按 `docker ps --filter label=crawlopilot.run_id` 扫描容器并接管，按 `docker inspect` 退出码补发
  `finished`。`mode=distributed` 与 `docker` 的组合在控制面创建时被拒绝。
- 分布式运行的 `command` 额外有可选字段 `"mode": "distributed"`；`settings` 中包含平台注入的
  `PROJECT_NAME`、`REDIS_URL`（领取时按运行的集群连接解密解析，只出现在发往 Agent 的 spec 中，不落库明文）、
  `CRON_ENABLED=False`；`DISTRIBUTED_SERIALIZATION_COMPAT` 配置非空时还会带
  `QUEUE_SERIALIZATION_COMPAT=<值>`。
- 参考实现：`backend/app/services/crawlo_command.py` 的 `build_command_spec()` / `argv_from_command()`，契约测试固定了顺序。

### 7.3 环境变量

- 任务进程的环境变量**按白名单构造**（计划 5.3、N9）：`PATH`、`HOME`、`LANG`、`LC_ALL`、`TZ`、`TMPDIR` 由 Agent 设置，加上 venv 需要的 `VIRTUAL_ENV`，再叠加 `env`。**不得**继承 Agent 自身的环境，不得包含节点令牌。
- 平台注入：`CRAWLOPILOT_RUN_ID`、`CRAWLOPILOT_RUN_ATTEMPT`、`CRAWLOPILOT_TASK_TIMEOUT`（秒，0 = 不限；与旧 Agent 兼容，v1 Agent 以 `limits.timeout_s` 为准）。

### 7.4 运行目录（建议布局）

```text
<work_root>/runs/<run_id>-<attempt>/      ← ${RUN_DIR}
    code/          代码包解出（只读）
    stats/         Crawlo 统计记录（STATS_RECORD_DIR）
    output.log     进程 stdout+stderr（直接写文件，不用管道）
    state.json     Agent 的本地状态：pid、事件 seq、已确认日志 offset、待发事件队列
```

### 7.5 准备阶段

领到后：`accepted` → 下载并校验代码包 → 准备环境（按"平台 + Python + crawlo 版本 + 依赖摘要"缓存）→ 解包 → 启动进程 → `started`。
每进入一个阶段发一次 `preparing`（`data.stage`：`download` | `env` | `extract`），阶段内超过 5 分钟再补发一次，避免被准备超时判失败。

### 7.6 准备失败

依赖安装失败、代码包校验失败、404 / 410、Python 版本不满足等：不启动进程，直接发
`finished`，`data = {"exit_code": null, "failure_class": "env_error", "error_message": "<可读原因，≤4000 字符>"}`。

---

## 8. 事件、成败判定与日志

### 8.1 事件类型

| type | data | 服务端效果 |
|---|---|---|
| `accepted` | `{}` | 确认领取（停止重发）；无状态变化 |
| `preparing` | `{"stage": "download"\|"env"\|"extract", "message": "..."}` | 刷新运行心跳（延长准备超时）；无状态变化 |
| `started` | `{"pid": int, "argv": [...], "container_id": "..."}`（docker 时用 `container_id`，无 `pid`） | PENDING → RUNNING，写 `started_at`、`process_id` / `container_id` |
| `paused` | `{}` | RUNNING → PAUSED |
| `resumed` | `{}` | PAUSED → RUNNING |
| `finished` | 见 8.2 | 进入终态（8.3） |

状态转换一律经 `run_state.transition` / `finish_run`（条件 UPDATE，终态不可覆盖，写 `event_outbox`）。
每运行的 `seq` 从 1 开始；`accepted` 必须是第一条。
分布式运行按 `(run_id, attempt, worker_id)` 分别维护事件流与 `seq`；worker 的 `finished` 只结束该 worker，
`run` 的状态由服务端按全部 worker 的终态聚合（见 16 节）。

### 8.2 finished 的 data

| 字段 | 类型 | 说明 |
|---|---|---|
| `exit_code` | int \| null | 进程退出码；被信号杀死时为负的信号值（如 -9、-15）；没有启动进程时为 null |
| `reason` | string \| null | Crawlo 的结束原因（统计记录里的 `reason`）；缺省时服务端从 `stats.reason` 取 |
| `stats` | object \| null | `${RUN_DIR}/stats/` 下**最新**一份 JSON 的完整内容（`{"spider","timestamp","stats":{...}}`），或其中的 `stats` 对象；读不到时为 null |
| `failure_class` | string \| null | Agent 判定的失败类别：`env_error`（准备失败）、`timeout`；其他值原样记录 |
| `timed_out` | bool | 因 `limits.timeout_s` 被终止 |
| `stopped` | bool | 因 stop / kill 指令（或 kill_runs）被终止 |
| `has_checkpoint` | bool | V3 P4 增量（可选）：Agent 检查检查点目录有本次运行产生 / 更新的文件时为 true；控制面仅在运行的 `desired_state=stop_checkpoint` 时置 `run.has_checkpoint=true` |
| `error_message` | string \| null | ≤4000 字符 |

服务端把 `stats` 整份存入 `run.stats`（去掉 Crawlo 1.7 的 `crawlo:` 前缀），并填冗余列：

| 列 | 取统计键（第一个存在的） |
|---|---|
| `requests` | `request_scheduler_count`、`downloader/request_count`、`request_count` |
| `responses`（兼 `pages_crawled`） | `response_received_count`、`downloader/response_count` |
| `items`（兼 `items_scraped`） | `item_successful_count`、`items_scraped`、`item_scraped_count` |
| `errors`（兼 `errors_count`） | `log_count/ERROR`、`downloader/exception_count`、`spider_exceptions` |
| `bytes` | `response_total_bytes`、`downloader/response_bytes` |

### 8.3 成败判定

按顺序，第一条命中即决定：

1. 当前是 STOPPING，或 `stopped=true` → **CANCELLED**；
2. `failure_class = env_error` → **FAILED**（env_error）；
3. `timed_out=true` 或 `failure_class = timeout` → **TIMEOUT**；
4. `exit_code == 0` 且结束原因属于正常结束集合 → **SUCCEEDED**（存储值 `success`）。
   正常结束集合 = `AGENT_SUCCESS_REASONS`，默认 `finished,closespider_*`（末尾 `*` 为前缀匹配）；
   **结束原因缺失**（没有统计记录）时只看退出码（见"待定"）；
5. 其余 → **FAILED**：`failure_class` 依次取 Agent 给的值、`exit_code`（退出码非 0）、`crawl_error`（退出码 0 但原因不正常，如 `error`、`shutdown`）。

运行还在 PENDING（没有单独报 `started`，进程启动即退出）且结果不是 FAILED / CANCELLED 时，服务端先补一次 PENDING → RUNNING 再结束。

### 8.4 日志

- 一个运行一条字节流（stdout + stderr 合并），服务端追加到 `{UPLOAD_DIR}/_task_logs/task_<run_id>.log`（现有日志查看接口直接可读）。
- 服务端记录"已接收字节数" `received`（`run_worker.log_bytes`，含截断后丢弃的部分）。对 `PUT ...?offset=o`，请求体长度 n：
  - `o > received` → 409 `log_offset_mismatch`，`expected_offset = received`（Agent 从该位置重传）；
  - `o ≤ received`：跳过前 `received − o` 字节（重叠部分），追加剩余部分；`o + n ≤ received` 时什么也不写；
  - 响应 `next_offset = max(received, o + n)`。
- 上限：`received` 超过 `AGENT_RUN_LOG_MAX_BYTES` 的部分丢弃，第一次丢弃时在文件末尾写一行截断标记；之后的响应 `truncated: true`。`truncated` 为 true 后 Agent 可以停止上传该运行（服务端照收照丢）。
- `attempt` 不符或运行不属于本服务器 → 409 `lease_lost`。**运行终态之后仍接受日志**（结束时最后一段日志晚于 `finished` 到达是正常的）。
- Agent：`next_offset` 持久化；重启后从持久化的位置重传；建议每 1–2 s 或满 256 KiB 上传一块；**进程退出后先尽力把日志传完（最多 10 s），再发 `finished`**，之后继续补传剩余日志。
- 日志上传不刷新运行心跳（心跳只来自服务器 heartbeat）。

---

## 9. 指令与对账

### 9.1 commands（需要确认）

由运行的 `desired_state` 推导，出现在 hello / heartbeat 响应的 `commands` 里（3.0.x 起也出现在 `want_commands=true` 的 claim 响应里，见 6.4）；**在 Agent 确认（heartbeat 的 `acks`）之前每次都重发同一个 `id`**。

```json
{"id": "stop:123:1:1765760400", "type": "stop", "run_id": 123, "attempt": 1,
 "grace_s": 30, "checkpoint": false, "reason": "user_stop"}
```

| type | 何时下发 | Agent 动作 |
|---|---|---|
| `stop` | 运行处于 STOPPING（用户停止） | 对进程组发 SIGTERM（Crawlo 以 `shutdown` 关闭，按配置保存检查点）；`grace_s` 后仍未退出则 SIGKILL；退出后发 `finished`（`stopped=true`）。`checkpoint=true`（运行 `desired_state=stop_checkpoint`，即"停止并保留断点"）时 Agent 额外收到可选字段 `"signal": "SIGINT"`：venv 对进程组发 SIGINT、docker 执行 `docker kill -s INT <cid>`，宽限期满仍不退则 SIGKILL；旧 Agent 忽略 `signal` 字段仍按原逻辑发 SIGTERM（Crawlo 1.8 对 SIGINT / SIGTERM 都触发优雅关闭） |
| `kill` | STOPPING 已超过 `grace_s + heartbeat_interval_s` 仍未结束 | 立即 SIGKILL 进程组（cgroup 可用时整组清理）；发 `finished`（`stopped=true`） |
| `pause` | RUNNING 且 `desired_state=pause` | 单机 venv：进程组 SIGSTOP；单机 docker：`docker pause`（分布式走 `cluster` 指令）。成功后发 `paused` 事件。语义见 9.4 |
| `resume` | PAUSED 且 `desired_state=run` | 单机 venv：进程组 SIGCONT；单机 docker：`docker unpause`。成功后发 `resumed` 事件 |
| `cluster` | 分布式运行（V3 P4 增量）：由 `desired_state` 推导 | `action`: `pause`（RUNNING 且 desired_state=pause）\| `resume`（PAUSED 且 desired_state=run）\| `shutdown`（STOPPING）；可选 `state`。Agent 执行 `crawlo cluster <action> <project> <spider> --redis-url <spec.cluster.redis_url>`，`shutdown` 后同时对本地进程组发 SIGTERM；成功后发 `paused` / `resumed` / `finished(stopped=true)` 事件 |

- `id` 格式 `<type>:<run_id>:<attempt>:<desired_state 变更时间戳>`；分布式命令带 `worker_id` 字段，
  `id` 末尾追加 `:<worker_id>`，cluster 类指令前缀为 `cluster_<action>`（如 `cluster_pause:123:1:1765760400:w0`）。
  Agent 当作不透明字符串；单机旧格式不变。
- **确认的含义是"已收到并开始执行"**，不等于执行完成；执行结果通过事件体现。Agent 收到同一 `id` 多次必须幂等。
- 确认之后 `kill` 升级仍可能下发（不同 `id`）。
- `cancel` 不在 commands 里：排队 / 准备中的运行被取消时控制面直接写 CANCELLED，Agent 通过 `kill_runs`（`action: cancel`）得知。

### 9.2 kill_runs（不需要确认）

hello / heartbeat 对账得出：Agent 上报了、但控制面不认的运行。每次对账都重新计算，Agent 不再上报即不再出现。

```json
{"run_id": 456, "attempt": 1, "action": "kill", "reason": "unknown"}
```

| reason | 含义 |
|---|---|
| `unknown` | 控制面没有这个运行 |
| `not_assigned` | 运行属于别的服务器 |
| `attempt_mismatch` | `attempt` 不是当前值 |
| `not_claimed` | 运行处于排队中（未被任何服务器领取） |
| 终态名（`success` / `failed` / `timeout` / `cancelled` / `lost`） | 控制面已判终态（用户取消、失联判 LOST、STOPPING 宽限期收敛等） |

分布式运行的 kill_runs 额外带可选 `worker_id` 字段（Agent 按 `(run_id, attempt, worker_id)` 定位运行目录）。

- `action=cancel`：Agent 上报的状态是 `preparing` —— 中止准备，不启动进程，删除运行目录，不再发事件。
- `action=kill`：SIGKILL 进程组；尽力把剩余日志传完（终态运行仍接受日志，不属于本服务器的会 409）；**不再发事件**；然后从本地运行表删除。
- Agent 上报为 `exited` 的运行不会出现在 kill_runs 里：它在事件被 409 后自行丢弃即可。

### 9.3 对账规则

每次 hello 和非 stale 的 heartbeat：

1. Agent 上报、控制面认可（属于本服务器、`attempt` 一致、非终态、已领取）：`missing_reports` 清零；RUNNING / PAUSED / STOPPING 的运行记一次心跳（`last_heartbeat_at`）。PENDING（准备中）不刷新心跳，准备超时从领取（或最近 `preparing` 事件）起算。
2. Agent 上报、控制面不认：进入 `kill_runs`（9.2）。
3. 控制面认为本服务器持有（已领取的 PENDING、RUNNING、PAUSED、STOPPING）、Agent 没有上报：
   - 还没收到任何事件（未确认）的不计（6.3）；
   - 其余 `missing_reports + 1`；达到 `AGENT_MISSING_REPORTS_TO_LOST`（默认 2，即**连续两次**）判 **LOST**（`failure_class=agent_missing`）。

因此 Agent 必须在**每一次** hello / heartbeat 里列出本机**全部**未丢弃的运行，包括刚领到的（accepted 已发出）和已退出但事件 / 日志没传完的（`exited`）。

---

### 9.4 暂停语义（单机 SIGSTOP 保留，计划修订决策 3）

单机暂停保留（进程组 SIGSTOP / `docker pause`）；分布式暂停走 `crawlo cluster pause`（不发信号，避免 failover，C8）。规则：

| 方面 | 规则 |
|---|---|
| 本地运行超时（`limits.timeout_s`） | 暂停期间**冻结**：Agent 记 `paused_since`，恢复时累加到 `paused_total`，超时按"运行时长 − 暂停时长"判定；恢复后继续计时 |
| 心跳上报 | 暂停期间心跳照常发送，`runs[]` 里该运行 `state=paused`（附 `paused_s`）；对账把它当作在跑的运行（刷新 `last_heartbeat_at`），**不**因暂停期间没有日志 / 统计输出判失联 |
| 控制面状态 | `paused` 事件 → PAUSED，写 `task_instance.paused_at`；`resumed` 事件 → RUNNING，清空 `paused_at` |
| Agent 失联 | 与运行中相同：服务器离线超过 `AGENT_LOST_GRACE_SECONDS` → 其上 PAUSED 运行判 LOST（`server_lost`）；对账连续未上报 → LOST（`agent_missing`） |
| 暂停上限 | `RUN_PAUSE_MAX_SECONDS`（默认 86400 = 24 h，0 = 不限）：reaper 发现 v1 运行 PAUSED 超过上限（起点 `paused_at`，旧数据退回 `desired_state_at`）→ 转 STOPPING（`desired_state=stop`，`error_message` 说明原因，事件 `reason=pause_timeout`），随心跳下发 `stop`（分布式为 `cluster shutdown`）；之后按 STOPPING 宽限期收敛 |
| 停止暂停中的运行 | Agent 收到 `stop` / `kill` 时先 SIGCONT / `docker unpause` 再发终止信号，保证进程能处理信号 |
| 旧执行面 | 旧本地执行器的暂停同样写 `paused_at`，但不受暂停上限约束（3.1 删除） |

## 10. 失联、排空与服务器状态

### 10.1 状态

| 字段 | 谁写 | 取值 |
|---|---|---|
| `admin_state` | 人（管理接口）；reaper 不写 | `active` \| `draining` \| `maintenance` \| `disabled` |
| `agent_state` | 协议与 reaper | `never_enrolled`（未注册）、`online`、`offline`、`incompatible`（版本不达标）、`upgrading`（预留） |

两者互不覆盖。旧接口 `POST /api/v1/servers/{id}/maintenance` / `recover` 同时写 `admin_state=maintenance` / `active`。

### 10.2 排空

`admin_state ≠ active`（或旧的 `server.status = MAINTENANCE`）时：控制响应 `drain: true`，claim 立即返回 `drain: true` 且不领取。
已在运行的任务不受影响，正常结束。`disabled` 与 `draining` 在 P2 对 Agent 的效果相同（只是不领新任务）。

### 10.3 失联（reaper，周期 `RUN_REAPER_INTERVAL_SECONDS`）

| 条件 | 结果 |
|---|---|
| `agent_state=online` 且 `last_heartbeat_at` 早于 `AGENT_OFFLINE_AFTER_SECONDS`（默认 60 s） | `agent_state=offline`，写 `event_outbox(server.offline)`（告警用）；其上运行**保持原状态** |
| `agent_state≠online` 且 `last_heartbeat_at` 早于 `AGENT_LOST_GRACE_SECONDS`（默认 1800 s） | 其上 RUNNING / PAUSED / STOPPING 的运行判 **LOST**（`failure_class=server_lost`） |
| 心跳恢复 | `agent_state=online`，写 `event_outbox(server.online)` |

- v1 运行（`server_id` 非空）**不适用** P1 的单任务心跳超期（`RUN_HEARTBEAT_TIMEOUT_SECONDS`）判定；
- STOPPING 宽限期（`RUN_STOP_GRACE_SECONDS`）只对服务器在线的 v1 运行生效：宽限期内有心跳（Agent 在线且仍上报该运行）→ CANCELLED，否则 LOST(`stop_unconfirmed`)；服务器离线时等失联宽限期；
- 准备超时（`RUN_PREPARE_TIMEOUT_SECONDS`）照常适用于已领取未启动的 v1 运行。

**Agent 侧**：失联期间任务继续运行，事件和日志落盘排队，恢复后按 seq / offset 续传。
失联超过宽限期的运行已被判 LOST（终态不可恢复）：恢复后 Agent 上报它会收到 `kill_runs`（reason `lost`），进程被杀；它的事件返回 409、日志仍被接收。

---

## 11. 版本兼容

- **协议版本**：URL 里的 `v1`；hello 的 `protocol_version` 与可选的 `X-Agent-Protocol` 头必须是 1，否则 426 `protocol_unsupported`。v1 内只做向后兼容的增量：新增可选请求字段、新增响应字段、新增错误码。**Agent 必须忽略不认识的响应字段**；遇到不认识的指令 `type` 时不确认、记日志。
- **最低 Agent 版本**：`AGENT_MIN_VERSION`（默认 `1.0.0`）。版本按数字段比较（`1.10.0 > 1.9.0`，非数字后缀忽略）。
  - 门槛作用于 enroll、hello、claim：低于门槛返回 426 `agent_upgrade_required`，响应体带 `min_agent_version`、`latest_agent_version`、`release_url`；hello 时把 `agent_state` 写成 `incompatible`。**heartbeat 不因版本拒绝**：照常处理（运行中的任务继续上报、对账、接收指令），把 `agent_state` 写成 `incompatible`，响应带 `upgrade_required: true` 与版本信息。
  - events、logs、artifacts、releases、token/rotate **不设门槛**：在跑的任务可以结束并上报，Agent 可以下载新版本。
  - 收到 426 后 Agent 应：停止领取 → 下载 `release_url` 并校验 → 自升级（替换文件、重启守护进程，任务不受影响）→ hello。heartbeat 不被拒绝，所以旧 Agent 上已在运行的任务可以跑完并正常上报，不受升级时机影响。
- 控制面新版本提高 `AGENT_MIN_VERSION` 前，应先确认全部服务器的 `agent_version`（服务器详情接口的 `agent.version`）。

---

## 12. 配置项（控制面 `backend/app/core/config.py`）

| 配置 | 默认 | 说明 |
|---|---|---|
| `AGENT_MIN_VERSION` | `1.0.0` | 最低 Agent 版本 |
| `AGENT_HEARTBEAT_INTERVAL_SECONDS` | 15 | 下发的心跳间隔 |
| `AGENT_OFFLINE_AFTER_SECONDS` | 60 | 判离线 |
| `AGENT_LOST_GRACE_SECONDS` | 1800 | 离线多久判其上运行 LOST |
| `AGENT_MISSING_REPORTS_TO_LOST` | 2 | 对账连续未上报次数 |
| `AGENT_CLAIM_MAX_WAIT_SECONDS` | 25 | 长轮询上限 |
| `AGENT_CLAIM_POLL_INTERVAL_SECONDS` | 2.0 | 长轮询重查间隔（每次单独开关会话）；也是多 API 副本时指令随 claim 下发的时延上限（6.4） |
| `AGENT_ENROLL_TOKEN_TTL_SECONDS` | 3600 | 注册令牌有效期 |
| `AGENT_TOKEN_ROTATE_GRACE_SECONDS` | 600 | 旧令牌宽限 |
| `AGENT_RUN_LOG_MAX_BYTES` | 209715200 | 单任务日志上限 |
| `AGENT_LOG_CHUNK_MAX_BYTES` | 1048576 | 日志单块上限 |
| `AGENT_SUCCESS_REASONS` | `finished,closespider_*` | 正常结束原因 |
| `RUN_STOP_GRACE_SECONDS` | 60 | STOPPING 宽限；stop 指令的 `grace_s` = 其一半（至少 5） |
| `RUN_PREPARE_TIMEOUT_SECONDS` | 900 | 准备超时 |
| `RUN_PAUSE_MAX_SECONDS` | 86400 | 暂停上限（见 9.4）；超过由控制面下发 stop；0 = 不限 |
| `DISTRIBUTED_SPREAD_WAIT_SECONDS` | 30 | 3.0.x 分布式 worker 打散（16.1）：已持有该运行 worker 的服务器，等这么久仍无其他服务器领取才可再领；0 = 不打散 |

---

## 13. 数据模型（迁移 `p2_servers`）

- `server` 增加：`team_id`（空 = 全平台共享）、`is_local`、`admin_state`、`agent_state`、`agent_id`（唯一）、`agent_version`、`protocol_version`、`boot_id`、`heartbeat_seq`、`last_heartbeat_at`、`token_prefix`（唯一）、`token_hash`、`prev_token_hash`、`prev_token_expires_at`、`enroll_token_hash`、`enroll_expires_at`、`enroll_agent_id`、`capabilities`、`slots_total`、`slots_reported`、`resources`。
- 新表 `server_access`（SSH 管理通道：`server_id` 唯一、`host`、`port`、`user`、`auth_type`、`secret_enc`、`host_key_fingerprint`），P2 只建表。
- `task_instance.server_id`（可空，外键 `server.id`）：创建时指定 = 只能由该服务器领取；空 = 领取时回填。
- 新表 `run_event`：唯一键 `(run_id, attempt, seq)`，字段 `type`、`server_id`、`outcome`（applied / ignored / stale）、`payload`、`agent_at`。
- `run_worker` 增加 `command_ack`（最近确认的指令 ID）、`missing_reports`；v1 运行的 `run_worker.server_id` 写的是 `server.id`（旧执行面写的是 `node_id`，"服务器合并"任务统一）。

---

## 14. 与旧协议的对照与过渡

| 旧（`/api/v1/nodes/agent/*`，`agent/crawlo_agent.py` 0.2.x） | v1（`/api/agent/v1/*`） |
|---|---|
| 令牌明文存在 `node.agent_token`，逐个常量时间比较（P5 修复起只存 SHA-256 `node.agent_token_hash`，见下） | 节点令牌只存哈希，前缀查行；注册令牌一次性；可轮换 |
| `register` 用令牌换 `node_id`，之后每个请求带 `node_id` | enroll 一次；之后令牌即身份 |
| `heartbeat` 只有资源，与运行无关 | heartbeat 带本机全部运行与指令确认；响应带指令、kill_runs、排空 |
| `GET /tasks?long_poll=1`：实际只挂 1 秒（N1），每次轮询持有 DB 连接 | `POST /runs/claim` 长轮询 ≤25 s，等待期间不持有连接 |
| 领取即 RUNNING，没有租约（N16） | 领取后 PENDING（PREPARING），`started` 才 RUNNING；准备超时；响应丢失可重发 |
| 下发 `entry_file` + 整串 `args` | 结构化 command（7.2），平台强制 `STATS_RECORD_DIR`、`CRON_ENABLED=False`、`--fresh` |
| `GET /tasks/{id}/code`（按任务下载） | `GET /artifacts/{sha256}`（按内容，Range、ETag，只限本服务器活跃运行） |
| `GET /tasks/{id}/status` 每 1.5 s 轮询停止标记（N17） | 停止随心跳下发，需确认 |
| `POST /tasks/{id}/logs` 追加文本，重试会重复 | `PUT .../logs?offset=` 按字节幂等，有上限 |
| `POST /tasks/{id}/report` 回报终态，成败只看 Agent 判断 | `finished` 事件带退出码、结束原因、统计；服务端判定成败（8.3） |
| 无对账；Agent 重启任务即丢且无人回报（N15） | 每次心跳对账；少报 → LOST，多报 → kill_runs |
| 无版本门槛 | 426 + 发布包 |

过渡：

1. 两套接口**并存**。旧接口行为不变（契约由 `tests/test_agent_nodes.py`、`tests/test_runs.py` 等保证）。
2. 旧 Agent 节点（`node.connect_type=agent`）的运行通过 `node_id` 绑定，只由旧 Agent 领取；v1 只领取 `server_id` 指向自己或未指定目标的 Agent 模式运行（6.1），两边不会抢同一个运行。
3. 升级一台机器：服务器详情里"一键安装"（经管理通道 SSH 的后台作业）或"一行安装命令" → Agent v1 enroll、hello → 勾选"停用旧 Agent"或手动 `systemctl disable --now crawlo-agent` → 运行目标改为该服务器（`POST /api/v1/runs`，`target={"server_id": n}`）。
   迁移 `p2_merge` 已把 node 归并进 server，但**不迁移旧令牌**：旧 Agent 继续用 `node.agent_token` 走旧接口，直到停用。
   安装布局（与 Agent 客户端的约定）：`/opt/crawlo-agent/crawlo_agent_v1.py`，systemd `crawlo-agent-v1.service`（`User=crawlo-agent`、`KillMode=process`），
   `ExecStart=<python3> /opt/crawlo-agent/crawlo_agent_v1.py --server <URL> --state-dir /var/lib/crawlo-agent --enroll-token-file /var/lib/crawlo-agent/enroll_token`；
   注册令牌文件 0600，Agent enroll 成功后应删除它并把节点令牌写入 state-dir（0600），命令行不出现任何令牌。
4. 3.0 起旧接口受 `LEGACY_EXECUTORS` 控制：为 false（默认）时 `/api/v1/nodes/agent/*` 全部返回 **410 Gone**（提示安装 Agent v1），
   旧节点的测试连接 / 健康检查 / 激活接口 410，`GET /nodes/{id}/containers` 返回空列表并标 `deprecated`；节点列表、详情、删除保留（升级待办）。
5. 迁移 `p5_fixes`：旧令牌回填为 `node.agent_token_hash`（SHA-256 hex，与 v1 `server.token_hash` 同算法）后清空明文列；
   旧接口鉴权比对哈希，创建 / 轮换只在响应里返回一次明文。回滚该迁移无法恢复明文：回滚后需对每个旧 Agent 节点"轮换令牌"并重新配置。
6. 3.1 删除旧接口、`node.agent_token` 与 `node.agent_token_hash`。

---

## 15. 待定

以下事项本版没有定论；新版 Agent 按"当前行为"实现，定论后再改协议文档与实现。

| # | 事项 | 当前行为 | 备选 |
|---|---|---|---|
| 1 | 创建运行时如何写 `server_id` / 目标（指定服务器、标签、任意） | **已定（服务器合并）**：`POST /api/v1/runs` 写 `target`；指定服务器同时写 `server_id`；标签 / 任意留空、领取时回填。旧入口与调度经同一服务 | — |
| 2 | 结束原因缺失（无统计记录）时的成败 | 只看退出码（0 = 成功） | 严格模式：缺失即 FAILED（等 Crawlo 侧"错误时非零退出"落地后再收紧，计划第 10 节第 1、2 项） |
| 3 | `closespider_errorcount` 是否算成功 | 按默认集合 `closespider_*` 算成功 | 从默认集合剔除（改 `AGENT_SUCCESS_REASONS`） |
| 4 | 单机模式的 pause / resume | **已定（P5 修复）**：保留单机 SIGSTOP / `docker pause`，语义见 9.4（超时冻结、心跳报 paused、`RUN_PAUSE_MAX_SECONDS` 上限由控制面下发 stop） | — |
| 5 | Docker 运行时的选择 | P2 一律 `venv`；`limits.memory/cpus` 只作尽力限制 | 按项目 / 爬虫配置选择 `runtime.kind=docker`，能力匹配 `capabilities.runtimes`，镜像字段 |
| 6 | crawlo 版本钉住来源 | `runtime.crawlo_version` 取运行记录的 `crawlo_version`（目前通常为 null） | 平台设置统一钉住，项目可覆盖（计划 5.4） |
| 7 | Python 版本匹配 | 不参与领取匹配，`runtime.python` 为 null | 项目声明 Python 版本，按 `capabilities.pythons` 匹配 |
| 8 | 分布式运行（多个 run_worker） | 不支持（`mode` 只有 standalone；创建入口仍拒绝分布式） | P4：每个 worker 一个领取单元，`worker_id` 进入 events / logs 路径 |
| 9 | 发布包格式与自升级 | 单文件 `crawlo_agent_v1.py` + SHA-256 | 打包（含版本元数据）、签名、失败回滚 |
| 10 | 令牌轮换周期 | Agent 自行决定 | 控制响应加 `rotate_token: true` 由控制面要求轮换 |
| 11 | 终态后日志的接收期限 | 不限 | 终态后 N 小时拒收（410） |
| 12 | `disabled` 的效果 | 与 draining 相同（只停领取） | 拒绝 heartbeat / claim（403），并要求 Agent 停止全部运行 |
| 13 | 管理员设置 `admin_state`（draining / disabled）、`slots_total`、`team_id` 的接口 | **已定**：`PATCH /api/v1/servers/{id}/admin`；`disabled` 时吊销节点令牌（之后 401，需要重新注册） | — |
| 14 | 运行心跳的细粒度（如进度、当前请求数） | 无；只有服务器心跳 | 心跳 `runs[]` 增加 `progress` 字段（等 Crawlo 单机统计快照，计划第 10 节第 3 项） |
| 15 | 版本门槛对 heartbeat 的影响 | **已定（2026-12-15）**：heartbeat 不拒绝，只标 `upgrade_required` 并置 `incompatible`；enroll、hello、claim 仍 426 | — |
| 16 | 服务端时间时区 | UTC+8、无后缀 | 全平台改 UTC 带 `Z` 时一并修改 |

---

## 16. 分布式运行扩展（V3 P4，v1 内的向后兼容增量）

所有新增字段 / 指令类型都是**可选增量**：旧 Agent 忽略不认识的响应字段；收到不认识的指令（如 `cluster`）
不确认并记日志（协议 11 节）。新 Agent 对 `mode != standalone` 的旧行为（报错 env_error）改为支持
`standalone` / `distributed`。

### 16.1 领取与标识

- 一次分布式运行 = 一个 `run`（`mode=distributed`、`worker_count=N`）+ N 个 `run_worker`（`w0..w{N-1}`）。
  每个 `run_worker` 是一个领取单元：服务器按空闲槽位逐次 claim，响应 `run` 带 `worker_id`、`worker_index`。
- `holding` 元素与 hello / heartbeat 的 `runs[]`、`kill_runs[]`、`commands[]` 均增加可选 `worker_id`（缺省 `w0`）。
- 响应丢失重发按 worker 粒度：已分配给本服务器但尚无任何事件的 `(run_id, attempt, worker_id)` 会原样重发；
  一个 Agent 可在本地同时持有同一运行的不同 worker（互不占用同一槽位，每个 worker 占 1 个槽位）。
- 分布式 worker 归属校验按 `run_worker.server_id`（同一 run 的 worker 可以落在不同服务器）。
- 打散（3.0.x）：服务器已持有某运行的 worker 时，该运行的其余 worker 优先留给其他服务器——该运行最近一次被任何服务器领取 worker（没有则按排队时间）之后等待 `DISTRIBUTED_SPREAD_WAIT_SECONDS`（默认 30，0 = 不打散）仍没有其他服务器领取，本服务器才可再领一个；只有一台服务器时等待后也能领完。运行明确指定到某台服务器时不打散。
- Agent 本地目录：单机保持 `runs/<run_id>-<attempt>/`；分布式使用 `runs/<run_id>-<attempt>-<worker_id>/`，
  每个 worker 独立进程组、独立日志、独立事件 seq（`events.jsonl` / `run.json` 都在各自目录）。

### 16.2 run spec 新增字段与命令

```json
{
  "mode": "distributed",
  "worker_id": "w1",
  "worker_index": 1,
  "command": {
    "kind": "crawlo", "spider": "news", "fresh": true, "mode": "distributed",
    "settings": {"PROJECT_NAME": "proj", "REDIS_URL": "redis://...", "CRON_ENABLED": "False",
                 "STATS_RECORD_DIR": "${RUN_DIR}/stats"},
    "spider_args": {}, "args": []
  },
  "cluster": {"project_name": "proj", "spider": "news", "redis_url": "redis://..."}
}
```

- `command.mode=distributed` → argv 在 `<spider>` 后插入 `--mode distributed`；其余顺序不变。
- 每个 worker 的 `settings` 都含 `PROJECT_NAME`（Crawlo 命名空间）与领取时解析的 `REDIS_URL`；
  `REDIS_URL` 在运行记录里只存 `cluster:<connection_id>` 引用占位符，数据库 / 运行接口都不返回密码；
  Agent 日志、事件 `started.argv` 与运行日志里的 Redis 凭据按 `***` 脱敏。
- `--fresh`：每个 worker 都带（见 7.2 说明）。
- 每个 worker 独立上报事件（请求体顶层 `worker_id`）与日志（查询参数 `worker_id`）。

### 16.3 控制指令与成功判定

- 分布式暂停 / 恢复 / 停止不发 SIGSTOP，而是下发 `type="cluster"` 指令（`action`: `pause|resume|shutdown`）：
  Agent 用该 worker 的运行环境执行
  `<python> -m crawlo.cli cluster <action> <project> <spider> --redis-url <redis_url>`（参数含密码，日志脱敏）。
  `pause` / `resume` 成功后发 `paused` / `resumed` 事件；`shutdown`（或旧式 `stop` 指令落在分布式运行时）
  同时向本地进程组发 SIGTERM 并按 `grace_s` 强杀，worker 上报 `finished(stopped=true)`。
- 控制面把同一 run 的 `cluster` 指令下发给每个持有该 run 活跃 worker 的服务器（每台服务器对该 run 一条，
  绑定该服务器上一个活跃 worker），Agent 确认（`acks`）后不重发；STOPPING 宽限期后升级为 `kill`（本地 SIGKILL）。
- worker 的 `finished` 判定与 8.3 相同（`STOPPING` 时一律 CANCELLED）；run 由服务端聚合：
  - 全部 worker SUCCESS → SUCCESS；
  - 部分 worker SUCCESS、其余失败 / 超时 / LOST → SUCCESS 且 `stats.degraded=true`（`stats.failed_workers` 列出失败 worker）；
  - 全部失败 → FAILED（继承失败 worker 的 `failure_class`）；全部 TIMEOUT → TIMEOUT；全部 LOST → LOST；
  - 用户停止（STOPPING）→ 全部 worker 退出后 CANCELLED；仍有 worker 未终态时 run 保持原状态 / RUNNING。
- 对账按 `(run_id, worker_id)`：连续 `AGENT_MISSING_REPORTS_TO_LOST` 次心跳未上报的 worker 判 LOST
  （`failure_class=agent_missing`，再聚合 run）；服务器失联宽限期满后其上活跃 worker 判 LOST（`server_lost`）。

### 16.4 数据模型（迁移 `p4_distributed`）

- 新表 `cluster_connection`：`team_id`（空 = 平台级）、`name`、`redis_url_enc`（Fernet 密文）、`description`、
  `is_active`、`created_by`、时间；唯一键 `(team_id, name)`。
- `task_instance`：+ `cluster_connection_id`、`project_name`、`resume_from_run_id`、`checkpoint_dir`。
- `schedule`：+ `mode`（standalone|distributed，默认 standalone）、`worker_count`（存量回填 1）。
- `run_worker`：+ `claimed_at`、`failure_class`、`error_message`（worker 独立结果）。
- `run_event`：+ `worker_id`（默认 w0）；唯一键改为 `(run_id, attempt, worker_id, seq)`。


---

## 18. V3 P4 增量（运行环境与断点续爬，向后兼容）

全部为可选字段 / 兼容扩展；旧 Agent 忽略不认识的字段与指令。

### 18.1 能力匹配

- 运行按对应爬虫 / 项目的 `runtime`（爬虫级覆盖项目级）要求 `venv` 或 `docker`；
- `venv` 且 `runtime.python` 非空：`capabilities.pythons` 必须包含该小版本（如 `3.11`），否则不领取；
- `docker`：`capabilities.runtimes` 必须包含 `docker`（`docker_version` 仅展示）；
- `capabilities.runtimes` 缺省视为 `["venv"]`。

### 18.2 断点续爬

- 爬虫 `checkpoint_enabled=true` 时，run spec 的 `settings` 注入 `CHECKPOINT_ENABLED=True`、
  `CHECKPOINT_SAVE_ON_SIGNAL=True`、`CHECKPOINT_DIR=${AGENT_DATA_DIR}/checkpoints/<project_id>/<spider_id>`
  （`${AGENT_DATA_DIR}` 为新增占位符，与 `${RUN_DIR}` 一样在拼 argv 时替换；Crawlo 1.8 的 schema 无
  `CHECKPOINT_SAVE_INTERVAL`，不注入）；同时带顶层 `checkpoint` 对象。
- 停止并保留断点：`POST /api/v1/runs/{id}/stop?keep_checkpoint=true`（或 body `{"keep_checkpoint": true}`）
  把 `desired_state` 置为 `stop_checkpoint` 并转 STOPPING；控制面下发 `stop` 指令带 `checkpoint=true`
  与 `signal="SIGINT"`。Agent 结束后检查检查点目录相对启动前是否有文件产生 / 更新，在 `finished.data`
  上报 `has_checkpoint`；控制面仅在 `desired_state=stop_checkpoint` 时把 `run.has_checkpoint` 置 true。
  `run.finish_reason` 取 Crawlo 统计里的 `reason`（正常保存为 `shutdown`）。
- 从断点继续：`POST /api/v1/runs/{id}/resume` 要求原运行 `has_checkpoint=true`、已终态、单机且服务器
  在线；创建新运行：`trigger=resume`、`resume_from_run_id=原运行`、`target={"server_id": 原服务器}`、
  默认沿用原 `revision_id`（`use_latest_code=true` 可选）、继承参数 / 目标 / 超时 / 资源 / `checkpoint_dir`。
  run spec 的 `command.fresh=false`，同一检查点目录。分布式运行与断点续爬 / Docker 的组合在创建时拒绝。
- `finished.data` 新增可选 `has_checkpoint`；`started.data` 新增可选 `container_id`。

### 18.3 Docker 运行时（Agent v1）

- 运行 spec：`runtime.kind=docker`、`runtime.extras`、`runtime.image`（仅保存）、`limits.pids_limit`。
- 镜像：`crawlopilot/runner:<crawlo版本>-py<python小版本>[-browser]`（官方 runner，见 `docker/runner/`）；
  依赖层 `crawlopilot/env:<env_key>`（`FROM runner`，`pip install -r requirements.txt -c constraints.txt`）；
  代码包只读挂载到 `/app`，不进镜像。
- 容器：`docker run -d --name crawlopilot-<run_id>-<attempt>-<worker_id>`，标签
  `crawlopilot.run_id/attempt/worker_id`，`--cap-drop ALL --security-opt no-new-privileges --pids-limit
  <limits.pids_limit> --init`，资源限额 `--memory/--cpus`，extras 含 `render`/`stealth` 时选 `-browser`
  镜像并加 `--shm-size`；`--env-file <run_dir>/container.env`（0600，密钥不进镜像与命令行，但会在
  `docker inspect` 的 Config.Env 中可见——Docker 固有限制）；挂载 `/app`（ro）、`/work`（run_dir）、
  检查点 `/agent-data/checkpoints`；环境变量 `PATH=/opt/venv/bin:...`、`VIRTUAL_ENV=/opt/venv`、
  `HOME=/work`、`TMPDIR=/work/tmp`。
- 日志：`docker logs --follow --timestamps [--since <游标>]` 写入 `output.log`（逐行脱敏 Redis 凭据），
  按既有 offset 上传；构建日志同样脱敏。
- 控制：stop=`docker stop -t <grace>`（到期兜底 `docker kill`），checkpoint stop=`docker kill -s INT`，
  kill=`docker kill`，pause/resume=`docker pause` / `docker unpause`，超时同 stop 后宽限 kill；退出码由
  `docker inspect --format '{{.State.Running}} {{.State.ExitCode}}'` 读取；容器结束并补发事件后 `docker rm -f`。
- 重启接管：Agent 启动时运行 `docker ps --filter label=crawlopilot.run_id`，解析容器标签匹配本机
  `run.json`，补全 `container_id` 后接管监督（容器已退出则按 inspect 退出码补发 `finished`）；日志游标
  `docker_log_ts` 持久化在 `run.json`。
- 镜像回收：`crawlopilot/env:*` 按 `cache/docker-envs/<env_key>.used` mtime 做 LRU（`--docker-image-keep`，
  默认 5），活跃运行在用的不删。
