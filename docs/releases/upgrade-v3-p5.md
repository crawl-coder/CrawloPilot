# 升级须知：V3 P5 治理与收尾

适用于从 V3 P4 升级到 P5。变更明细见 [CHANGELOG](../../CHANGELOG.md)。从 V2 升级到 3.0，请依次阅读 [P0](upgrade-v3-p0.md)、[P1](upgrade-v3-p1.md)、[P2](upgrade-v3-p2.md)、[P3](upgrade-v3-p3.md)、[P4](upgrade-v3-p4.md) 和本文。

P5 有两个迁移：`p5_governance`（调度暂停原因两列、`task_instance.created_at` 索引）和 `p5_fixes`（旧 Agent 令牌哈希化、`task_instance.paused_at`），head 为 `p5_fixes`。升级前按 [备份与恢复](../guides/backup-restore.md) 做一次新格式备份。

## 1. 旧执行器默认关闭（重点）

- `LEGACY_EXECUTORS` 默认改为 `false`。关闭后，目标是旧节点（SSH / Docker / 旧 Agent）的运行、新建旧节点、把调度改为旧节点目标都返回 400，提示为该服务器安装 Agent v1。
- 本地执行仍只由 `LOCAL_EXECUTOR_ENABLED` 控制，与本开关无关。
- 调度进程启动时以及每 10 分钟（`SCHEDULE_AGENT_CHECK_INTERVAL_SECONDS`，0 = 只在启动时）检查一次：目标跑不了的启用调度会被**自动停用**，记录暂停原因、写一条触发记录 `paused_no_agent` 和系统审计。判断规则：
  - 旧节点目标：总是暂停；
  - 指定服务器：服务器不存在或没装 Agent v1 时暂停；
  - 按标签 / 任意：没有任何团队可见、已装 Agent v1、标签匹配的服务器时暂停；
  - 不选目标（本地执行）：不暂停；
  - 只看是否装了 Agent v1，不看在线、排空、维护等临时状态。
- 被暂停的调度在目标仍跑不了时重新启用会返回 409；装好 Agent 后再启用即可。
- 确实还需要旧执行器时，临时设 `LEGACY_EXECUTORS=true`（3.1 删除旧执行器代码）。

## 2. 升级待办

- 新增「升级待办」页（`GET /api/v1/governance/todos`）：被暂停的调度、未装 Agent v1 的服务器与旧节点、`host` 为空的 Git 凭据、未绑定渠道的告警规则、没有当前版本的项目、需改密 / 弱口令的管理员计数。
- 平台管理员看全平台；团队 maintainer 及以上看本团队（不含平台级资源）。
- **升级后请先打开这个页面，逐项处理。**

## 3. 权限

- 每个接口都显式声明了所需权限，有覆盖测试保证不再遗漏。
- 平台级判断从「是否超级管理员」收窄为权限码（`platform:teams` / `platform:nodes` / `platform:credentials` / `platform:system` 等）。平台管理员的登录会话行为不变；**平台管理员创建的 API Token 现在遵守作用域**，作用域里没有对应 `platform:*` 码时，不再能看全部团队、全部服务器、平台级集群连接或使用本地执行。请检查自动化脚本用的 Token 作用域。
- 告警规则、告警记录、通知渠道、集群连接的写按钮按资源所属团队判断权限。

## 4. 仪表盘

- 仪表盘接口 `GET /api/v1/monitoring/dashboard` 结构整体更换（`team_id`、`range=24h|7d|30d`），只统计调用者可见团队的数据（此前所有人看到全平台数据）；V2 遗留字段 `deployments` / `containers` / `projects` / `tasks` / `nodes` 已删除。依赖旧字段的外部脚本需要调整。
- 成功率口径：时间窗口内 成功 /（成功 + 失败 + 超时 + 丢失）。

## 5. 备份与恢复

- 备份脚本改为每次一个目录：`database.sql.gz`、`uploads.tar.gz`（不含运行工作目录）和 `manifest.txt`（迁移版本、文件大小与 SHA-256、加密密钥指纹）。
- 恢复脚本先校验清单与密钥指纹（不一致拒绝，`--force` 例外），恢复后运行 `migrate.py --check`。**旧的三个散文件格式的备份不能用新脚本恢复**，需按文档手工恢复。
- 新增 SQLite 演练 `backend/scripts/backup_restore_drill.py`。详见 [备份与恢复](../guides/backup-restore.md)。

