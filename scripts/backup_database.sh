#!/bin/bash
#===============================================================================
# CrawloPilot 备份：MySQL + uploads 卷 + 凭据密钥指纹 + 备份清单
#
# 用法：
#   BACKUP_MODE=compose ./scripts/backup_database.sh          # docker compose 部署（经容器执行）
#   DB_HOST=127.0.0.1 DB_USER=crawlopilot DB_PASS=... ./scripts/backup_database.sh   # 本机 / 外部 MySQL
#   ./scripts/backup_database.sh --dry-run                    # 只打印计划与检查依赖，不做任何事
#
# 每次备份生成一个目录 $BACKUP_DIR/crawlopilot_<时间>/：
#   database.sql.gz   mysqldump --single-transaction（InnoDB 一致性快照，不锁表）
#   uploads.tar.gz    UPLOAD_DIR 全量：代码包 artifacts/、Git 镜像 git_mirrors/、运行日志 logs/、
#                     旧代码目录 project_*/、旧日志 _task_logs/（不含临时工作目录 _run_work/）
#   manifest.txt      格式版本、时间、库名、迁移版本 alembic_version、凭据密钥指纹、
#                     每个文件的大小与 SHA-256（恢复脚本据此校验）
#
# 重要：库里的 Git / SSH 凭据与集群连接用 CREDENTIAL_ENCRYPTION_KEY 加密。
#   本脚本不备份密钥（也不备份含密钥的 .env），只记录密钥 SHA-256 的前 12 位作为指纹；
#   恢复时 restore_database.sh 用它核对手上的密钥。密钥丢失 = 凭据不可恢复，请另行保管。
# 详见 docs/guides/backup-restore.md。
#===============================================================================

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

BACKUP_MODE="${BACKUP_MODE:-host}"            # host | compose
BACKUP_DIR="${BACKUP_DIR:-$PROJECT_ROOT/backups}"
ENV_FILE="${ENV_FILE:-$PROJECT_ROOT/.env}"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
DB_NAME="${DB_NAME:-crawlopilot}"
DB_USER="${DB_USER:-crawlopilot}"
DB_PASS="${DB_PASS:-}"
DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-3306}"
# host 模式下的 uploads 目录（与后端 UPLOAD_DIR 一致；默认是 backend 工作目录下的 uploads）
UPLOAD_DIR="${UPLOAD_DIR:-$PROJECT_ROOT/backend/uploads}"
COMPOSE_UPLOAD_DIR="${COMPOSE_UPLOAD_DIR:-/data/uploads}"
RETENTION_DAYS="${RETENTION_DAYS:-30}"
DRY_RUN=0

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }

usage() {
    sed -n '3,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    echo "选项：--dry-run  只打印计划；--output DIR  备份根目录（默认 \${BACKUP_DIR}）；-h/--help"
}

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1 ;;
        --output) shift; BACKUP_DIR="${1:?--output 需要目录}" ;;
        -h|--help) usage; exit 0 ;;
        *) log_error "未知参数：$1"; usage; exit 2 ;;
    esac
    shift
done

TARGET="$BACKUP_DIR/crawlopilot_${TIMESTAMP}"

compose() {
    (cd "$PROJECT_ROOT" && docker compose "$@")
}

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | cut -d' ' -f1
    else
        shasum -a 256 "$1" | cut -d' ' -f1
    fi
}

sha256_str() {
    if command -v sha256sum >/dev/null 2>&1; then
        printf '%s' "$1" | sha256sum | cut -d' ' -f1
    else
        printf '%s' "$1" | shasum -a 256 | cut -d' ' -f1
    fi
}

file_size() {
    wc -c < "$1" | tr -d ' '
}

