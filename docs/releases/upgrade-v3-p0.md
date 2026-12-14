# 升级须知：V3 P0 止血版

适用于从 V2（`master`，62db310 及之前）升级到包含 V3 P0 改动的版本（`develop` 991706d 起）。
变更明细见 [CHANGELOG](../../CHANGELOG.md)，整体计划见 [V3 重构计划](../v3-refactor-plan.md)。

P0 **不改数据库结构**，不需要数据迁移；但配置、部署方式和若干行为有不兼容变化，请按下面的顺序检查。

## 1. 升级前必须做

1. **轮换泄露的凭据。** 旧的 `examples/ofweek_standalone` 中提交过真实的钉钉机器人 webhook（access_token 与 SEC 加签密钥，各 2 组）、MySQL 口令和 3 个手机号。目录已删除，但仍在 git 历史中。请在钉钉后台重新生成机器人、修改对应 MySQL 口令。
2. **准备强密钥。** 启动时会拒绝以下配置（`DEBUG=true` 也不再放宽）：
   - `JWT_SECRET_KEY` 或 `CREDENTIAL_ENCRYPTION_KEY` 为空、少于 32 个字符、或等于示例值；
   - 两把密钥相同。

   生成方法：`python -c "import secrets; print(secrets.token_urlsafe(48))"`。
   **`CREDENTIAL_ENCRYPTION_KEY` 必须沿用原来的值**，否则库里已加密的 Git 凭据和 SSH 口令全部无法解密；原来两把密钥共用同一个值的，只更换 `JWT_SECRET_KEY`（所有用户需重新登录一次）。
3. **设置 `INITIAL_ADMIN_PASSWORD`**（至少 8 位）。只在库中没有管理员时用于创建管理员；不再有 admin/admin123。
4. **设置 `MYSQL_PASSWORD`**，不再有默认口令。

## 2. docker-compose 部署

- 需要 Compose v2.20+，以及项目根目录的 `.env`（从 `.env.example` 复制后填写）。缺少 `JWT_SECRET_KEY`、`CREDENTIAL_ENCRYPTION_KEY`、`MYSQL_PASSWORD`、`MYSQL_ROOT_PASSWORD`、`INITIAL_ADMIN_PASSWORD` 任何一个都会拒绝启动。
- MySQL 3306、Redis 6379 不再映射到宿主机；后端 18000 不再对外暴露，统一经 nginx **8080**。
- Redis 默认不启动，只在使用分布式时 `docker compose --profile distributed up`，且必须设置 `REDIS_PASSWORD`。
- 上传的代码和日志从源码目录移到命名卷 `uploads`（容器内 `/data/uploads`）。**从旧 compose 升级时，需要把原来的 `backend/uploads` 内容拷进新卷**，例如：
  ```bash
  docker compose run --rm -v "$PWD/backend/uploads:/old:ro" api-server sh -c 'cp -a /old/. /data/uploads/'
  ```
- 新增一次性 `migrate` 服务（建表 + 初始化），`api-server` 在它成功后才启动。
- 默认库名统一为 `crawlopilot`；原来用 `crawlo_pilot` 的，在 `.env` 里设 `MYSQL_DATABASE=crawlo_pilot`。

## 3. Agent 节点

- **已部署的 Agent 要把 `--server` 改为 `http://<主机>:8080`**（原来指向 18000 的会连不上）。
- 节点详情接口不再返回 Agent 令牌。丢失令牌时，管理员在节点页使用"轮换令牌"生成新令牌，旧令牌立即失效，需要更新对应 Agent 的配置。
- 建议重新部署一次 Agent 以获得本版修复（停止指令、依赖失败、超时、日志去重）。

## 4. 行为变化

**执行**
- 本地执行（不选节点）**默认关闭**。需要时在 `.env` 设 `LOCAL_EXECUTOR_ENABLED=true`，且只有管理员能使用。本地子进程不再继承控制面的环境变量，需要额外放行的变量写进 `LOCAL_EXECUTOR_ENV_PASSTHROUGH`（逗号分隔）。
- 入口文件为空或为 `run.py` 时，统一执行 `python -m crawlo.cli run <爬虫名>`，工作目录是 `crawlo.cfg` 所在目录；不再自动猜测 `main.py`、`crawl.py` 等入口。用其他脚本做入口的，需要在爬虫上显式填写入口文件。
- 任务超时默认 3600 秒（`DEFAULT_TASK_TIMEOUT_SECONDS`，0 表示不限），可在爬虫配置或单次运行中覆盖；SSH、Docker、Agent 都会真正生效。长时间运行的爬虫请调整。
- 退出码为 0 但 Crawlo 关闭原因为 error 时，任务记为失败；errors 只统计 ERROR 行。
- 停止找不到进程的任务时返回 409，任务状态不变（不再误标为已取消）。
- 分布式运行暂时返回 501，V3 重做。

**权限**
- 普通用户只能看到自己团队的资源。没有加入任何团队的用户归入最早创建的团队；其他团队的资源对他们不可见。管理员不受影响。
- 审计日志只有管理员能看；非管理员不能再引用共享 Git 凭据。

**代码与 Git**
- Git 地址只接受 `https://`、`ssh://`、`user@host:path`。库里已有的 `http://`、`git://`、本地路径在克隆、拉取、推送时会报错，需要改地址。
- 上传的代码包会去掉 `.git`，因此不再是 git 仓库；含链接或特殊文件的包整体拒绝；超过 100 MB 返回 413。
- 文件接口不能访问 `.git`、符号链接和根目录。

**账号**
- 密码至少 8 位、不超过 72 字节；停用用户登录返回 403；重置密码的 query 传参已弃用，下一版本移除。
- 注册入口由后端开关 `ALLOW_OPEN_REGISTER` 控制，登录页据此显示或隐藏。

**接口**
- 删除：`/deploy/*`、`/projects/{id}/files*`、`/projects/{id}/versions`。
- 爬虫响应不再有 `git_password / git_ssh_key / git_passphrase`，改为 `has_*` 布尔字段。
- `/health` 精简，详细信息在 `/api/v1/monitoring/health/detail`（需管理员）。
- 仪表盘的 `deployments` / `containers` 固定为 0。

**其他**
- `start-dev.sh` 不再强杀占用端口的进程；`--local` 的含义改为 SQLite 模式。
- 备份脚本不再复制 `.env`；新增 uploads 备份和密钥指纹。**密钥丢失 = 库中凭据不可恢复**，请另行妥善保管 `.env`。
- 前端构建需要 Node ≥ 20.19。

## 5. 未验证的部分

以下在本次没有实际运行，升级到生产前请在测试环境验证：

- `docker compose up` 全流程（开发机没有 Docker，只做了静态检查）；
- MySQL 下的完整链路（进程内测试使用 SQLite）；
- SSH、Docker 执行器在新依赖下的实际运行（只确认能导入、命令生成正确）；
- 原有的黑盒测试脚本（`tests/*.py`）在新版本上的回归。
