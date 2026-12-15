"""
备份恢复演练（V3 P5，docs/guides/backup-restore.md）

在 SQLite + 临时目录上完整走一遍"建数据 → 备份 → 清空 → 恢复 → 校验"：

1. 空库 ``alembic upgrade head``，写入团队 / 用户 / 项目 / 调度 / 加密凭据等样例行；
   uploads 下写 ``artifacts/``、``git_mirrors/``、``logs/`` 样例文件；
2. 备份：SQLite 在线备份 API 复制库文件 + uploads 打包 + 清单（``manifest.txt``：格式版本、时间、
   迁移版本 ``alembic_version``、凭据密钥指纹、每个文件的大小与 SHA-256）；
3. 清空：删除库文件与 uploads；
4. 恢复：先校验清单（文件摘要、密钥指纹；指纹不一致拒绝，除非 force），再恢复库与 uploads；
5. 校验：每张表的行数、uploads 每个文件的 SHA-256 与备份前一致；恢复后的库跑一遍
   ``migrate.py --check`` 的同一逻辑（``migrate.run(check_only=True)``）。

清单格式与 ``scripts/backup_database.sh`` / ``scripts/restore_database.sh``（MySQL）相同，
恢复脚本的 ``--dry-run`` 也能校验本工具生成的备份。

用法（在 backend/ 目录下）：
    python scripts/backup_restore_drill.py                 # 在临时目录演练，结束后删除
    python scripts/backup_restore_drill.py --workdir DIR --keep

演练只用 SQLite 与临时目录，不连接任何外部服务、不读写真实数据库与 uploads。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

MANIFEST_NAME = "manifest.txt"
MANIFEST_FORMAT = "crawlopilot-backup/1"
FINGERPRINT_LEN = 12


class BackupError(RuntimeError):
    """清单 / 文件校验失败或密钥指纹不一致"""


def _migrate_module():
    """scripts/migrate.py（scripts 不是包，按文件路径加载；导入它需要 app 配置可用）"""
    name = "crawlopilot_migrate_for_drill"
    if name in sys.modules:
        return sys.modules[name]
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, BACKEND_DIR / "scripts" / "migrate.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ==================== 通用：指纹、摘要、清单 ====================

def key_fingerprint(key: Optional[str]) -> str:
    """凭据加密密钥的指纹：SHA-256 十六进制前 12 位（不输出密钥本身）。空密钥返回空串。"""
    if not key:
        return ""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:FINGERPRINT_LEN]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_manifest(backup_dir: Path, meta: Dict[str, str], files: List[str]) -> Path:
    lines = ["# CrawloPilot 备份清单（不含任何密钥；恢复脚本据此校验）", f"format={MANIFEST_FORMAT}"]
    for k in ("created_at", "db_type", "db_name", "alembic_version", "credential_key_fingerprint"):
        lines.append(f"{k}={meta.get(k) or ''}")
    for name in files:
        p = backup_dir / name
        lines.append(f"file {name} {p.stat().st_size} {sha256_file(p)}")
    path = backup_dir / MANIFEST_NAME
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def read_manifest(backup_dir: Path) -> Tuple[Dict[str, str], List[Tuple[str, int, str]]]:
    path = Path(backup_dir) / MANIFEST_NAME
    if not path.is_file():
        raise BackupError(f"缺少清单 {path}")
    meta: Dict[str, str] = {}
    files: List[Tuple[str, int, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("file "):
            parts = line.split()
            if len(parts) != 4:
                raise BackupError(f"清单行格式错误：{line}")
            files.append((parts[1], int(parts[2]), parts[3]))
        elif "=" in line:
            k, v = line.split("=", 1)
            meta[k.strip()] = v.strip()
    if meta.get("format") != MANIFEST_FORMAT:
        raise BackupError(f"不认识的清单格式：{meta.get('format')!r}")
    return meta, files


def verify_backup(backup_dir: Path, key: Optional[str], *, force: bool = False) -> Dict[str, str]:
    """校验清单里每个文件的大小与 SHA-256；密钥指纹不一致时拒绝（force=True 时只警告）。返回清单元数据。"""
    backup_dir = Path(backup_dir)
    meta, files = read_manifest(backup_dir)
    for name, size, digest in files:
        p = backup_dir / name
        if "/" in name or name.startswith("."):
            raise BackupError(f"清单里的文件名不合法：{name}")
        if not p.is_file():
            raise BackupError(f"缺少备份文件 {name}")
        if p.stat().st_size != size or sha256_file(p) != digest:
            raise BackupError(f"备份文件 {name} 的大小或 SHA-256 与清单不一致（文件损坏或被改动）")
    expected = meta.get("credential_key_fingerprint") or ""
    actual = key_fingerprint(key)
    if expected and actual != expected:
        msg = (f"凭据加密密钥指纹不一致：备份时 {expected}，当前 {actual or '（未提供密钥）'}。"
               f"用错的密钥恢复后库中凭据全部无法解密")
        if not force:
            raise BackupError(msg + "；确认要继续请加 --force")
        print(f"[WARN] {msg}（--force，继续）")
    return meta


# ==================== SQLite 备份 / 恢复 ====================

def _alembic_version(db_path: Path) -> str:
    con = sqlite3.connect(str(db_path))
    try:
        row = con.execute("SELECT version_num FROM alembic_version").fetchone()
        return row[0] if row else ""
    except sqlite3.Error:
        return ""
    finally:
        con.close()


def backup_sqlite(db_path: Path, upload_dir: Path, out_root: Path, key: Optional[str],
                  *, name: Optional[str] = None) -> Path:
    """备份 SQLite 库 + uploads，返回备份目录（含 database.sqlite3、uploads.tar.gz、manifest.txt）"""
    backup_dir = Path(out_root) / (name or f"crawlopilot_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
    backup_dir.mkdir(parents=True, exist_ok=False)
    os.chmod(backup_dir, 0o700)
    files = ["database.sqlite3"]
    src = sqlite3.connect(str(db_path))
    dst = sqlite3.connect(str(backup_dir / "database.sqlite3"))
    try:
        src.backup(dst)  # 在线一致性快照（等价于 MySQL 的 --single-transaction）
    finally:
        dst.close()
        src.close()
    if Path(upload_dir).is_dir():
        with tarfile.open(backup_dir / "uploads.tar.gz", "w:gz") as tar:
            tar.add(str(upload_dir), arcname=".")
        files.append("uploads.tar.gz")
    write_manifest(backup_dir, {
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "db_type": "sqlite",
        "db_name": Path(db_path).name,
        "alembic_version": _alembic_version(backup_dir / "database.sqlite3"),
        "credential_key_fingerprint": key_fingerprint(key),
    }, files)
    return backup_dir


def _safe_extract(tar: tarfile.TarFile, dest: Path) -> None:
    dest = dest.resolve()
    for m in tar.getmembers():
        target = (dest / m.name).resolve()
        if target != dest and dest not in target.parents:
            raise BackupError(f"uploads 备份里有越界路径：{m.name}")
        if m.issym() or m.islnk():
            raise BackupError(f"uploads 备份里有链接：{m.name}")
    if sys.version_info >= (3, 12):
        tar.extractall(dest, filter="data")
    else:  # pragma: no cover
        tar.extractall(dest)


def restore_sqlite(backup_dir: Path, db_path: Path, upload_dir: Path, key: Optional[str],
                   *, force: bool = False) -> Dict[str, str]:
    """校验后恢复 SQLite 库与 uploads（uploads 先清空再解包）。返回清单元数据。"""
    backup_dir = Path(backup_dir)
    meta = verify_backup(backup_dir, key, force=force)
    if meta.get("db_type") != "sqlite":
        raise BackupError(f"这是 {meta.get('db_type')} 备份，请用 scripts/restore_database.sh 恢复")
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_name(db_path.name + ".restoring")
    shutil.copyfile(backup_dir / "database.sqlite3", tmp)
    os.replace(tmp, db_path)
    archive = backup_dir / "uploads.tar.gz"
    if archive.is_file():
        upload_dir = Path(upload_dir)
        if upload_dir.exists():
            shutil.rmtree(upload_dir)
        upload_dir.mkdir(parents=True)
        with tarfile.open(archive, "r:gz") as tar:
            _safe_extract(tar, upload_dir)
    return meta


# ==================== 校验工具 ====================

def table_counts(db_path: Path) -> Dict[str, int]:
    con = sqlite3.connect(str(db_path))
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {n: con.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}
    finally:
        con.close()


def tree_digest(root: Path) -> Dict[str, str]:
    root = Path(root)
    if not root.is_dir():
        return {}
    return {str(p.relative_to(root)): sha256_file(p) for p in sorted(root.rglob("*")) if p.is_file()}


# ==================== 演练 ====================

def _seed(db_path: Path, upload_dir: Path, key: str) -> None:
    import sqlalchemy as sa
    from alembic import command
    from cryptography.fernet import Fernet
    import base64

    migrate = _migrate_module()

    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            command.upgrade(migrate.alembic_config(conn), "head")
        fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))
        secret = fernet.encrypt(b"drill-git-token").decode()
        now = "2026-12-15 00:00:00"
        with engine.begin() as conn:
            x = lambda sql, **p: conn.execute(sa.text(sql), p)  # noqa: E731
            x("INSERT INTO team (id, name, slug, created_at) VALUES (1, '演练团队', 'drill', :n)", n=now)
            for i in (1, 2, 3):
                x("INSERT INTO user (id, username, email, password_hash, status, is_superuser, token_version, "
                  "must_change_password, failed_login_count, auth_provider, created_at) "
                  "VALUES (:i, :u, :e, 'x', 'active', :s, 0, 0, 0, 'local', :n)",
                  i=i, u=f"drill{i}", e=f"drill{i}@example.com", s=1 if i == 1 else 0, n=now)
                x("INSERT INTO team_member (team_id, user_id, role, joined_at) VALUES (1, :i, 'owner', :n)",
                  i=i, n=now)
            x("INSERT INTO git_credential (id, name, scope, team_id, host, auth_type, username, password, "
              "is_active, created_at) VALUES (1, 'drill-cred', 'team', 1, 'github.com', 'password', 'bot', :p, 1, :n)",
              p=secret, n=now)
            for pid in (1, 2):
                x("INSERT INTO project (id, name, team_id, created_at) VALUES (:i, :nm, 1, :n)",
                  i=pid, nm=f"drill-p{pid}", n=now)
                x("INSERT INTO spider (id, name, project_id, team_id) VALUES (:i, :nm, :i, 1)",
                  i=pid, nm=f"drill-s{pid}")
                x("INSERT INTO schedule (id, project_id, team_id, spider_id, spider_name, schedule_type, cron_expr, "
                  "enabled) VALUES (:i, :i, 1, :i, :nm, 'CRON', '0 * * * *', 1)", i=pid, nm=f"drill-s{pid}")
    finally:
        engine.dispose()

    files = {
        "artifacts/0123abcd.tar.gz": os.urandom(4096),
        "git_mirrors/project_1.git/HEAD": b"ref: refs/heads/main\n",
        "git_mirrors/project_1.git/config": b"[core]\n\tbare = true\n",
        "logs/202612/run_1/w0.log": "演练日志 line 1\nline 2\n".encode("utf-8"),
        "_task_logs/task_1.log": b"legacy log\n",
    }
    for rel, data in files.items():
        p = upload_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def _migrate_check(db_path: Path) -> int:
    import sqlalchemy as sa

    migrate = _migrate_module()
    engine = sa.create_engine(f"sqlite:///{db_path}")
    out = io.StringIO()
    try:
        return migrate.run(engine, check_only=True, log=lambda m: out.write(m + "\n"))
    finally:
        engine.dispose()


def run_drill(workdir: Path, key: Optional[str] = None, log=print) -> dict:
    """演练一次，返回报告；任何不一致抛 BackupError。"""
    from alembic.script import ScriptDirectory

    migrate = _migrate_module()
    workdir = Path(workdir)
    key = key or ("drill-credential-key-" + "k" * 32)
    live_db = workdir / "live" / "crawlopilot.db"
    uploads = workdir / "live" / "uploads"
    backups = workdir / "backups"
    live_db.parent.mkdir(parents=True, exist_ok=True)
    uploads.mkdir(parents=True, exist_ok=True)

    log("[drill] 1/5 建库（alembic upgrade head）并写入样例数据与 uploads 文件")
    _seed(live_db, uploads, key)
    counts_before = table_counts(live_db)
    files_before = tree_digest(uploads)

    log("[drill] 2/5 备份")
    backup_dir = backup_sqlite(live_db, uploads, backups, key, name="crawlopilot_drill")
    meta, manifest_files = read_manifest(backup_dir)

    log("[drill] 3/5 清空库文件与 uploads")
    live_db.unlink()
    shutil.rmtree(uploads)

    log("[drill] 4/5 恢复（先验证错误的密钥会被拒绝）")
    try:
        restore_sqlite(backup_dir, live_db, uploads, key + "-wrong")
        raise BackupError("指纹不一致时没有拒绝恢复")
    except BackupError as e:
        if "指纹不一致" not in str(e):
            raise
    if live_db.exists():
        raise BackupError("拒绝恢复时不应写入库文件")
    restore_sqlite(backup_dir, live_db, uploads, key)

    log("[drill] 5/5 校验行数、文件摘要与迁移版本")
    counts_after = table_counts(live_db)
    files_after = tree_digest(uploads)
    if counts_after != counts_before:
        diff = {t: (counts_before.get(t), counts_after.get(t)) for t in set(counts_before) | set(counts_after)
                if counts_before.get(t) != counts_after.get(t)}
        raise BackupError(f"恢复后行数不一致：{diff}")
    if files_after != files_before:
        raise BackupError("恢复后 uploads 文件摘要不一致")
    head = ScriptDirectory.from_config(migrate.alembic_config()).get_current_head()
    if meta.get("alembic_version") != head or _alembic_version(live_db) != head:
        raise BackupError(f"迁移版本不一致：清单 {meta.get('alembic_version')}，库 {_alembic_version(live_db)}，"
                          f"代码 head {head}")
    check_code = _migrate_check(live_db)
    if check_code != 0:
        raise BackupError(f"恢复后 migrate --check 返回 {check_code}")

    report = {
        "backup_dir": str(backup_dir),
        "alembic_version": meta.get("alembic_version"),
        "credential_key_fingerprint": meta.get("credential_key_fingerprint"),
        "files": [{"name": n, "size": s, "sha256": d} for n, s, d in manifest_files],
        "tables": len(counts_after),
        "rows": sum(counts_after.values()),
        "upload_files": len(files_after),
        "migrate_check": check_code,
    }
    log(f"[drill] 通过：{report['tables']} 张表 / {report['rows']} 行、{report['upload_files']} 个 uploads 文件一致；"
        f"迁移版本 {report['alembic_version']}；密钥指纹 {report['credential_key_fingerprint']}")
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="CrawloPilot 备份恢复演练（SQLite + 临时目录）")
    parser.add_argument("--workdir", help="演练目录（默认新建临时目录）")
    parser.add_argument("--keep", action="store_true", help="结束后保留演练目录")
    args = parser.parse_args(argv)
    workdir = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="crawlopilot-drill-"))
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        run_drill(workdir)
        return 0
    except BackupError as e:
        print(f"[drill] 失败：{e}")
        return 1
    finally:
        if args.keep:
            print(f"[drill] 演练目录：{workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
