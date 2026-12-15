# CrawloPilot Agent

部署在目标服务器上的轻量执行代理，主动连接 CrawloPilot 管理服务器，
负责领取任务、执行爬虫、回报状态/日志/指标。

## 工作原理

与 SSH/Docker 模式（管理服务器主动连服务器）相反，Agent 是**拉模式**：
所有连接都由 agent 向管理服务器发起（出站 HTTP），服务器无需公网 IP、
无需对管理服务器开放任何端口。

```text
启动 → register（注册，换取 node_id）
     → heartbeat 循环（周期心跳，管理服务器据此判定在线/离线）
     → poll_task 长轮询（服务端最长挂起 25s，空闲约 5s 一次）
        ├─ 无任务 → 继续轮询
        └─ 有任务 → 下载代码包 → 本地执行（自动装 crawlo 与 requirements）
                  → 日志实时上报 → 终态回报（状态/指标）
                  → 停止指令同样经轮询获得（stop_requested 标记）
```

安全性：agent 只持有 token，权限仅限于"注册/心跳/领任务/传日志/回报"，
管理服务器不接触服务器的任何登录凭据。

## 特性

- 纯 Python 标准库，无需额外依赖，Linux/macOS/Windows 均可运行
- 反向连接管理服务器，节点无需公网 IP，可穿透 NAT/防火墙
- 管理服务器不持有节点 SSH 凭据，安全边界清晰
- 自动安装 crawlo（缺失时 pip 安装，默认国内镜像）
- 心跳 / 任务轮询 / 日志实时上报 / 停止指令

## 用法

### 1. 在平台创建 Agent 节点

节点管理 → 添加节点 → 先选所属服务器，连接方式选「Agent 代理」→ 创建后复制注册令牌。

### 2. 部署并启动 Agent（两种方式任选）

**方式 A：平台一键部署（推荐，适合多台服务器）**

```text
服务器下先创建 SSH 通道 → 节点管理 → 「批量部署 Agent」→ 勾选服务器
→ 平台自动：上传 crawlo_agent.py + 写 systemd（开机自启/崩溃重启）+ 启动 + 等上线
```

**方式 B：手动部署（单台或无法复用 SSH 时）**

```bash
python crawlo_agent.py --server http://<管理服务器IP>:8080 --token <注册令牌>
# docker compose 部署走 nginx 端口（默认 8080，启用 HTTPS 后用 https://<域名>）；
# 本地开发直连后端时为 http://<IP>:18000
```

可选参数：

- `--poll-interval <秒>`：任务轮询间隔（默认 5 秒）
- 环境变量 `PIP_INDEX_URL`：pip 镜像地址（默认清华源）

### 3. 运行爬虫

爬虫详情 → 运行对话框 → 选择「节点」→ 选中该 Agent 节点 → 运行。
任务状态、实时日志、指标会自动回报到平台。

## 开发

- `backend/app/api/v1/agent.py`：管理服务器 Agent 接口（注册/心跳/任务/代码/回报/日志）
- `backend/app/services/agent_service.py`：Agent 任务状态/日志/停止服务端
- `agent/crawlo_agent.py`：节点 Agent 程序

---

## Agent v1（协议 `/api/agent/v1`，V3 P2）

`agent/crawlo_agent_v1.py` 是新协议的 Agent（单文件、纯标准库、Python ≥ 3.10、Linux / macOS）。
协议见 `docs/designs/agent-protocol-v1.md`。上面的旧 Agent（`crawlo_agent.py`，`/api/v1/nodes/agent/*`）
保留不动，两套并存到全部服务器升级完成；同一台机器不要同时运行两套。

与旧 Agent 的主要区别：

- **一次性注册令牌**换节点令牌（`cpn_...`），节点令牌只存在 0600 文件与内存里，可轮换（默认 30 天）；
- **任务与守护进程解耦**：每个任务一个独立进程组，输出直接写文件；守护进程重启（升级、崩溃）不影响任务，
  启动时扫描本机运行目录接管；Agent 不在时结束的任务按 `exit.json` 补报，进程也丢了的按 `agent_lost` 回报；
- **代码包按内容缓存**（解压后 tar 流的 sha256 校验、Range 续传、安全解包），**运行环境按
  平台 + Python + crawlo 版本 + 依赖摘要缓存**（共享只读 venv，约束文件钉住 crawlo 版本，失败即 `env_error`）；
- 事件按 seq 落盘重发、日志按字节 offset 幂等上传；成败由控制面根据退出码与 Crawlo 统计记录判定；
- 停止 / 强制结束 / 暂停（SIGSTOP）/ 恢复随心跳下发；本地超时（SIGTERM → 宽限 → SIGKILL）。

### 1. 在平台生成注册令牌