# .env 里的值（去掉引号）；文件不存在时为空
read_env_value() {
    local key=$1
    [ -f "$ENV_FILE" ] || return 0
    grep -E "^${key}=" "$ENV_FILE" | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

# 凭据加密密钥指纹：SHA-256 前 12 位（与后端一致：CREDENTIAL_ENCRYPTION_KEY 优先，回退 SECRET_KEY）
key_fingerprint() {
    local key="${CREDENTIAL_ENCRYPTION_KEY:-}"
    [ -n "$key" ] || key="$(read_env_value CREDENTIAL_ENCRYPTION_KEY)"
    [ -n "$key" ] || key="${SECRET_KEY:-$(read_env_value SECRET_KEY)}"
    [ -n "$key" ] || return 0
    sha256_str "$key" | cut -c1-12
}

mysql_query() {
    # 输出单个值（-N 无表头，-B 批处理）
    if [ "$BACKUP_MODE" = "compose" ]; then
        compose exec -T mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -uroot -N -B "$MYSQL_DATABASE" -e "$0"' "$1"
    else
        MYSQL_PWD="$DB_PASS" mysql -h "$DB_HOST" -P "$DB_PORT" -u "$DB_USER" -N -B "$DB_NAME" -e "$1"
    fi
}

check_dependencies() {
    log_info "检查依赖（模式: ${BACKUP_MODE}）..."
    local missing=0
    for cmd in gzip tar; do
        command -v "$cmd" >/dev/null || { log_error "$cmd 未安装"; missing=1; }
    done
    command -v sha256sum >/dev/null || command -v shasum >/dev/null || { log_error "需要 sha256sum 或 shasum"; missing=1; }
    if [ "$BACKUP_MODE" = "compose" ]; then
        command -v docker >/dev/null || { log_error "docker 未安装"; missing=1; }
    elif [ "$BACKUP_MODE" = "host" ]; then
        command -v mysqldump >/dev/null || { log_error "mysqldump 未安装"; missing=1; }
        command -v mysql >/dev/null || { log_error "mysql 客户端未安装"; missing=1; }
    else
        log_error "BACKUP_MODE 只能是 host 或 compose"; missing=1
    fi
    if [ "$missing" = 1 ]; then
        if [ "$DRY_RUN" = 1 ]; then
            log_warn "（--dry-run：依赖缺失只提示）"
        else
            exit 1
        fi
    fi
}

backup_database() {
    log_info "备份数据库 ${DB_NAME}（mysqldump --single-transaction）..."
    if [ "$BACKUP_MODE" = "compose" ]; then
        # 在 mysql 容器内用 root 导出；口令取容器自身的环境变量，不经过宿主机命令行
        compose exec -T mysql sh -c \
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqldump -uroot --single-transaction --quick --routines --triggers --hex-blob "$MYSQL_DATABASE"' \
            | gzip > "$TARGET/database.sql.gz"
    else
        MYSQL_PWD="$DB_PASS" mysqldump -h "$DB_HOST" -P "$DB_PORT" -u "$DB_USER" \
            --single-transaction --quick --routines --triggers --hex-blob "$DB_NAME" | gzip > "$TARGET/database.sql.gz"
    fi
    gzip -t "$TARGET/database.sql.gz" || { log_error "数据库备份文件损坏"; exit 1; }
    log_info "数据库备份完成 ($(du -h "$TARGET/database.sql.gz" | cut -f1))"
}

backup_uploads() {
    log_info "备份 uploads（artifacts/、git_mirrors/、logs/ 等，不含 _run_work/）..."
    if [ "$BACKUP_MODE" = "compose" ]; then
        compose exec -T api-server tar czf - --exclude=./_run_work -C "$COMPOSE_UPLOAD_DIR" . > "$TARGET/uploads.tar.gz"
    else
        if [ ! -d "$UPLOAD_DIR" ]; then
            log_warn "uploads 目录不存在，跳过: $UPLOAD_DIR"
            return
        fi
        tar czf "$TARGET/uploads.tar.gz" --exclude=./_run_work -C "$UPLOAD_DIR" .
    fi
    gzip -t "$TARGET/uploads.tar.gz" || { log_error "uploads 备份文件损坏"; exit 1; }
    log_info "uploads 备份完成 ($(du -h "$TARGET/uploads.tar.gz" | cut -f1))"
}

write_manifest() {
    local version fp
    version="$(mysql_query 'SELECT version_num FROM alembic_version' 2>/dev/null | head -1 || true)"
    [ -n "$version" ] || log_warn "读不到 alembic_version（库未迁移？），清单里留空"
    fp="$(key_fingerprint)"
    if [ -z "$fp" ]; then
        log_warn "未找到 CREDENTIAL_ENCRYPTION_KEY（环境变量或 ${ENV_FILE}），清单里不记录密钥指纹"
    fi
    {
        echo "# CrawloPilot 备份清单（不含任何密钥；恢复脚本据此校验）"
        echo "format=crawlopilot-backup/1"
        echo "created_at=$(date '+%Y-%m-%dT%H:%M:%S%z')"
        echo "db_type=mysql"
        echo "db_name=${DB_NAME}"
        echo "alembic_version=${version}"
        echo "credential_key_fingerprint=${fp}"
        for f in database.sql.gz uploads.tar.gz; do
            [ -f "$TARGET/$f" ] || continue
            echo "file $f $(file_size "$TARGET/$f") $(sha256_of "$TARGET/$f")"
        done
    } > "$TARGET/manifest.txt"
    log_info "清单: $TARGET/manifest.txt（迁移版本 ${version:-未知}，密钥指纹 ${fp:-未记录}）"
    log_warn "密钥本身未备份。密钥丢失 = 凭据不可恢复，请另行妥善保存。"
}

cleanup_old_backups() {
    log_info "清理超过 ${RETENTION_DAYS} 天的备份..."
    find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name "crawlopilot_*" -mtime +"$RETENTION_DAYS" \
        -exec rm -rf {} + 2>/dev/null || true
}

upload_to_remote() {
    if [ -n "${S3_BUCKET:-}" ]; then
        if command -v aws >/dev/null; then
            log_info "上传备份到 S3..."
            aws s3 cp --recursive "$TARGET" "s3://$S3_BUCKET/crawlopilot/$(basename "$TARGET")/"
        else
            log_warn "AWS CLI 未安装，跳过上传"
        fi
    fi
}

dry_run() {
    log_info "--dry-run：以下步骤不会执行"
    echo "  模式            : $BACKUP_MODE"
    echo "  备份目录        : $TARGET"
    if [ "$BACKUP_MODE" = "compose" ]; then
        echo "  数据库          : docker compose exec mysql mysqldump --single-transaction \$MYSQL_DATABASE"
        echo "  uploads         : docker compose exec api-server tar czf - -C $COMPOSE_UPLOAD_DIR ."
    else
        echo "  数据库          : mysqldump --single-transaction -h $DB_HOST -P $DB_PORT -u $DB_USER $DB_NAME"
        echo "  uploads         : tar czf uploads.tar.gz -C $UPLOAD_DIR .（目录$( [ -d "$UPLOAD_DIR" ] && echo 存在 || echo 不存在)）"
    fi
    local fp
    fp="$(key_fingerprint)"
    echo "  密钥指纹        : ${fp:-未找到 CREDENTIAL_ENCRYPTION_KEY}"
    echo "  清单            : manifest.txt（alembic_version、文件大小与 SHA-256）"
    echo "  保留天数        : $RETENTION_DAYS"
}

main() {
    echo "========================================"
    echo "  CrawloPilot 备份"
    echo "========================================"
    check_dependencies
    if [ "$DRY_RUN" = 1 ]; then
        dry_run
        exit 0
    fi
    log_info "开始时间: $(date '+%Y-%m-%d %H:%M:%S')"
    mkdir -p "$BACKUP_DIR"
    chmod 700 "$BACKUP_DIR" 2>/dev/null || true
    mkdir "$TARGET"
    chmod 700 "$TARGET"
    backup_database
    backup_uploads
    write_manifest
    cleanup_old_backups
    upload_to_remote
    log_info "备份完成: $TARGET"
    log_info "结束时间: $(date '+%Y-%m-%d %H:%M:%S')"
}

main
