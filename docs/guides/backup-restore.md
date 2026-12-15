> 📖 [docs 首页](../README.md) ｜ 关联：[数据库迁移](migrations.md)

# 备份与恢复

> 适用：V3（3.0）起。脚本：`scripts/backup_database.sh`、`scripts/restore_database.sh`；
> 演练：`backend/scripts/backup_restore_drill.py`（CI 里由 `backend/tests/test_backup_drill.py` 执行）。

## 1. 备份什么

| 内容 | 位置 | 说明 |
|---|---|---|
| 数据库 | MySQL（compose 内 `mysql` 服务） | `mysqldump --single-transaction --quick --routines --triggers --hex-blob`：InnoDB 一致性快照，不锁表，备份期间平台可继续使用 |
| uploads 卷 | `UPLOAD_DIR`（compose 内 `/data/uploads`） | 代码包 `artifacts/`（运行按版本下载，丢了历史版本无法重跑）、Git 镜像 `git_mirrors/`、运行日志 `logs/`、旧代码目录 `project_*/` 与旧日志 `_task_logs/`；不含临时工作目录 `_run_work/` |
| 密钥指纹 | 清单里的 `credential_key_fingerprint` | `CREDENTIAL_ENCRYPTION_KEY` 的 SHA-256 前 12 位。**密钥本身不进备份** |
| 清单 | `manifest.txt` | 格式版本、备份时间、库名、迁移版本 `alembic_version`、每个文件的大小与 SHA-256 |

每次备份是一个目录：

```text
backups/crawlopilot_20261215_030000/
├── database.sql.gz
├── uploads.tar.gz
└── manifest.txt
```

`manifest.txt` 示例（纯文本，shell 与 Python 都能解析）：

```text
# CrawloPilot 备份清单（不含任何密钥；恢复脚本据此校验）
format=crawlopilot-backup/1
created_at=2026-12-15T03:00:00+0800
db_type=mysql
db_name=crawlopilot
alembic_version=p5_governance
credential_key_fingerprint=3f2a9c0d1b7e
file database.sql.gz 1834221 9b0c…（SHA-256）
file uploads.tar.gz 52377410 5e1f…
```

## 2. 怎么备份

```bash
# docker compose 部署：经 mysql / api-server 容器导出，口令取容器自身的环境变量
BACKUP_MODE=compose ./scripts/backup_database.sh

# 本机 / 外部 MySQL
DB_HOST=127.0.0.1 DB_USER=crawlopilot DB_PASS=... UPLOAD_DIR=/srv/crawlopilot/uploads \
  ./scripts/backup_database.sh

# 只看计划（检查依赖、打印将执行的命令与密钥指纹，不做任何事）
./scripts/backup_database.sh --dry-run
```

常用变量：`BACKUP_DIR`（默认 `<仓库>/backups`，目录权限 700）、`RETENTION_DAYS`（默认 30，按备份目录清理）、
`ENV_FILE`（读 `CREDENTIAL_ENCRYPTION_KEY` 算指纹，默认 `<仓库>/.env`）、`S3_BUCKET`（设置后 `aws s3 cp --recursive` 上传）。

### 频率建议

| 规模 | 建议 |
|---|---|
| 单机自用 | 每天一次（cron：`0 3 * * * cd /opt/crawlopilot && BACKUP_MODE=compose ./scripts/backup_database.sh`），保留 7–30 天 |
| 团队生产 | 每天全量 + 升级前手动一次；备份目录同步到另一台机器或对象存储；每季度做一次恢复演练 |
| 升级 / 迁移前 | **必须**手动备份一次（3.1 会删除旧表与旧列） |

uploads 里的 `logs/` 增长最快；日志保留期由 `RUN_LOG_RETENTION_DAYS` 控制，按需缩短以减小备份体积。

## 3. 密钥保管

- 库里的 Git / SSH 凭据、服务器管理通道口令、集群连接地址都用 `CREDENTIAL_ENCRYPTION_KEY` 加密（Fernet）。
  **密钥丢失 = 这些凭据全部不可恢复**；只恢复数据库而没有同一把密钥，凭据全部解不开。
- 备份脚本**不备份密钥，也不备份含密钥的 `.env`**，只在清单里记录指纹。请把密钥放在与备份**分开**的地方
  （密码管理器 / 密钥管理服务 / 离线介质），至少两人可取。
- 核对手上的密钥是否就是备份时那一把：

  ```bash
  printf '%s' "$CREDENTIAL_ENCRYPTION_KEY" | sha256sum | cut -c1-12   # macOS：shasum -a 256
  ```

  与 `manifest.txt` 的 `credential_key_fingerprint` 一致即可。