服务器管理里选中目标服务器，生成注册令牌（`POST /api/v1/servers/{id}/enroll-token`，需要
`platform:nodes` 权限；默认 1 小时有效，明文只显示一次）。

### 2. 安装（systemd，推荐）

```bash
# 专用用户（不是 root），数据目录 0700
sudo useradd --system --home-dir /var/lib/crawlo-agent --shell /usr/sbin/nologin crawlo-agent
sudo install -d -o crawlo-agent -g crawlo-agent -m 0700 /var/lib/crawlo-agent
sudo install -d -m 0755 /opt/crawlo-agent

# 下载 Agent（任选其一）：从控制面仓库复制 agent/crawlo_agent_v1.py，
# 或已注册的 Agent 用节点令牌 GET /api/agent/v1/releases/latest（校验响应头 X-Release-Sha256）
sudo install -m 0644 crawlo_agent_v1.py /opt/crawlo-agent/crawlo_agent_v1.py

# 注册：注册令牌写进只有 Agent 用户可读的临时文件，避免出现在进程列表里（粘贴后回车、Ctrl-D）
sudo -u crawlo-agent sh -c 'umask 077; cat > /var/lib/crawlo-agent/enroll-token'
sudo -u crawlo-agent python3 /opt/crawlo-agent/crawlo_agent_v1.py \
    --server https://pilot.example.com --data-dir /var/lib/crawlo-agent \
    --enroll-token-file /var/lib/crawlo-agent/enroll-token --enroll-only
sudo rm /var/lib/crawlo-agent/enroll-token

# systemd 单元（改 --server 后安装）
sudo cp crawlo-agent.service /etc/systemd/system/crawlo-agent.service
sudo systemctl daemon-reload
sudo systemctl enable --now crawlo-agent
journalctl -u crawlo-agent -f
```

单元示例见 `agent/crawlo-agent.service`，关键项：`User=crawlo-agent`、`KillMode=process`（重启服务不杀任务）、
`Restart=always`。注册后服务器在平台上显示为在线；首次 hello 后注册令牌即失效。

重新注册（重装、换机）：在平台重新生成注册令牌，再执行一次上面的注册命令（令牌不同就会重新注册；
旧 Agent 的节点令牌随之失效）。

### 3. 命令行参数

| 参数 | 说明 |
|---|---|
| `--server URL` | 控制面根地址。默认要求 https，或回环地址的 http |
| `--insecure` | 允许 http 连接非回环地址（仅开发环境） |
| `--ca-file PEM` | 自定义 CA |
| `--enroll-token` / `--enroll-token-file` | 注册令牌（首次或重新注册） |
| `--enroll-only` | 注册后退出（安装脚本用） |
| `--data-dir` | 数据目录，默认 `/var/lib/crawlo-agent` |
| `--slots N` | 并发运行数上限（默认 2） |
| `--base-python` | 建 venv 用的基础解释器（默认取本机最高的 Python ≥ 3.10） |
| `--pip-index-url` | pip 镜像（也可用环境变量 `PIP_INDEX_URL` 等 `PIP_*`，只传给 pip，不传给任务） |
| `--python` | 直接用这个解释器运行任务、不建 venv（预置环境 / 测试；环境变量 `CRAWLO_AGENT_PYTHON`） |
| `--retain-hours` | 终态运行目录保留时长（默认 24） |
| `--cache-max-bytes` / `--min-free-percent` | 代码包 + venv 缓存上限 / 磁盘空闲水位（LRU 回收） |
| `--rotate-days` | 节点令牌轮换周期（默认 30，0 = 不自动轮换） |
| `--once` | 处理完一个任务后退出（测试用） |

### 4. 目录布局

```text
/var/lib/crawlo-agent/
    agent.json  token(0600)  agent.lock
    cache/artifacts/<sha256>.tar.gz      代码包（按内容）
    cache/venvs/<env_key>/               运行环境（只读共享）
    runs/<run_id>-<attempt>/             ${RUN_DIR}：run.json、events.jsonl、code/、stats/、output.log、exit.json
```

### 5. 当前限制

- **单用户模式**：任务与 Agent 同一用户运行（hello 能力里声明 `isolation: "single_user"`），任务进程读不到
  令牌是靠环境变量白名单与令牌文件不传递，而不是系统权限隔离；双用户（任务以另一用户运行）是后续工作。
- 只有 venv 运行时；检测到 `docker` 命令时会在能力里声明，但 Docker 运行时尚未实现。
- 不自升级：收到 `upgrade_required` / 426 时停止领取并记日志，需要人工替换文件后重启服务（任务不受影响）。
- 分布式运行（多 worker）未支持（协议 v1 的 `mode` 只有 `standalone`）。
