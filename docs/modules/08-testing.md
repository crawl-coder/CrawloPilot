> 📖 模块导航：[导读](README.md) ｜ [docs 首页](../README.md)
> 🔗 上一篇：[前端页面](07-frontend.md)

# 测试

测试分两类：

- **进程内测试**（`backend/tests/`）：SQLite + FastAPI TestClient，不需要 MySQL、不需要启动服务，秒级跑完。改后端代码先跑这个，CI 里失败即阻断。
- **黑盒脚本**（仓库根目录 `tests/`）：对着已启动的后端和 MySQL 发 HTTP 请求，见下文各节。

## 进程内测试（backend/tests）

### 在本地跑

```bash
# 一次性：建虚拟环境并安装依赖（Python 3.12；venv 可以放在任意位置）
uv venv --python 3.12 /tmp/pilot-venv
uv pip install --python /tmp/pilot-venv/bin/python -r backend/requirements-dev.txt

# 运行
cd backend && /tmp/pilot-venv/bin/python -m pytest -q
```

不用 uv 也可以：`python3.12 -m venv .venv && .venv/bin/pip install -r backend/requirements-dev.txt`。

常用：`pytest -q tests/test_auth.py`（单个文件）、`pytest -q -k upload`（按名字筛）、`pytest -x`（遇错即停）。

### 它是怎么隔离的

都在 `backend/tests/conftest.py`，在导入 `app` 之前完成：

| 项 | 做法 |
|---|---|
| 数据库 | `DATABASE_TYPE=sqlite`，`SQLITE_PATH` 指向临时目录里的文件。应用自己的 engine 就是这个 SQLite，所以直接用 `SessionLocal()` 的代码（审计、调度、`/health`）也落在测试库；`get_db` 另外显式覆盖一次。导入后会断言 engine 确实指向临时文件，否则中止 |
| 开发者的 `.env` | `CRAWLOPILOT_ENV_FILE` 指向一个空文件。`config.py` 加载 `.env` 时会覆盖环境变量，不这样做测试会读到本机 `.env` 里的 MySQL 配置 |
| BigInteger 主键 | SQLite 只有 `INTEGER PRIMARY KEY` 会自增。conftest 里用 `@compiles(BigInteger, "sqlite")` 把它编译成 `INTEGER`，只在测试进程生效，模型和迁移不变 |
| 密钥 | 设置互不相同的 `JWT_SECRET_KEY`、`CREDENTIAL_ENCRYPTION_KEY`，`DEBUG=false`，走生产模式的启动校验 |
| 后台任务 | `BACKGROUND_TASKS_ENABLED=false`：`app/main.py` 的 lifespan 只检查迁移版本（只告警）和校验密钥，不做任务对账，不启动调度器、节点健康检查、日志清理、数据治理、Redis、心跳 reaper、告警引擎 |
| 上传目录 | `UPLOAD_DIR` 指向临时目录，会话结束后整个临时目录删除 |
| 用例之间 | 每个用例前 `create_all` 建表并写入种子数据，用例后删表。不用 `alembic upgrade head` 是为了速度；二者等价由 `tests/test_migrations.py` 保证 |
| 迁移 | `tests/test_migrations.py`：单一 head、空库 `upgrade head` 后与模型无差异（等价 `alembic check`，改了模型没写迁移会失败）、`scripts/migrate.py` 的存量库切换。设置 `CRAWLOPILOT_MIGRATION_MYSQL_URL` 时对 MySQL 也跑（CI 的 `migration-check-mysql`）。见 [迁移指南](../guides/migrations.md) |

### 可用的 fixtures

| fixture | 说明 |
|---|---|
| `client` | `TestClient`，进入时执行 lifespan |
| `seed` | 种子数据的 id：`team_a`、`team_b`、`admin`、`alice`、`bob`（自动生效） |
| `admin_token` / `user_token` / `user2_token` | 管理员、团队 A 的普通用户 alice、团队 B 的普通用户 bob，都走真实登录接口 |
| `login(username, password)` | 调登录接口，返回响应 |
| `make_project(...)` / `make_spider(...)` | 通过接口建项目、建爬虫的工厂函数 |
| `db_session` | 直接读写测试库 |
| `upload_dir` | 临时 `UPLOAD_DIR`，用例前后清空 |

`from conftest import API, auth` 可以拿到接口前缀和 `auth(token)` 请求头。

### 写新用例时注意

- SQLite 和 MySQL 有差异：没有 `GET_LOCK`、时区函数、`ON DUPLICATE KEY`，外键默认不强制。依赖这些行为的逻辑仍然要靠黑盒脚本在 MySQL 上验证。
- 需要后台任务的用例不要打开总开关，直接调用对应的服务函数。
- 不要在用例里连接外部主机、Redis 或 Docker。

## 验收测试（核心）

`tests/test_deployment_flow.py` 是**部署流程验收测试**，覆盖完整链路：

```text
登录 → 创建项目 → 创建爬虫 → 准备代码 → 运行 → 状态 → 日志 → 停止 → 数据库校验
```

运行方式（需先启动后端）：

```bash
cd backend && uvicorn app.main:app --host 0.0.0.0 --port 18000
cd .. && python tests/test_deployment_flow.py
```

当前通过率：18/18。

## 其他测试

| 文件 | 说明 |
|------|------|
| `tests/full_flow_test.py` | 前后端全流程联调（41/41，覆盖 13 个页面接口） |
| `tests/schedule_test.py` | 定时调度端到端（35/35，含 cron 真实触发/幂等/启停/once 自动停用/级联删除，约 4 分钟） |
| `tests/git_credentials_test.py` | Git 凭据体系端到端（34/34，个人凭据/团队凭据池/引用保护/脱敏） |
| `tests/ws_push_test.py` | WebSocket 日志与状态推送验证 |
| `tests/api_test.py` | API 全量冒烟（登录后逐接口校验） |
| `tests/test_pagination.py` / `tests/test_pagination_auto.py` | 分页行为专项 |
| `tests/integration/pages/` | 页面级联调（nodes/spiders/tasks） |
| `tests/unit/test_01_auth.py` | 认证单测（6/6） |
| `tests/unit/test_02_projects.py` | 项目单测（部分用例与分页/删除接口格式不匹配，待修） |
| `tests/unit/test_edge_cases.py` | 边界条件（已移除调度相关用例） |
| `tests/unit/test_performance.py` | 性能测试 |
| `tests/integration/` | 页面联调与集成流程 |
| `tests/scenarios/test_scenarios.py` | 真实场景 |
| `tests/project_assessment.py` | 项目评估报告生成器 |

## 手动验证脚本

开发过程中使用的端到端验证：

- 本地模式：运行 → 状态 pending→running→success → 详情/日志
- Docker 模式：建 docker 节点 → 运行 → 容器构建/执行/清理
- Agent 模式：建 agent 节点 → 启动 `agent/crawlo_agent.py` → 派发任务 → 停止指令
- WebSocket：`ws://127.0.0.1:18000/ws/tasks/{id}` 观察日志流与终态推送

## 已知问题

- ~~`test_02_projects` 有 3 个用例失败~~（2026-08-07 已修复 7/7：分页/删除断言兼容
  当前接口格式 + `APIClient.put` 参数修正 + 注册开关回退）
- 依赖 `pytest`、`aiomysql` 需在 `crawlo_pilot` 环境安装