- `JWT_SECRET_KEY` 不影响数据：换了只是所有人需要重新登录。

## 4. 怎么恢复

1. 准备与备份时**同一把** `CREDENTIAL_ENCRYPTION_KEY`（写进 `.env` 或导出为环境变量）。
2. 停止会写库的进程：

   ```bash
   docker compose stop api-server scheduler      # compose
   ./start-dev.sh --stop                         # 本机开发
   ```

3. 先 dry-run：只校验，不改任何东西。

   ```bash
   BACKUP_MODE=compose ./scripts/restore_database.sh backups/crawlopilot_20261215_030000 --dry-run
   ```

   校验项（任一不通过就拒绝，退出码非 0）：
   - `manifest.txt` 存在、格式正确（退出码 3）；
   - 每个文件存在、大小与 SHA-256 与清单一致（退出码 3）；
   - 当前密钥的指纹与清单一致（退出码 4；确认要用别的密钥恢复时加 `--force`，**凭据将无法解密**）。
4. 正式恢复（会覆盖数据库并清空后重建 uploads）：

   ```bash
   BACKUP_MODE=compose ./scripts/restore_database.sh backups/crawlopilot_20261215_030000
   ```

   选项：`--yes` 不交互确认、`--skip-uploads` 只恢复数据库、`--skip-migrate-check` 不跑迁移检查。
5. 恢复后脚本自动运行 `scripts/migrate.py --check`（compose：`docker compose run --rm migrate python scripts/migrate.py --check`）：
   - 备份来自更旧的版本时会提示"需要 upgrade head"——正常启动即可（compose 的 `migrate` 服务会先执行迁移）；
   - 返回非 0 时按输出处理（见 [数据库迁移](migrations.md)），处理完再启动。
6. 启动：`docker compose up -d`。登录后到"升级待办"页确认服务器、调度状态。

> 旧格式备份（V3 之前的 `*.sql.gz` + `*_uploads.tar.gz` + `*_key_fingerprint.txt` 三个散文件，指纹为 8 位）
> 没有清单，恢复脚本会拒绝。手工恢复：`gunzip < x.sql.gz | mysql ...`，`tar xzf x_uploads.tar.gz -C <UPLOAD_DIR>`，
> 再用 `printf '%s' "$KEY" | sha256sum | cut -c1-8` 核对旧指纹。

## 5. 恢复演练

不需要 MySQL，只用 SQLite 与临时目录，几秒钟跑完：

```bash
cd backend && python scripts/backup_restore_drill.py            # 结束后删除临时目录
cd backend && python scripts/backup_restore_drill.py --keep     # 保留目录供查看
```

演练步骤：空库 `alembic upgrade head` → 写入团队 / 用户 / 项目 / 爬虫 / 调度 / 加密凭据样例与 uploads 文件 →
备份（SQLite 在线备份 API + uploads 打包 + 清单）→ 删除库文件与 uploads → 先用错误的密钥恢复（必须被拒绝且不写任何文件）
→ 用正确的密钥恢复 → 校验每张表行数、uploads 每个文件的 SHA-256 与备份前一致、迁移版本等于代码 head、
`migrate --check` 通过。CI 中由 `backend/tests/test_backup_drill.py` 执行，同时对两个 shell 脚本做 `bash -n`、
`--dry-run` 与 SQLite 端到端恢复测试。

生产环境的演练建议：每季度把最近一次备份恢复到一台隔离机器（另起一套 compose，**不要**连生产库），
跑 `restore_database.sh --dry-run` 再正式恢复，登录检查项目、调度、凭据（能解密说明密钥正确）。

## 6. MySQL 注意事项

- `--single-transaction` 只对 InnoDB 生效（CrawloPilot 的表都是 InnoDB）；备份期间不要做 DDL（升级迁移）。
- 大库加 `--quick`（已默认）避免把整表读进内存；`--hex-blob` 保证二进制列原样导出。
- 开启了 GTID 的实例导入到另一实例时，如报 `GTID_PURGED` 相关错误，导出时加 `--set-gtid-purged=OFF`
  （脚本未默认加：MariaDB 不认这个参数）。
- 恢复导入用的账号需要对目标库有建表 / 删表权限；compose 模式用容器内 root。
- 字符集：库与连接都是 `utf8mb4`（compose 的 mysql 服务已配置），导入时不要改成 `utf8`。
- 恢复到新实例前先建空库（compose 的 mysql 首次启动会按 `MYSQL_DATABASE` 自动建）。
