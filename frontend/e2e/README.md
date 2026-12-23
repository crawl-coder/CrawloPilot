# 前端端到端测试（Playwright）

真实启动整套服务，在浏览器里操作界面：

| 组件 | 方式 | 默认端口 |
| --- | --- | --- |
| 后端 | SQLite、随机密钥、`PROCESS_ROLE=all`，先 `scripts/migrate.py` 再 uvicorn | 18100 |
| 前端 | `vite build`（产物在临时目录）+ `vite preview`，`/api` 代理到后端 | 3100 |
| 本机 Agent v1 | 平台接口建服务器 `e2e-local` → 生成注册令牌 → `agent/crawlo_agent_v1.py --python $CRAWLO_TEST_PYTHON` | — |
| Crawlo 演示站点 | `$CRAWLO_DEMO_SERVER --port 9150` | 9150 |
| mock webhook | `e2e/stack/mock-webhook.js`，记录请求体与查询参数（`GET /_requests?path=`）；钉钉 / 飞书 / 企微渠道也指向它 | 9151 |
| mock SMTP | 同一进程里的最小 SMTP 服务（不加密、不认证），收到的邮件记为 `path=/_smtp` | 9153 |
| Redis（可选） | PATH 里有 `redis-server` 时起一个专用实例（分布式运行 / 死信 / 集群连接用例），否则这些用例跳过 | 9152 |
| HTTPS Git 服务器（可选） | `e2e/stack/git-https-server.js`：`openssl` 生成仅限 127.0.0.1 的自签证书 + `git http-backend`（只读）；后端进程通过 `GIT_SSL_CAINFO` 只信任这张证书。没有 `openssl` 时 Git 同步用例跳过 | 9154 |
| 第二个后端（按需） | `startExtraBackend()`：开放注册用例单独起一个 `ALLOW_OPEN_REGISTER=true` 的后端（独立 SQLite），浏览器用 `page.route` 把 `/api` 转发过去；用例结束即停止 | 18101 |

所有数据（SQLite 库、上传的代码包、运行日志、Agent 状态目录、前端构建产物）都在临时目录
`/tmp/pilot_e2e/stack-<随机>` 里，结束时停止全部进程并删除。截图 / trace / HTML 报告在
`/tmp/pilot_e2e/test-results`、`/tmp/pilot_e2e/report`，不进仓库。

## 运行

```bash
cd frontend
npm ci
npx playwright install chromium

export CRAWLOPILOT_PYTHON=/path/to/venv/bin/python          # 装好 backend/requirements.txt 的解释器（默认 python3）
export CRAWLO_TEST_PYTHON=/path/to/crawlo/.venv/bin/python   # 必填：装有 crawlo（与 aiohttp）的解释器
export CRAWLO_DEMO_SERVER=/path/to/Crawlo/examples/simple_quickstart/demo_server.py   # 必填

npm run e2e                                  # 全部用例（250 个，约 15 分钟）
npm run e2e -- specs/projects.spec.js        # 单个文件
npm run e2e -- --grep 主流程                  # 按名称
```

反复调试时可以让栈常驻，测试复用它（不必每次重建）：

```bash
npm run e2e:stack                                        # 终端 1：启动并保持运行，Ctrl+C 停止
E2E_STACK_STATE=/tmp/pilot_e2e/stack-state.json npm run e2e -- flows/   # 终端 2
```

其他环境变量：`E2E_BACKEND_PORT` / `E2E_FRONTEND_PORT` / `E2E_DEMO_PORT` / `E2E_WEBHOOK_PORT` /
`E2E_REDIS_PORT` / `E2E_SMTP_PORT` / `E2E_GIT_PORT` / `E2E_EXTRA_BACKEND_PORT`（改端口）、`E2E_OPENSSL`（openssl 路径）、`E2E_REDIS_SERVER`（redis-server 路径）、`E2E_FRONTEND_MODE=dev`（改用 vite dev，
调试前端时用；dev 模式首次访问新页面会因依赖预构建整页刷新，可能造成偶发失败）、`E2E_KEEP_TMP=1`（保留临时目录排查）、
`E2E_OUTPUT_DIR`（测试产物目录）、`E2E_TMP_ROOT`（临时目录根，默认 `/tmp/pilot_e2e`）。

CI：不在每次提交的默认流水线里（需要 Crawlo 解释器）。`.github/workflows/e2e.yml` 每天北京时间 03:30 定时运行一次，
也可在 Actions 页面手动触发（检出 Crawlo 仓库、安装依赖后运行全部用例并上传报告）。

覆盖矩阵（每个栏目的功能点 → 用例、未覆盖原因、关联流程、已知缺陷）见 [COVERAGE.md](COVERAGE.md)。

## 目录

- `stack/stack.js`：启动 / 停止整套服务（global-setup / global-teardown 调用；`node e2e/stack/stack.js up` 手动启动）
- `fixtures/index.js`：`test`（`stack` / `api` / `adminPage` 夹具）、管理员 API 客户端与数据准备（`seedProject`、`startRun`、`waitRun`…）
- `fixtures/crawlo-project.js`：现场生成 Crawlo 项目压缩包（以 `examples/hello_crawlo` 为模板，起始地址指向演示站点）；
  爬虫种类 `ok`（3 条 item）/ `fail`（start_requests 抛异常）/ `slow`（逐页慢爬，用于停止与断点续爬）/ `secret`（打印环境变量与其哈希，验证日志打码与密钥轮换）/
  `pausable`（12 页约 15 秒，暂停 / 恢复、排空）/ `degrade`（分布式时一个 worker 故意失败）/ `deadletter`（坏地址进入死信流）/ `tagged`（打印代码版本标记）
- `fixtures/*-helpers.js`：各组用例的界面操作辅助（`dist-helpers.js` 分布式 / 死信，`git-helpers.js` 本地 Git 仓库与提交）
- `specs/`：每个栏目一个 spec（栏目功能单独测试）
- `flows/`：栏目之间的关联流程

## 约定

- 每个用例用唯一名称（`uniqName` / `uniqIdent`），互不依赖、可单独运行；用例串行执行（`workers: 1`），
  因为它们共用一台本机服务器（服务器维护流程会短暂把它设为维护，结束时恢复）。
- 前置数据可以直接调接口准备，被测功能本身通过界面操作。
- 登出 / 改密会吊销该账号的全部登录 token：这类用例只在专用账号上做，不动 `admin`。
- 告警规则限定到用例自己建的爬虫，用完删除，避免被其他用例的失败运行触发。
- 极少数接口无法构造的前置数据（待审批账号、把调度创建时间回拨到统计窗口之前）直接改栈的 SQLite 库（`markUserPending` / `sqliteExec`）。
- 已知缺陷用 `test.fail(true, 原因)` 锁定现状（修复后该用例会报"意外通过"，届时去掉 `test.fail`）。
