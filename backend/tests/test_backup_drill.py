"""V3 P5 备份恢复演练：SQLite + 临时目录完整演练；MySQL 路径的 shell 只做语法检查与 dry-run。

不连接任何数据库服务，不读写真实 uploads；shell 脚本的环境变量全部指向 tmp_path。
"""
import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
BACKUP_SH = REPO_ROOT / "scripts" / "backup_database.sh"
RESTORE_SH = REPO_ROOT / "scripts" / "restore_database.sh"

_spec = importlib.util.spec_from_file_location("crawlopilot_backup_drill", BACKEND_DIR / "scripts" / "backup_restore_drill.py")
drill = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = drill
_spec.loader.exec_module(drill)

KEY = "drill-credential-key-" + "k" * 32
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="没有 bash")


@pytest.fixture(scope="module")
def drill_result(tmp_path_factory):
    workdir = tmp_path_factory.mktemp("drill")
    report = drill.run_drill(workdir, key=KEY, log=lambda m: None)
    return workdir, report


def _copy_backup(drill_result, tmp_path) -> Path:
    src = Path(drill_result[1]["backup_dir"])
    dst = tmp_path / src.name
    shutil.copytree(src, dst)
    return dst


def _env(tmp_path, **extra):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "LANG": "C.UTF-8",
        "ENV_FILE": str(tmp_path / "no-such.env"),
        "BACKUP_DIR": str(tmp_path / "backups"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }
    env.update({k: str(v) for k, v in extra.items()})
    return env


def _run(script, *args, env):
    return subprocess.run([BASH, str(script), *args], env=env, capture_output=True, text=True, timeout=60)


# ---------------------------------------------------------------------------
# Python 演练（SQLite）
# ---------------------------------------------------------------------------
def test_drill_backup_wipe_restore_verify(drill_result):
    workdir, report = drill_result
    from alembic.script import ScriptDirectory
    head = ScriptDirectory.from_config(drill._migrate_module().alembic_config()).get_current_head()
    assert report["alembic_version"] == head
    assert report["credential_key_fingerprint"] == drill.key_fingerprint(KEY)
    assert len(report["credential_key_fingerprint"]) == 12 and KEY not in str(report)
    assert {f["name"] for f in report["files"]} == {"database.sqlite3", "uploads.tar.gz"}
    assert report["rows"] > 0 and report["upload_files"] == 5 and report["migrate_check"] == 0
    # 清单里没有密钥本身
    manifest = (Path(report["backup_dir"]) / "manifest.txt").read_text(encoding="utf-8")
    assert KEY not in manifest and "alembic_version=" + head in manifest
    # 恢复后的库里加密凭据仍可用同一把密钥解开
    import base64
    import hashlib
    from cryptography.fernet import Fernet
    con = sqlite3.connect(str(workdir / "live" / "crawlopilot.db"))
    try:
        token = con.execute("SELECT password FROM git_credential WHERE id = 1").fetchone()[0]
    finally:
        con.close()
    fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(KEY.encode()).digest()))
    assert fernet.decrypt(token.encode()) == b"drill-git-token"


def test_verify_rejects_tampered_and_wrong_key(drill_result, tmp_path):
    backup = _copy_backup(drill_result, tmp_path)
    drill.verify_backup(backup, KEY)
    with pytest.raises(drill.BackupError, match="指纹不一致"):
        drill.verify_backup(backup, "another-key")
    drill.verify_backup(backup, "another-key", force=True)
    with (backup / "uploads.tar.gz").open("ab") as f:
        f.write(b"x")
    with pytest.raises(drill.BackupError, match="SHA-256"):
        drill.verify_backup(backup, KEY)
    (backup / "manifest.txt").unlink()
    with pytest.raises(drill.BackupError, match="缺少清单"):
        drill.verify_backup(backup, KEY)


def test_restore_refuses_wrong_key_without_touching_target(drill_result, tmp_path):
    backup = _copy_backup(drill_result, tmp_path)
    db = tmp_path / "t.db"
    uploads = tmp_path / "up"
    uploads.mkdir()
    (uploads / "keep.txt").write_text("x")
    with pytest.raises(drill.BackupError):
        drill.restore_sqlite(backup, db, uploads, "wrong")
    assert not db.exists() and (uploads / "keep.txt").exists()


# ---------------------------------------------------------------------------
# Shell 脚本
# ---------------------------------------------------------------------------
@needs_bash
@pytest.mark.parametrize("script", [BACKUP_SH, RESTORE_SH])
def test_shell_scripts_syntax(script):
    assert subprocess.run([BASH, "-n", str(script)], capture_output=True).returncode == 0


@needs_bash
def test_backup_sh_dry_run_does_nothing(tmp_path):
    proc = _run(BACKUP_SH, "--dry-run", env=_env(tmp_path, CREDENTIAL_ENCRYPTION_KEY=KEY, DB_NAME="cp_test"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert drill.key_fingerprint(KEY) in proc.stdout
    assert "--single-transaction" in proc.stdout and "cp_test" in proc.stdout
    assert KEY not in proc.stdout + proc.stderr
    assert not (tmp_path / "backups").exists()
    # compose 模式同样只打印计划
    proc = _run(BACKUP_SH, "--dry-run", env=_env(tmp_path, BACKUP_MODE="compose"))
    assert proc.returncode == 0 and "docker compose exec mysql" in proc.stdout
    assert _run(BACKUP_SH, "--bogus", env=_env(tmp_path)).returncode == 2


@needs_bash
def test_restore_sh_dry_run_verifies_manifest_and_key(drill_result, tmp_path):
    backup = _copy_backup(drill_result, tmp_path)
    ok = _run(RESTORE_SH, str(backup), "--dry-run", env=_env(tmp_path, CREDENTIAL_ENCRYPTION_KEY=KEY))
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "密钥指纹一致" in ok.stdout and "不会执行" in ok.stdout

    wrong = _run(RESTORE_SH, str(backup), "--dry-run", env=_env(tmp_path, CREDENTIAL_ENCRYPTION_KEY="nope"))
    assert wrong.returncode == 4 and "指纹不一致" in wrong.stderr
    forced = _run(RESTORE_SH, str(backup), "--dry-run", "--force",
                  env=_env(tmp_path, CREDENTIAL_ENCRYPTION_KEY="nope"))
    assert forced.returncode == 0

    with (backup / "database.sqlite3").open("ab") as f:
        f.write(b"\0")
    bad = _run(RESTORE_SH, str(backup), "--dry-run", env=_env(tmp_path, CREDENTIAL_ENCRYPTION_KEY=KEY))
    assert bad.returncode == 3 and "SHA-256" in bad.stderr
    assert _run(RESTORE_SH, str(tmp_path / "missing"), env=_env(tmp_path)).returncode == 2


@needs_bash
def test_restore_sh_sqlite_end_to_end(drill_result, tmp_path):
    """shell 恢复 SQLite 备份（不连 MySQL）：库与 uploads 与演练前一致"""
    workdir, report = drill_result
    backup = _copy_backup(drill_result, tmp_path)
    target_db = tmp_path / "restored" / "crawlopilot.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "stale.txt").write_text("old")
    proc = _run(RESTORE_SH, str(backup), "--yes", "--skip-migrate-check",
                env=_env(tmp_path, CREDENTIAL_ENCRYPTION_KEY=KEY, SQLITE_PATH=target_db))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert drill.table_counts(target_db) == drill.table_counts(workdir / "live" / "crawlopilot.db")
    assert drill.tree_digest(uploads) == drill.tree_digest(workdir / "live" / "uploads")
    assert not (uploads / "stale.txt").exists()
