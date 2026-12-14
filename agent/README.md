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
