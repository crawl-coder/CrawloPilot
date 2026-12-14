#!/bin/bash
#===============================================================================
# CrawloPilot 备份脚本：数据库 + uploads（爬虫代码与任务日志）+ 凭据加密密钥指纹
#
# 用法：
#   # docker compose 部署（MySQL 不映射宿主机端口，通过容器执行）
#   BACKUP_MODE=compose ./scripts/backup_database.sh
#   # 本机 / 外部 MySQL
#   DB_HOST=127.0.0.1 DB_USER=crawlopilot DB_PASS=... ./scripts/backup_database.sh
#
# 重要：库里的 Git / SSH 凭据用 CREDENTIAL_ENCRYPTION_KEY 加密。
#   密钥丢失 = 凭据不可恢复；只恢复数据库而没有同一把密钥，全部凭据都解不开。
#   本脚本不会把密钥（或含密钥的 .env）放进备份目录，只记录密钥的 SHA-256 指纹（前 8 位），
#   恢复时用它核对手上的密钥是否就是备份时那一把。密钥请另行妥善保存。
#===============================================================================

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# 配置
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
RETENTION_DAYS="${RETENTION_DAYS:-30}"

PREFIX="$BACKUP_DIR/${DB_NAME}_${TIMESTAMP}"
BACKUP_FILE="${PREFIX}.sql.gz"
UPLOADS_FILE="${PREFIX}_uploads.tar.gz"
FINGERPRINT_FILE="${PREFIX}_key_fingerprint.txt"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

compose() {
    (cd "$PROJECT_ROOT" && docker compose "$@")
}

check_dependencies() {
    log_info "检查依赖（模式: ${BACKUP_MODE}）..."
    command -v gzip >/dev/null || { log_error "gzip 未安装"; exit 1; }
    if [ "$BACKUP_MODE" = "compose" ]; then
        command -v docker >/dev/null || { log_error "docker 未安装"; exit 1; }
    else
        command -v mysqldump >/dev/null || { log_error "mysqldump 未安装"; exit 1; }
    fi
}

backup_database() {
    log_info "备份数据库 $DB_NAME ..."
    if [ "$BACKUP_MODE" = "compose" ]; then
        # 在 mysql 容器内用 root 导出；口令取容器自身的环境变量，不经过宿主机命令行
        compose exec -T mysql sh -c \
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqldump -uroot --single-transaction --routines --triggers "$MYSQL_DATABASE"' \
            | gzip > "$BACKUP_FILE"
    else
        MYSQL_PWD="$DB_PASS" mysqldump -h "$DB_HOST" -P "$DB_PORT" -u "$DB_USER" \
            --single-transaction --routines --triggers "$DB_NAME" | gzip > "$BACKUP_FILE"
    fi
    gzip -t "$BACKUP_FILE" || { log_error "数据库备份文件损坏"; exit 1; }
    log_info "数据库备份完成: $BACKUP_FILE ($(du -h "$BACKUP_FILE" | cut -f1))"
}

backup_uploads() {
    log_info "备份 uploads（爬虫代码与任务日志）..."
    if [ "$BACKUP_MODE" = "compose" ]; then
        compose exec -T api-server tar czf - -C /data/uploads . > "$UPLOADS_FILE"
    else
        if [ ! -d "$UPLOAD_DIR" ]; then
            log_warn "uploads 目录不存在，跳过: $UPLOAD_DIR"
            return
        fi
        tar czf "$UPLOADS_FILE" -C "$UPLOAD_DIR" .
    fi
    gzip -t "$UPLOADS_FILE" || { log_error "uploads 备份文件损坏"; exit 1; }
    log_info "uploads 备份完成: $UPLOADS_FILE ($(du -h "$UPLOADS_FILE" | cut -f1))"
}

# 读取凭据加密密钥：优先环境变量，其次 .env；与后端一致，未设置时回退 SECRET_KEY
read_env_value() {
    local key=$1
    [ -f "$ENV_FILE" ] || return 0
    grep -E "^${key}=" "$ENV_FILE" | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

record_key_fingerprint() {
    local key="${CREDENTIAL_ENCRYPTION_KEY:-}"
    [ -n "$key" ] || key="$(read_env_value CREDENTIAL_ENCRYPTION_KEY)"
    [ -n "$key" ] || key="${SECRET_KEY:-$(read_env_value SECRET_KEY)}"
    if [ -z "$key" ]; then
        log_warn "未找到 CREDENTIAL_ENCRYPTION_KEY（环境变量或 ${ENV_FILE}），无法记录密钥指纹"
        return
    fi
    local digest
    if command -v sha256sum >/dev/null; then
        digest=$(printf '%s' "$key" | sha256sum | cut -c1-8)
    else
        digest=$(printf '%s' "$key" | shasum -a 256 | cut -c1-8)
    fi
    {
        echo "backup: $(basename "$BACKUP_FILE")"
        echo "created_at: $(date '+%Y-%m-%d %H:%M:%S')"
        echo "credential_key_sha256_prefix: $digest"
        echo "说明：恢复时用同一命令计算手上密钥的指纹，一致才能解密库中的凭据。"
        echo "  printf '%s' \"\$CREDENTIAL_ENCRYPTION_KEY\" | shasum -a 256 | cut -c1-8"
    } > "$FINGERPRINT_FILE"
    log_info "凭据加密密钥指纹（SHA-256 前 8 位）: $digest  → $FINGERPRINT_FILE"
    log_warn "密钥本身未备份。密钥丢失 = 凭据不可恢复，请另行妥善保存。"
}

cleanup_old_backups() {
    log_info "清理超过 ${RETENTION_DAYS} 天的备份..."
    find "$BACKUP_DIR" -name "*.sql.gz" -mtime +"$RETENTION_DAYS" -delete
    find "$BACKUP_DIR" -name "*_uploads.tar.gz" -mtime +"$RETENTION_DAYS" -delete
    find "$BACKUP_DIR" -name "*_key_fingerprint.txt" -mtime +"$RETENTION_DAYS" -delete
}

upload_to_remote() {
    if [ -n "${S3_BUCKET:-}" ]; then
        if command -v aws >/dev/null; then
            log_info "上传备份到 S3..."
            aws s3 cp "$BACKUP_FILE" "s3://$S3_BUCKET/crawlopilot/"
            [ -f "$UPLOADS_FILE" ] && aws s3 cp "$UPLOADS_FILE" "s3://$S3_BUCKET/crawlopilot/"
            [ -f "$FINGERPRINT_FILE" ] && aws s3 cp "$FINGERPRINT_FILE" "s3://$S3_BUCKET/crawlopilot/"
        else
            log_warn "AWS CLI 未安装，跳过上传"
        fi
    fi
}

main() {
    echo "========================================"
    echo "  CrawloPilot 备份"
    echo "========================================"
    log_info "开始时间: $(date '+%Y-%m-%d %H:%M:%S')"

    check_dependencies
    mkdir -p "$BACKUP_DIR"
    chmod 700 "$BACKUP_DIR" 2>/dev/null || true
    backup_database
    backup_uploads
    record_key_fingerprint
    cleanup_old_backups
    upload_to_remote

    log_info "备份完成，目录: $BACKUP_DIR"
    log_info "结束时间: $(date '+%Y-%m-%d %H:%M:%S')"
}

main
