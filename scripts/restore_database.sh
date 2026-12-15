#!/bin/bash
#===============================================================================
# CrawloPilot 恢复：校验清单与密钥指纹 → 恢复数据库与 uploads → migrate.py --check
#
# 用法：
#   ./scripts/restore_database.sh <备份目录> [选项]
#   BACKUP_MODE=compose ./scripts/restore_database.sh backups/crawlopilot_20261215_030000
#
# 选项：
#   --dry-run             只校验清单 / 文件摘要 / 密钥指纹并打印计划，不做任何修改
#   --force               密钥指纹不一致（或备份未记录指纹）时仍继续（凭据将无法解密！）
#   --yes                 不交互确认（脚本 / 演练用）
#   --skip-uploads        只恢复数据库
#   --skip-migrate-check  恢复后不运行 scripts/migrate.py --check
#
# 校验（任何一项不通过都拒绝恢复）：
#   1. manifest.txt 存在且格式为 crawlopilot-backup/1；
#   2. 清单列出的每个文件存在，大小与 SHA-256 一致；
#   3. 当前 CREDENTIAL_ENCRYPTION_KEY（环境变量或 .env）的指纹与清单一致（不一致需 --force）。
# 恢复：
#   - db_type=mysql：database.sql.gz 导入 MySQL（host：DB_HOST/DB_USER/DB_PASS；compose：mysql 容器）；
#     db_type=sqlite：database.sqlite3 复制到 SQLITE_PATH；
#   - uploads：清空 UPLOAD_DIR（compose：api-server 容器的 /data/uploads）后解包；
#   - 最后运行 scripts/migrate.py --check（迁移版本落后时提示运行 migrate）。
# 恢复前请停止 api-server / scheduler（compose：docker compose stop api-server scheduler）。
# 详见 docs/guides/backup-restore.md。
#===============================================================================

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

BACKUP_MODE="${BACKUP_MODE:-host}"            # host | compose
ENV_FILE="${ENV_FILE:-$PROJECT_ROOT/.env}"
DB_NAME="${DB_NAME:-crawlopilot}"
DB_USER="${DB_USER:-crawlopilot}"
DB_PASS="${DB_PASS:-}"
DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-3306}"
UPLOAD_DIR="${UPLOAD_DIR:-$PROJECT_ROOT/backend/uploads}"
COMPOSE_UPLOAD_DIR="${COMPOSE_UPLOAD_DIR:-/data/uploads}"
SQLITE_PATH="${SQLITE_PATH:-$PROJECT_ROOT/backend/crawlopilot.db}"
PYTHON="${PYTHON:-python3}"

DRY_RUN=0
FORCE=0
ASSUME_YES=0
SKIP_UPLOADS=0
SKIP_MIGRATE_CHECK=0
BACKUP_PATH=""

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log_info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }
log_step()  { echo -e "${BLUE}[STEP]${NC} $1"; }

usage() {
    sed -n '3,29p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1 ;;
        --force) FORCE=1 ;;
        --yes|-y) ASSUME_YES=1 ;;
        --skip-uploads) SKIP_UPLOADS=1 ;;
        --skip-migrate-check) SKIP_MIGRATE_CHECK=1 ;;
        -h|--help) usage; exit 0 ;;
        -*) log_error "未知参数：$1"; usage; exit 2 ;;
        *) [ -z "$BACKUP_PATH" ] || { log_error "只能指定一个备份目录"; exit 2; }; BACKUP_PATH="$1" ;;
    esac
    shift
done

if [ -z "$BACKUP_PATH" ]; then
    usage
    exit 2
fi
if [ ! -d "$BACKUP_PATH" ]; then
    log_error "备份目录不存在: $BACKUP_PATH"
    exit 2
fi
MANIFEST="$BACKUP_PATH/manifest.txt"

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

