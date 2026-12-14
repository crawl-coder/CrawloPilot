# 数据库迁移

V3 P1 起，CrawloPilot 的数据库结构只由 alembic 迁移决定（`docs/v3-refactor-plan.md` 6.5 节、附录 A.3 R10）。

## 1. 现状一览

| 项 | 说明 |
|---|---|
| 迁移链 | `backend/alembic/versions/`，**单一 head**；第一条是基线 `v3_baseline`（当时模型的完整建表） |
| 旧迁移链 | 归档在 `backend/alembic/versions_legacy/`（22 个文件，两个 head：`e1f2g3h4i5j6`、`z9x8c7v6b5n4`），alembic 默认不扫描，只作历史参考和存量库切换用 |
| 执行入口 | `backend/scripts/migrate.py`（compose 的 `migrate` 服务、`start-dev.sh` 都调用它） |
| 应用启动 | 不再 `create_all`；只检查 `alembic_version` 是否等于当前 head，不是则打 WARNING |
| 测试 | 进程内测试每个用例用 `create_all` 建表（快）；`tests/test_migrations.py` 保证 `upgrade head` 的结果与模型一致，二者等价 |
| CI | `backend-inprocess-test` 跑 SQLite；`migration-check-mysql` 对 MySQL 8 再跑一遍 `tests/test_migrations.py` |

## 2. 新增一个迁移

改了 `app/models` 就必须同时写迁移，否则 `tests/test_migrations.py::test_upgrade_head_matches_models` 失败
（它等价于 `alembic check`：空库 upgrade head 后与模型对比必须无差异）。

```bash
cd backend
# 1) 用空的 SQLite 库生成（不要对生产库/开发库 autogenerate：存量库里多出的旧表会被生成成 drop_table）
export CRAWLOPILOT_ENV_FILE=/dev/null DATABASE_TYPE=sqlite SQLITE_PATH=/tmp/autogen.db \
       JWT_SECRET_KEY=$(openssl rand -hex 32) CREDENTIAL_ENCRYPTION_KEY=$(openssl rand -hex 32)
rm -f /tmp/autogen.db
alembic upgrade head
alembic revision --autogenerate -m "简短说明"
# 2) 人工审阅生成的文件（见下方清单）
# 3) 验证
alembic upgrade head && alembic check
python -m pytest -q tests/test_migrations.py
```

审阅清单：

- **两种方言都要能跑**：生产是 MySQL，本地开发与测试是 SQLite。`env.py` 开了 `render_as_batch=True`，
  autogenerate 会把 ALTER 包进 `op.batch_alter_table`：SQLite 上是"建新表—拷数据—删旧表—改名"，MySQL 上仍是普通 ALTER。
- **约束要有名字**：SQLite 的 batch 模式删除/修改约束时需要名字。新增外键、唯一约束请显式命名
  （如 `fk_<表>_<列>`、`uq_<表>_<列>`），模型里也写上同样的 `name=`。
- **删除基线里的外键**：基线里的外键沿用模型现状、没有名字，MySQL 自动命名为 `<表>_ibfk_N`，
  而且新建库与存量库的 N 可能不同。不要硬编码名字，在迁移里用 `sa.inspect(op.get_bind()).get_foreign_keys(表)`
  按列查出实际名字再删。
- **不可空的新列**：已有数据的表上加 NOT NULL 列必须给 `server_default`（或者先加可空列、回填、再改 NOT NULL）。
- **Enum**：模型里 `Enum(SomeEnum)` 默认存的是**名字**（大写），`values_callable` 才存值；MySQL 是原生 ENUM，
  加枚举成员要写迁移（`op.alter_column(..., type_=sa.Enum(...), existing_type=...)`），SQLite 上是 VARCHAR。
- **数据迁移**：需要改数据的迁移用 `op.get_bind()` 执行，写成幂等的，并考虑大表的耗时与锁。
- **不要用 `information_schema`**：存在性判断用 `sa.inspect(op.get_bind())`，两种方言通用。
- **downgrade**：尽量写；无法无损回滚的（删列、删表、改类型丢精度）在 downgrade 里 `raise NotImplementedError`
  并在文件头注明，不要写一个"看起来能跑但丢数据"的 downgrade。
- 一个 PR 里如果有多人各自加了迁移，合并前确认仍是单一 head（`alembic heads`；`test_single_head_and_legacy_chain_archived` 会检查）。

## 3. migrate.py 的行为

```bash
python scripts/migrate.py                      # 迁移 + init_db.py（幂等）
python scripts/migrate.py --check              # 只检查：打印库的状态与切换计划，不做任何修改
python scripts/migrate.py --accept-unresolved  # 存量库切换：跳过无法自动处理的差异，继续切换
python scripts/migrate.py --skip-legacy-upgrade  # 存量库切换前不跑旧链的 upgrade heads
python scripts/migrate.py --skip-init          # 不运行 init_db.py
```