## 6. 其他

- 用户管理页新增「全部 API Token」（平台管理员查看 / 吊销）；团队页改为页签（成员、资源概览、密钥、Git 凭据、告警渠道）。
- 前端 Element Plus 样式改为按需加载，需要重新构建前端。

## 7. 发版前补修带来的行为变化

计划复核（见 [V3 重构计划](../v3-refactor-plan.md) 第 12 节）后补修的问题，以下行为有变化：

- **Git 凭据复核**：修改项目 `git_url` / `source_type` 时，若项目已绑定凭据，会按新地址重新校验（个人凭据只有所有者能改、团队凭据须属于项目团队、主机须一致），不满足需同时更换或清空凭据。同步时再次复核，凭据停用 / 删除 / 主机不符时同步失败且不发送凭据（不再退回匿名访问）；**`host` 为空的凭据只有管理员手动触发的同步可用，自动同步会失败**，请为这类凭据补上 host。
- **删除项目会级联**：停用其调度、取消排队中的运行、停止运行中的运行；已删除项目及其爬虫、调度、版本接口返回 404，不能再为其创建运行（调度触发记为失败）；运行历史仍可查看。
- **爬虫 `entry_file`** 只接受空或 `run.py`；存量脚本入口爬虫仍可运行，修改时只能保持原值或清空。
- **运行对话框** 去掉了"使用最新代码"开关，运行固定使用项目当前版本。
- **调度触发** 占槽时先写一条 `pending` 触发记录；触发进程中断后由调度进程补记为 created / failed（`SCHEDULE_FIRE_PENDING_STALE_SECONDS`，默认 900 秒）。
- **运行计数**（爬虫、调度的运行 / 成功 / 失败次数）改为从运行记录聚合，随运行记录清理而减少；累加列停止写入（3.1 删除）。
- **告警**：`queue_backlog` 改读 Crawlo 1.8 统计键 `queue/backlog`；`dead_letter`、`runtime_alert` 暂不可用（不能新建，已有规则标注"暂不可用"）。
- **后台作业**（项目同步、服务器 Agent 安装 / 升级 / 诊断）改为写库排队，由 scheduler 或 all 角色进程执行。**以 `PROCESS_ROLE=api` 部署时必须同时运行 scheduler 进程**。陈旧作业按 `JOB_STALE_SECONDS`（默认 1800）标为失败，服务器不再因残留作业卡死。
- **日志保留** 统一为 `RUN_LOG_RETENTION_DAYS`（也清理旧 `_task_logs`），`TASK_LOG_RETENTION_DAYS` 已弃用；清理随 gc 周期（默认每小时）。
- **旧执行器关闭时**（默认）：旧 Agent 协议 `/api/v1/nodes/agent/*` 返回 410；旧节点测试连接、健康检查、激活返回 410；`/nodes/{id}/containers` 返回空列表；调度进程不再做旧节点健康检查与 Docker 镜像清理，服务器探测不再连旧通道。
- **旧 Agent 令牌** 只存 SHA-256，节点详情查不到令牌，只能轮换；回滚 `p5_fixes` 后旧 Agent 需重新轮换令牌。
- **单用户隔离的服务器**（任务与 Agent 同权限运行）不能设为全平台共享，已共享的列入升级待办；界面会提示该风险。
- **单机暂停** 保留：暂停期间超时计时冻结，不因暂停判失联；暂停超过 `RUN_PAUSE_MAX_SECONDS`（默认 24 小时，0 = 不限）自动停止。
- `migrate.py --check` 在 `p3_code` 之前会输出存量项目拆分 / 合并清单，并列出 `team_id` 为空的资源（需人工处理），支持 `--format json`。

## 8. 未验证的部分

- MySQL 上的迁移（含 `p5_governance`）与备份恢复脚本的 MySQL 路径（只做了语法检查与 dry-run）；
- 前端只做了构建验证，样式按需加载后的主题、弹窗、消息提示需要在浏览器里人工检查一遍；
- `docker compose up` 全流程。
