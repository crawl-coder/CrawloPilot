# 升级须知：V3 P4 调度、告警、分布式与运行环境

适用于从 V3 P3 升级到 P4。变更明细见 [CHANGELOG](../../CHANGELOG.md)。

P4 有五个迁移，按顺序接在 `p3_params` 之后：`p4_schedule`、`p4_alerts`、`p4_distributed`、`p4_runtime`（head 为 `p4_runtime`）。
升级前请备份数据库、`uploads` 卷与 `.env`，`docker compose up -d --build` 时由 `migrate` 服务执行迁移；前端需要重新构建。

## 1. 调度

- 调度引擎改为数据库驱动：调度进程每 5 秒（`SCHEDULER_TICK_INTERVAL_SECONDS`）查询到期的调度并触发。原来的 APScheduler 内存任务与选主锁已移除，调度进程只需单个副本。
- 迁移把已有调度的 `created_at` 回填为间隔调度的锚点 `anchor_at`，把 `next_run_time` 换算成 UTC 的 `next_fire_at`（`next_run_time` 继续同步，兼容旧接口）。
- 新增调度选项：重叠策略（跳过 / 排队一个 / 允许并行，默认跳过）、错过补偿（跳过 / 补跑一次，默认跳过，`misfire_grace_seconds` 默认 1 小时）、版本策略（`revision_policy`，P4 只保存校验，触发仍用当前版本）。
- 自动重试在爬虫设置里配置，默认关闭（`max_attempts=1`）；启用后重试条件默认只有节点丢失和环境准备失败。重试按同槽位尝试次数唯一键防重，下一次触发到来时放弃剩余重试。
- `POST /schedules/{id}/run-now` 直接创建运行，失败时返回明确的原因。触发记录新增 `retry`、`skipped_misfire`、`skipped_retry` 结果，可用 `GET /schedules/{id}/fires` 查看。

## 2. 告警

- 告警引擎改为在调度进程里消费事件表并周期扫描；旧的进程内订阅与全局环境变量 `ALERT_WEBHOOK_URL` 已删除，请改用通知渠道。
- 通知渠道**必须绑定到规则**才会收到通知（此前是发给所有启用的渠道）。渠道支持钉钉（加签）、飞书（加签）、企微、邮件（SMTP）、通用 webhook（HMAC 签名）；配置加密存储，接口不回显密钥。
- 告警记录改为「规则 + 对象」一条，有触发中 / 已恢复两种状态，重复命中只累加次数；恢复后自动关闭（规则可开恢复通知）。迁移会回填已有规则的作用域与团队，旧的 `success_rate` 规则换算为错误率规则。
- 队列积压和死信两类规则在 P4 只建了类型，数据接入在分布式运行之后才会有实际触发。
- 接口变化：规则列表和记录列表改为 `{total, items}` 分页；规则与记录按团队隔离，平台级渠道仅管理员可见/可改。

## 3. 分布式运行与死信

- 新增「集群连接」（团队级或平台级 Redis 连接，地址加密、接口脱敏），在界面上管理。
- 运行对话框、调度和重试可以选择分布式模式与 worker 数量（需要 Agent v1 节点；分布式 + Docker、分布式 + 断点续爬在 P4 不支持）。
- 分布式运行的暂停 / 恢复 / 停止通过 Agent 执行 `crawlo cluster pause|resume|shutdown`；运行详情显示每个 worker 的状态与日志，部分 worker 失败而集群跑完时运行成功并带 `degraded` 标记。
- 新增「死信管理」页：按集群连接、项目、爬虫查看死信、单条或批量重投（与 `crawlo dead-letter retry` 操作一致）、丢弃。
- Agent 协议在 v1 内做了可选扩展（`worker_id`、`cluster` 指令等），旧 Agent 不受影响，但需要升级到新 Agent 才能运行分布式任务和接收集群控制指令。

## 4. 运行环境与断点续爬

- 项目与爬虫可设置运行时：`venv`（默认）或 `docker`，可选 Python 版本与 `extras`（如 `render`、`stealth` 对应 `crawlo[render]`）；平台配置 `CRAWLO_DEFAULT_VERSION` / `CRAWLO_ALLOWED_VERSIONS` 可钉住或限定 Crawlo 版本。调度时只会派给具备对应能力的服务器。
- Docker 运行时由 Agent 在本机执行：官方 runner 镜像 `crawlopilot/runner:<crawlo>-py<python>[-browser]`（镜像源见 `docker/runner/`），依赖层镜像 `crawlopilot/env:<env_key>` 按依赖摘要缓存，代码只读挂载不进镜像。**请先在节点上拉取或构建 runner 镜像**。
- 爬虫可开启「断点续爬」：运行中可「停止并保留断点」（发 SIGINT 让 Crawlo 保存检查点），之后「从断点继续」会新建一次运行并固定在同一台服务器、同一个代码版本、同一检查点目录（命令不带 `--fresh`）。其他运行仍带 `--fresh`。
- venv 环境缓存的键加入了 `extras`，已有的环境缓存会在首次使用时重建。
- 新增接口：`POST /api/v1/runs/{id}/stop`（`keep_checkpoint=true`）、`POST /api/v1/runs/{id}/resume`。

## 5. 未验证的部分

- MySQL 上的迁移；
- 真实的 Docker 运行时（镜像构建、容器运行、日志采集、非 root 权限），只用假的 `docker` 命令在测试中验证了参数与流程；
- 真实 Crawlo 1.8 + 真实 Redis 的多 worker 分布式端到端；
- 告警渠道的真实发送（钉钉 / 飞书 / 企业微信 / 邮件仅用本地 mock 验证了请求格式与签名）。