| 库的状态 | 判定 | 处理 |
|---|---|---|
| 空库 | 除 `alembic_version` 外没有表 | `alembic upgrade head` |
| 新链 | `alembic_version` 的值属于 `alembic/versions` | `alembic upgrade head` |
| 存量库（旧链） | 值属于 `alembic/versions_legacy` | 见第 4 节 |
| 存量库（无版本） | 有表但没有 `alembic_version` 记录（早期只靠启动时 `create_all` 建的库） | 同第 4 节，跳过 4.1 |
| 未知 | 值两条链都不认识（多半是用更新版本的代码迁移过） | 退出码 2，不做任何修改 |

退出码：0 成功；1 有无法自动处理的差异（未做任何修改）；2 状态未知或复核失败。

## 4. 存量库切换到新基线

已有的生产库（MySQL）停在旧链的某个 head 上。第一次运行 P1 的 `migrate.py` 时自动切换：

1. **走完旧链**：用归档目录执行 `alembic upgrade heads`（保留旧迁移里的数据迁移；
   P0 的 migrate.py 已经执行过，通常是空操作）。
2. **与基线对比**：用 alembic 的 `compare_metadata` 把库结构与**基线**（`v3_baseline` 建出的结构，
   不是当前模型——基线之后的迁移还要照常执行）对比，差异分三类：

   | 类别 | 内容 | 处理 |
   |---|---|---|
   | 可自动补齐 | 缺表；缺可空列；缺索引；缺唯一约束 / 外键且现有数据满足（先查重复值、孤儿行）；MySQL ENUM 只缺成员（如 `task_instance.status` 缺 `PAUSED`/`CANCELLED`） | 补上 |
   | 保留不动 | 多出的旧表（如 `proxy_pool`、`api_config`、`apscheduler_jobs`）；多出的可空列、普通索引、外键；库里可空而基线 NOT NULL；注释 | 只打印，不删除 |
   | 无法自动处理 | 列类型不同（含 ENUM 成员不是子集，如旧的大写 `spidertype`）；库里 NOT NULL 而基线可空；多出的不可空且无默认值的列；多出的唯一索引/约束；同名索引定义不同；数据不满足要补的唯一约束/外键；缺不可空且无默认值的列 | 打印清单，**不做任何修改**，退出码 1 |

3. 没有阻断项：执行补齐 → 再对比一次确认无可补项 → `alembic_version` 清空并写入 `v3_baseline` →
   `alembic upgrade head`（执行基线之后的迁移）→ `init_db.py`。

建议的上线步骤：

```bash
# 0) 备份（必须）
mysqldump --single-transaction --routines crawlopilot > backup-before-p1.sql
# 1) 先只检查，看清单
docker compose run --rm migrate python scripts/migrate.py --check
# 2) 有"无法自动处理"的项：人工修正（SQL 改列类型、清理孤儿行、删除多余列等），再 --check，直到没有阻断项；
#    或确认这些差异对运行无害后，用 --accept-unresolved 继续（清单会记录在输出里，请保存）
# 3) 正式切换（compose 启动时 migrate 服务会自动执行同样的步骤）
docker compose up -d
```

注意：

- MySQL 的 DDL 不在事务里。补齐步骤中途失败时，已执行的项不会回滚；修正问题后直接重跑 `migrate.py`，
  计划会重新计算，已补上的不会重复执行。
- 补外键前会检查孤儿行（如 `schedule.spider_id` 指向已删除的爬虫）。有孤儿行时列为阻断项：
  先把这些行的外键列置空或删除行，再重跑。
- 切换后用新版本的代码对存量库运行 `alembic check` 会报出"保留不动"的那些差异（多出的旧表等），
  这是预期的；以后的 autogenerate 一律对空库做（见第 2 节）。

## 5. 回滚

- **代码回滚到 P0**：P0 的 `migrate.py` 认不出 `v3_baseline`（它只认旧链），会以 alembic 的
  "Can't locate revision" 失败。回滚前恢复第 4 节的备份；或者在确认结构没有被基线之后的迁移改过的前提下，
  手工把 `alembic_version` 改回旧链的两个 head：

  ```sql
  DELETE FROM alembic_version;
  INSERT INTO alembic_version VALUES ('e1f2g3h4i5j6'), ('z9x8c7v6b5n4');
  ```

  切换时补上的表、列、索引、外键都是模型里本来就有的，P0 代码可以直接使用。
- **单个迁移回滚**：`alembic downgrade -1`。生产上执行前先备份，并确认该迁移的 downgrade 是无损的。
- **不要对基线执行 downgrade**（`alembic downgrade base`）：它会删除全部表，只用于空库和测试。
