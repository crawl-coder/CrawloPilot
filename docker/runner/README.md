# CrawloPilot 官方 runner 镜像（V3 P4）

Docker 运行时使用三层镜像（`docs/v3-refactor-plan.md` 5.4）：

1. **官方 runner 镜像**（本目录）  
   `crawlopilot/runner:<crawlo版本>-py<python小版本>[-browser]`  
   含 `/opt/venv`（已安装 `crawlo[cli][==CRAWLO_VERSION]`）、非 root 用户 `crawlo`（uid/gid 10001）。
   `-browser` 变体额外安装 `render` / `stealth` extras 与 Chromium 及系统库，并设置
   `PLAYWRIGHT_BROWSERS_PATH=/ms-playwright`。
2. **依赖层镜像**（Agent 在本机构建并缓存）  
   `crawlopilot/env:<env_key>`：`FROM <runner>`，复制运行目录里的 `requirements.txt` 与
   `constraints.txt`（钉住平台指定的 `crawlo==版本`），执行
   `pip install -r requirements.txt -c constraints.txt`。  
   `env_key` = sha256(platform + python 小版本 + crawlo 版本 + extras + requirements 摘要)[:24]，
   与 venv 环境缓存键同一算法（platform 段为 `docker-<platform>-<machine>`）。
3. **代码**：不进镜像。Agent 把代码包解到运行目录 `<run_dir>/code`，只读挂载到容器 `/app`
   （工作目录为 `/app/<spec.cwd_rel>`）；运行目录挂载到 `/work`（`${RUN_DIR}` 在容器内解析为 `/work`，
   统计记录写到 `/work/stats` 并落在宿主运行目录）；检查点目录挂载到
   `/agent-data/checkpoints`（宿主 `<data_dir>/checkpoints`）。

修改代码不会触发任何镜像构建。

## 构建（仅镜像发布者）

本仓库不实际构建镜像；发布时由维护者运行：

```bash
# 基础变体
CRAWLO_VERSION=1.8.0 PYTHON=3.12 WITH_BROWSER=false ./docker/runner/build.sh
# 浏览器变体
CRAWLO_VERSION=1.8.0 PYTHON=3.12 WITH_BROWSER=true ./docker/runner/build.sh
```

Dockerfile 参数：

| ARG | 默认 | 说明 |
|---|---|---|
| `CRAWLO_VERSION` | 空（最新） | 钉住的 crawlo 版本；标签里相同 |
| `PYTHON` | `3.12` | 基础镜像 `python:<PYTHON>-slim` 与标签里的 `py<python>` |
| `WITH_BROWSER` | `false` | `true` 时安装浏览器 extra、Chromium 与系统库，标签追加 `-browser` |

Agent 侧镜像选择规则与标签一致（`agent/crawlo_agent_v1.py` 的 `runner_image()`）：
`runtime.extras` 含 `render` 或 `stealth` 时选 `-browser` 变体并给容器加 `--shm-size`（默认 `1g`）；
`runtime.python` 为空时使用平台默认 `3.12`；`runtime.crawlo_version` 为空时标签为 `latest`。

## 容器运行约定（由 Agent v1 执行）

```text
docker run -d --name crawlopilot-<run_id>-<attempt>-<worker_id> \
  --label crawlopilot.run_id=<run_id> --label crawlopilot.attempt=<attempt> \
  --label crawlopilot.worker_id=<worker_id> \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit <配置> --init \
  [--memory <limits.memory>] [--cpus <limits.cpus>] [--shm-size 1g] \
  [--user <agent uid>:<gid>] \
  --env-file <run_dir>/container.env \
  -v <run_dir>/code:/app:ro -v <run_dir>:/work \
  [-v <data_dir>/checkpoints:/agent-data/checkpoints] \
  -w /app[/<cwd_rel>] crawlopilot/env:<env_key> \
  python -m crawlo.cli run <spider> ...
```

- **非 root**：镜像默认用户为 `crawlo`（10001）；Agent 非 root 运行时追加 `--user <当前 uid>:<gid>`，
  使宿主挂载目录可写且容器内仍为非 root。Agent 以 root 运行时本实现不追加 `--user`（容器仍以镜像
  非 root 用户运行），但需保证宿主 `<data_dir>` 对 uid 10001 可遍历，或改用非 root 的 Agent 用户。
- **环境变量与密钥**：`--env-file` 指向运行目录里的 `container.env`（0600，只含白名单变量 + `spec.env`
  中已解析的密钥值，值不能含换行）。密钥**不进镜像历史、不出现在命令行参数 / 进程列表**；但 Docker
  会把 `--env-file` 的内容写入容器 Config.Env，`docker inspect` 可见——这是 Docker 的固有行为。
  如需对具备 docker 权限的本地用户隐藏，可改用只读 env 文件挂载并由入口程序自行读取（需要容器内
  有相应 loader，本版本未实现）。
- **日志**：Agent 用 `docker logs --follow --timestamps [--since <游标>]` 采集 stdout/stderr 到运行目录
  `output.log`（按行脱敏 Redis 凭据等），再按既有字节 offset 上传路径上报；游标 `docker_log_ts`
  持久化在 `run.json`，Agent 重启接管后从游标续采（同一纳秒时间戳的边界行可能丢失，见下文"未验证"）。
- **退出码**：每 0.2 s `docker inspect --format '{{.State.Running}} {{.State.ExitCode}}' <cid>`；
  退出后等日志采集结束、补发 `finished` 事件并 `docker rm -f` 删除容器。
- **停止 / 暂停 / 恢复 / 超时**：`docker stop -t <grace>`（异步，宽限期满兜底 `docker kill`）、
  `docker kill`、`docker pause` / `docker unpause`；"停止并保留断点"用 `docker kill -s INT`
  （宽限期满仍不退则 `docker kill`）。
- **重启接管**：Agent 启动时扫描 `docker ps --filter label=crawlopilot.run_id`，用
  `docker inspect --format '{{json .Config.Labels}}'` 解析标签并匹配本机 `run.json` 记录，补全
  `container_id` 后重新进入监督（容器已退出则按 inspect 退出码补发 `finished`）。
- **镜像回收**：Agent 的 GC 按 `cache/docker-envs/<env_key>.used` 的 mtime 对
  `crawlopilot/env:*` 做 LRU 回收（保留 `--docker-image-keep` 个，默认 5；活跃运行在用的不删）。
- **分布式运行**：`mode=distributed` 与 Docker 运行时的组合在控制面创建时被拒绝（集群控制命令
  `crawlo cluster` 需要进入目标容器执行，本版本未实现；请使用 venv 或单机运行）。

## 未在真实 Docker 上验证

本目录的 Dockerfile / build.sh 与 Agent 的 Docker 运行时按 fake `docker` 脚本测试通过，但**没有在真实
Docker 守护进程上构建或运行**。以下项需在启用前实测：

- `-browser` 变体的系统库清单与 Chromium / camoufox / cloakbrowser 下载与启动；
- 非 root 用户与宿主挂载目录的权限（尤其 Agent 以 root 运行时）；
- `docker logs --follow --timestamps` 在重启接管时按时间戳游标的去重（同纳秒多行可能重复或丢一行）；
- 容器内 `crawlo` 项目在只读 `/app` 下的相对路径写入（可写目录请用 `/work` 或环境变量指定）；
- 镜像构建时 `pip` 使用代理 / 私有源与 `CRAWLO_VERSION` 未发布到 PyPI 的情况。