read_env_value() {
    local key=$1
    [ -f "$ENV_FILE" ] || return 0
    grep -E "^${key}=" "$ENV_FILE" | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

key_fingerprint() {
    local key="${CREDENTIAL_ENCRYPTION_KEY:-}"
    [ -n "$key" ] || key="$(read_env_value CREDENTIAL_ENCRYPTION_KEY)"
    [ -n "$key" ] || key="${SECRET_KEY:-$(read_env_value SECRET_KEY)}"
    [ -n "$key" ] || return 0
    sha256_str "$key" | cut -c1-12
}

manifest_value() {
    grep -E "^$1=" "$MANIFEST" | tail -1 | cut -d= -f2- || true
}

# ---------------------------------------------------------------- 校验 --------
verify_manifest() {
    log_step "校验备份清单与文件摘要..."
    [ -f "$MANIFEST" ] || { log_error "缺少清单 ${MANIFEST}（旧格式备份请按 docs/guides/backup-restore.md 手工恢复）"; exit 3; }
    local fmt
    fmt="$(manifest_value format)"
    [ "$fmt" = "crawlopilot-backup/1" ] || { log_error "不认识的清单格式：${fmt:-空}"; exit 3; }

    local count=0 bad=0
    while read -r tag name size digest; do
        [ "$tag" = "file" ] || continue
        count=$((count + 1))
        case "$name" in
            */*|.*) log_error "清单里的文件名不合法：$name"; bad=1; continue ;;
        esac
        local f="$BACKUP_PATH/$name"
        if [ ! -f "$f" ]; then
            log_error "缺少备份文件 $name"; bad=1; continue
        fi
        local actual_size actual_sum
        actual_size=$(wc -c < "$f" | tr -d ' ')
        actual_sum=$(sha256_of "$f")
        if [ "$actual_size" != "$size" ] || [ "$actual_sum" != "$digest" ]; then
            log_error "$name 的大小或 SHA-256 与清单不一致（文件损坏或被改动）"; bad=1
        else
            log_info "  $name  $size 字节  sha256 ${digest:0:16}…  ✓"
        fi
    done < "$MANIFEST"
    [ "$count" -gt 0 ] || { log_error "清单里没有任何文件"; exit 3; }
    [ "$bad" = 0 ] || exit 3

    DB_TYPE="$(manifest_value db_type)"
    BACKUP_VERSION="$(manifest_value alembic_version)"
    log_info "  备份时间 $(manifest_value created_at)，库类型 ${DB_TYPE}，迁移版本 ${BACKUP_VERSION:-未知}"
}

verify_key() {
    log_step "核对凭据加密密钥指纹..."
    local expected actual
    expected="$(manifest_value credential_key_fingerprint)"
    actual="$(key_fingerprint)"
    if [ -z "$expected" ]; then
        if [ "$FORCE" = 1 ]; then
            log_warn "备份未记录密钥指纹，无法核对（--force，继续）"
            return
        fi
        log_error "备份未记录密钥指纹，无法确认手上的 CREDENTIAL_ENCRYPTION_KEY 是否正确；确认无误后加 --force"
        exit 4
    fi
    if [ "$expected" != "$actual" ]; then
        if [ "$FORCE" = 1 ]; then
            log_warn "密钥指纹不一致（备份 ${expected}，当前 ${actual:-未设置}）——--force：继续，但库中凭据将无法解密"
            return
        fi
        log_error "密钥指纹不一致：备份时 ${expected}，当前 ${actual:-未设置 CREDENTIAL_ENCRYPTION_KEY}。"
        log_error "用错的密钥恢复后 Git / SSH 凭据与集群连接全部无法解密。找回原密钥后重试，或确认后加 --force。"
        exit 4
    fi
    log_info "  密钥指纹一致: $actual"
}

# ---------------------------------------------------------------- 恢复 --------
confirm_restore() {
    [ "$ASSUME_YES" = 1 ] && return
    echo ""
    log_warn "此操作将覆盖现有数据库$( [ "$SKIP_UPLOADS" = 1 ] || echo '与 uploads' )！请先停止 api-server 与 scheduler。"
    read -r -p "确认恢复? (yes/no): " confirm
    [ "$confirm" = "yes" ] || { log_info "已取消"; exit 0; }
}

restore_database() {
    log_step "恢复数据库（${DB_TYPE}）..."
    case "$DB_TYPE" in
        mysql)
            if [ "$BACKUP_MODE" = "compose" ]; then
                gunzip < "$BACKUP_PATH/database.sql.gz" | compose exec -T mysql sh -c \
                    'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -uroot "$MYSQL_DATABASE"'
            else
                gunzip < "$BACKUP_PATH/database.sql.gz" | \
                    MYSQL_PWD="$DB_PASS" mysql -h "$DB_HOST" -P "$DB_PORT" -u "$DB_USER" "$DB_NAME"
            fi
            ;;
        sqlite)
            mkdir -p "$(dirname "$SQLITE_PATH")"
            cp "$BACKUP_PATH/database.sqlite3" "$SQLITE_PATH.restoring"
            mv -f "$SQLITE_PATH.restoring" "$SQLITE_PATH"
            ;;
        *)
            log_error "不支持的库类型：$DB_TYPE"; exit 3 ;;
    esac
    log_info "数据库恢复完成"
}

restore_uploads() {
    [ "$SKIP_UPLOADS" = 1 ] && { log_info "跳过 uploads（--skip-uploads）"; return; }
    [ -f "$BACKUP_PATH/uploads.tar.gz" ] || { log_warn "备份里没有 uploads.tar.gz，跳过"; return; }
    log_step "恢复 uploads..."
    if [ "$BACKUP_MODE" = "compose" ]; then
        compose exec -T api-server sh -c 'find "$0" -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar xzf - -C "$0"' \
            "$COMPOSE_UPLOAD_DIR" < "$BACKUP_PATH/uploads.tar.gz"
    else
        mkdir -p "$UPLOAD_DIR"
        find "$UPLOAD_DIR" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
        tar xzf "$BACKUP_PATH/uploads.tar.gz" -C "$UPLOAD_DIR"
    fi
    log_info "uploads 恢复完成"
}

migrate_check() {
    [ "$SKIP_MIGRATE_CHECK" = 1 ] && { log_info "跳过 migrate --check"; return; }
    log_step "scripts/migrate.py --check ..."
    local rc=0
    if [ "$BACKUP_MODE" = "compose" ]; then
        compose run --rm migrate python scripts/migrate.py --check || rc=$?
    else
        (cd "$PROJECT_ROOT/backend" && "$PYTHON" scripts/migrate.py --check) || rc=$?
    fi
    if [ "$rc" != 0 ]; then
        log_error "migrate --check 返回 ${rc}：请按输出处理后再启动服务（见 docs/guides/migrations.md）"
        exit 5
    fi
    log_info "迁移检查通过；若提示需要 upgrade head，启动前先运行 migrate（compose 的 migrate 服务会自动执行）"
}

dry_run_plan() {
    log_info "--dry-run：校验通过，以下步骤不会执行"
    echo "  模式            : $BACKUP_MODE"
    case "$DB_TYPE" in
        mysql)
            if [ "$BACKUP_MODE" = "compose" ]; then
                echo "  数据库          : gunzip database.sql.gz | docker compose exec mysql mysql \$MYSQL_DATABASE"
            else
                echo "  数据库          : gunzip database.sql.gz | mysql -h $DB_HOST -P $DB_PORT -u $DB_USER $DB_NAME"
            fi ;;
        sqlite) echo "  数据库          : cp database.sqlite3 $SQLITE_PATH" ;;
    esac
    if [ "$SKIP_UPLOADS" = 1 ]; then
        echo "  uploads         : 跳过"
    elif [ "$BACKUP_MODE" = "compose" ]; then
        echo "  uploads         : 清空 api-server:$COMPOSE_UPLOAD_DIR 后解包 uploads.tar.gz"
    else
        echo "  uploads         : 清空 $UPLOAD_DIR 后解包 uploads.tar.gz"
    fi
    echo "  迁移检查        : $( [ "$SKIP_MIGRATE_CHECK" = 1 ] && echo 跳过 || echo 'scripts/migrate.py --check' )"
}

main() {
    echo "========================================"
    echo "  CrawloPilot 恢复"
    echo "========================================"
    verify_manifest
    verify_key
    if [ "$DRY_RUN" = 1 ]; then
        dry_run_plan
        exit 0
    fi
    confirm_restore
    log_info "开始时间: $(date '+%Y-%m-%d %H:%M:%S')"
    restore_database
    restore_uploads
    migrate_check
    log_info "恢复完成。启动服务：docker compose up -d（或 ./start-dev.sh）"
    log_info "结束时间: $(date '+%Y-%m-%d %H:%M:%S')"
}

main
