# 升级须知：V3 P1 基座

适用于从 V3 P0（`develop` 79f0f2f）或更早版本升级到 P1（`develop` 275a76f 起）。
从 V2 直接升级的，请先阅读 [P0 升级须知](upgrade-v3-p0.md)。变更明细见 [CHANGELOG](../../CHANGELOG.md)。

P1 **改动了数据库结构**（新迁移基线 + 两个迁移），并让所有旧登录失效。请在测试环境演练后再升级生产。

## 1. 数据库：切换到新迁移基线（必读）

P1 把 alembic 迁移链重建为单一 head（基线 `v3_baseline`），旧迁移链归档到 `backend/alembic/versions_legacy/`。应用启动时不再自动建表，建表与升级只由 `migrate` 服务（`scripts/migrate.py`）完成。

1. **备份数据库**：`mysqldump --single-transaction crawlopilot > backup-before-p1.sql`；同时备份 uploads 卷与 `.env`。
2. **先检查**：`docker compose run --rm migrate python scripts/migrate.py --check`。脚本把库结构与新基线对比，列出"可自动补齐""保留不动""无法自动处理"三类差异。
3. **处理"无法自动处理"的项**。按旧迁移链推测，常见的有：
   - `spider.spider_type` 是旧的大写 ENUM 且没有 `crawlo`；
   - `alert_*` 表的枚举存的是小写值；
   - `schedule.spider_id` 有指向已删除爬虫的行。

   按清单人工修正后重新 `--check`，直到没有这类项。确认差异无害的，也可以加 `--accept-unresolved` 继续（请保存输出）。
4. **升级**：`docker compose up -d`。`migrate` 会补齐缺失的表、列、索引、外键，把 `alembic_version` 改记为 `v3_baseline`，再依次执行 `p1_runs`、`p1_accounts`（含数据回填）。有阻断项时它以 1 退出，`api-server` 不会启动，库不会被修改。

旧版本遗留的多余表（如 `proxy_pool`、`api_config`）保留不动。回滚请恢复备份。详见 [迁移指南](../guides/migrations.md)。

**注意**：MySQL 上的迁移只做过离线 SQL 检查和 CI 检查，没有在真实的存量库上演练过，务必先在测试环境用生产库的副本跑一遍。

## 2. 账号与权限

- **所有用户需要重新登录**：登录令牌新增版本号，旧令牌全部失效。
- **默认团队过渡规则已移除**。迁移按下面的规则回填团队成员关系，迁移后每个人能看到的范围与 P0 相同：
  - 原管理员 → 平台管理员，并以 owner 身份加入每个团队；
  - 已有团队归属的用户保留原归属，原 `user` 角色 → developer；
  - 不属于任何团队的用户加入默认团队（最早创建的团队）；**没有任何角色的用户（多为自助注册）→ viewer，只读，不能运行任务**，需要管理员按需提升。
- 迁移之后新建的用户，必须由管理员加入团队才能看到资源。
- 团队内角色：

  | 角色 | 能做什么 |
  |---|---|
  | viewer | 只读（不含审计） |
  | developer | + 改爬虫设置、上传 / 同步代码、运行和停止任务、管理调度 |
  | maintainer | + 增删项目和爬虫、删除任务、管理告警规则、管理成员、读本团队审计 |
  | owner | + 管理团队本身 |

  节点、服务器、告警渠道、共享 Git 凭据仍然只有平台管理员能管理。
- 原管理员口令仍是 `admin123` 的账号，迁移后首次登录必须先改密；管理员重置他人密码后，对方下次登录也必须先改密。
- 连续 5 次登录失败锁定 15 分钟（`LOGIN_MAX_FAILURES`、`LOGIN_LOCK_MINUTES` 可调）。
- 开放注册（`ALLOW_OPEN_REGISTER=true`）得到的账号处于"待审批"状态，由管理员在用户管理页审批。
- **Prometheus 抓取 `/metrics`**：普通用户的登录令牌会返回 403，请由管理员创建一个作用域为 `metrics:read` 的 API Token，在抓取配置里用 `Authorization: Bearer cpt_...`。
- **反向代理部署需要配置 `TRUSTED_PROXIES`**（代理的 IP 或网段），否则登录日志和审计里记录的是代理的 IP。
- 告警确认需要 maintainer 及以上。审计接口返回 `{total, items}`，maintainer 只能看本团队的记录。
- 接口变化：`/auth/me` 不再返回 `roles`，改为 `is_superuser`、`must_change_password`、`teams`；`/users/roles` 已删除，改用 `/teams/roles`。

## 3. 执行

- **任务不再在可变的代码目录里运行。** 每次派发前把代码目录打成一个代码包并钉住，本地 / SSH / Docker 从解出的工作目录 `uploads/_run_work/<任务号>/code` 运行，24 小时后清理（`RUN_WORKDIR_RETENTION_HOURS`）。爬虫若把输出文件写在当前目录，请改为绝对路径或写入数据库。
- 每次派发都会读一遍代码目录做打包，代码目录很大时派发会变慢。代码包保存在 `uploads/artifacts/`，按引用与保留天数（`CODE_REVISION_RETENTION_DAYS`，默认 30）回收。
- 新增"停止中""失联"两个任务状态。
  - 控制面重启后无人接管的任务，在心跳超时（`RUN_HEARTBEAT_TIMEOUT_SECONDS`，默认 120 秒）后判为失联；原来是最长 24 小时才判失败。`TASK_STALE_HOURS` 不再使用。
  - 排队超过 10 分钟没被领取的任务判为失败（`RUN_QUEUE_TIMEOUT_SECONDS`，0 关闭），包括 Agent 满载时排队的任务。
- 停止排队中的任务直接取消；停止运行中的 Agent 任务后先进入"停止中"。
- 重试沿用原任务的代码版本，需要用最新代码时加 `use_latest_code=true`。
- Agent 的代码摘要改为真实内容摘要，Agent 升级后首次运行会重新下载一次代码，无需改 Agent。
- 配置了 Redis 时的 Redis 心跳回收已删除。

## 4. 未验证的部分

- MySQL 存量库的基线切换与 P1 迁移（只做了离线 SQL 与 CI 检查）；
- `docker compose up` 全流程；
- SSH、Docker 执行器从代码包运行的实际效果（本地执行器已用 Crawlo 1.8 端到端验证）；
- 前端除项目、爬虫列表外，爬虫详情、任务、调度页的按钮尚未按权限隐藏（后端会拒绝）。
