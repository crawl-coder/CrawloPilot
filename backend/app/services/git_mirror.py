"""Git 镜像同步（V3 P3，计划 4.2 / 6.2）

控制面每个项目只保留一个裸镜像：``{UPLOAD_DIR}/git_mirrors/project_{id}.git``。
- 首次 ``git clone --mirror``，之后 ``git fetch --prune --tags``；
- 不做工作区检出；
- 复用 git_service 的安全约束：URL 校验、``core.hooksPath=/dev/null``、``core.fsmonitor=false``、
  ``credential.helper=``、``GIT_ALLOW_PROTOCOL=https:ssh``、超时杀进程组、错误脱敏；
- 凭据注入：HTTPS 用户名 / 口令用临时 GIT_ASKPASS 脚本（0700，凭据在环境变量里，不落明文脚本），
  SSH 私钥写临时文件 0600 + SSH_ASKPASS 提供私钥口令，结束后清理；
- 同步流程：fetch → 解析 ref 到 commit → ``git archive`` 得到 tar 流 →
  ``code_revision.pack_tar_stream`` 规范化成与上传相同的确定性代码包 → 生成 code_revision(source='git')。
"""
from __future__ import annotations

import contextlib
import io
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import List, Optional, Tuple

from app.core.config import settings
from app.core.crypto import decrypt_or_plain
from app.services import code_revision as revisions
from app.services import spider_discovery
from app.services.git_service import (
    git_base_cmd, git_env, redact_git_output, validate_git_url,
)
from app.services.project_revisions import PackageError, _record_event

logger = logging.getLogger(__name__)

REF_RE = re.compile(r"^[A-Za-z0-9._/\-]{1,200}$")
HEX_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")


class GitSyncError(RuntimeError):
    """Git 同步失败（message 可直接返回给前端；已脱敏）"""

    def __init__(self, message: str, revision_id: Optional[int] = None):
        super().__init__(message)
        self.revision_id = revision_id


def mirrors_root() -> Path:
    return Path(os.path.abspath(settings.UPLOAD_DIR)) / "git_mirrors"


def mirror_path(project_id) -> Path:
    return mirrors_root() / f"project_{int(project_id)}.git"


def validate_ref(ref: str) -> str:
    """ref 可以是分支 / tag / commit；拒绝选项注入与非法字符"""
    ref = (ref or "").strip()
    if not ref:
        raise ValueError("Git ref 不能为空")
    if ref.startswith("-") or ref.endswith("/") or "//" in ref or "@{" in ref:
        raise ValueError("Git ref 非法")
    if ".." in ref or ref.endswith(".lock") or not REF_RE.match(ref):
        raise ValueError("Git ref 非法")
    return ref


def validate_subdir(subdir: Optional[str]) -> str:
    """仓库内子目录（crawlo.cfg 所在目录）：相对路径，禁止 .. / 绝对路径"""
    rel = (subdir or "").strip().replace("\\", "/")
    if not rel:
        return ""
    if "\x00" in rel or rel.startswith("/") or (len(rel) >= 2 and rel[1] == ":"):
        raise ValueError("subdir 非法")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("subdir 不能包含 ..")
    if any(p.startswith("-") for p in parts):
        raise ValueError("subdir 非法")
    return "/".join(parts)


def _base_env(extra: Optional[dict] = None) -> dict:
    env = git_env()
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def _run_git(cmd: List[str], cwd: Optional[str] = None, env: Optional[dict] = None,
             timeout: int = 120) -> Tuple[int, bytes, bytes]:
    proc = subprocess.Popen(
        cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env if env is not None else _base_env(), start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            pass
        proc.communicate()
        raise GitSyncError(f"Git 操作超时（{timeout} 秒）")
    return proc.returncode, out or b"", err or b""


def _text(data: bytes) -> str:
    return (data or b"").decode("utf-8", errors="replace").strip()


def _anonymous_credential() -> SimpleNamespace:
    return SimpleNamespace(git_auth_type="password", git_username=None, git_password=None,
                           git_ssh_key=None, git_passphrase=None)


def _user_active(user) -> bool:
    from app.models import UserStatus
    status = getattr(user, "status", None)
    return status is None or status == UserStatus.ACTIVE or status == "active"


def check_project_credential_usable(db, project, cred, *, actor_user_id: Optional[int] = None) -> None:
    """同步前复核项目已绑定凭据能否发往项目仓库；不通过抛 GitSyncError（不发送凭据）。

    规则（与 credential_service.resolve_spider_git_credentials 对齐）：
    - 主机：cred.host 非空时必须等于项目 git_url 的主机；
      cred.host 为空时仅当触发同步的用户是平台管理员才可用，系统内部调用（自动同步，无触发人）一律拒绝；
    - team 凭据：凭据团队必须等于项目当前团队；
    - personal 凭据：所有者必须仍存在、启用，且仍是项目团队成员（模型未记录"谁绑定的"；
      绑定 / 修改 git_url 时 API 层已要求调用者就是所有者）；
    - platform 凭据：绑定时已要求管理员，这里只校验主机。
    """
    from app.services.credential_service import parse_git_host
    git_url = getattr(project, "git_url", None)
    label = f"Git 凭据 #{cred.id}"
    if cred.host:
        actual = parse_git_host(git_url)
        expected = str(cred.host).strip().lower()
        if not actual or actual != expected:
            raise GitSyncError(
                f"{label} 仅允许用于主机 {expected}，与项目仓库主机 {actual or '未知'} 不一致，已拒绝同步（未发送凭据）")
    else:
        admin = False
        if actor_user_id and db is not None:
            from app.core.permissions import Perm, as_principal
            from app.models import User
            user = db.get(User, actor_user_id)
            if user is not None and _user_active(user):
                admin = as_principal(user, db).has(Perm.PLATFORM_CREDENTIALS)
        if not admin:
            raise GitSyncError(f"{label} 未绑定主机，仅管理员触发的同步可用，已拒绝同步（未发送凭据）")
    scope = cred.scope or "platform"
    team_id = getattr(project, "team_id", None)
    if scope == "team":
        if cred.team_id is None or team_id is None or int(cred.team_id) != int(team_id):
            raise GitSyncError(f"{label} 不属于项目所在团队，已拒绝同步（未发送凭据）")
    elif scope == "personal":
        from app.core.permissions import as_principal
        from app.models import User
        owner = db.get(User, cred.owner_user_id) if (db is not None and cred.owner_user_id) else None
        if owner is None or not _user_active(owner):
            raise GitSyncError(f"{label} 的所有者不存在或已停用，已拒绝同步（未发送凭据）")
        if team_id is None or not as_principal(owner, db).permissions(int(team_id)):
            raise GitSyncError(f"{label} 的所有者已不是项目团队成员，已拒绝同步（未发送凭据）")
    elif scope != "platform":
        raise GitSyncError(f"{label} 作用域未知：{scope}，已拒绝同步")


def resolve_project_credential(db, project, *, actor_user_id: Optional[int] = None) -> SimpleNamespace:
    """项目 Git 凭据：project.git_credential_id → GitCredential（复核主机 / 作用域后解密）；未配置则匿名。

    绑定的凭据已停用 / 删除 / 主机或作用域不匹配 → 抛 GitSyncError，不回退匿名、不发送凭据。"""
    cred_id = getattr(project, "git_credential_id", None)
    if not cred_id:
        return _anonymous_credential()
    if db is None:
        raise GitSyncError("无法校验项目绑定的 Git 凭据，已拒绝同步")
    from app.models import GitCredential
    cred = db.query(GitCredential).filter(GitCredential.id == cred_id).first()
    if cred is None or not cred.is_active:
        raise GitSyncError(f"项目绑定的 Git 凭据 #{cred_id} 已停用或已删除，已拒绝同步；"
                           "请在项目设置里重新选择凭据或清空")
    check_project_credential_usable(db, project, cred, actor_user_id=actor_user_id)
    return SimpleNamespace(
        git_auth_type=(getattr(cred, "auth_type", None) or "password"),
        git_username=decrypt_or_plain(getattr(cred, "username", None)),
        git_password=decrypt_or_plain(getattr(cred, "password", None)),
        git_ssh_key=decrypt_or_plain(getattr(cred, "ssh_key", None)),
        git_passphrase=decrypt_or_plain(getattr(cred, "passphrase", None)),
    )


def _sshify_url(url: str, cred: SimpleNamespace) -> str:
    """使用 SSH 私钥时把 https URL 转成 scp 风格 URL（git 才会走 GIT_SSH_COMMAND）"""
    if not (cred and getattr(cred, "git_auth_type", None) == "ssh" and getattr(cred, "git_ssh_key", None)):
        return url
    from urllib.parse import urlparse
    parsed = urlparse(url)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        path = parsed.path.lstrip("/")
        converted = f"git@{parsed.hostname}:{path}"
        if not converted.endswith(".git"):
            converted += ".git"
        return converted
    return url


def _write_secret(path: str, content: str, mode: int = 0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(path, mode)


@contextlib.contextmanager
def git_auth_env(cred: SimpleNamespace = None, extra: Optional[dict] = None):
    """构造带凭据的 git 环境（临时文件 0600/0700，结束后清理）。yield (env, secrets)"""
    env = _base_env(extra)
    secrets: List[str] = []
    paths: List[str] = []
    try:
        if cred is not None:
            username = getattr(cred, "git_username", None)
            password = getattr(cred, "git_password", None)
            ssh_key = getattr(cred, "git_ssh_key", None)
            passphrase = getattr(cred, "git_passphrase", None)
            if getattr(cred, "git_auth_type", "password") == "password" and (username or password):
                fd, askpass = tempfile.mkstemp(prefix="crawlo_git_askpass_", text=True)
                os.close(fd)
                _write_secret(askpass, '#!/bin/sh\n'
                                      'case "$1" in *sername*) printf "%s" "$CRAWLO_GIT_USER";; '
                                      '*) printf "%s" "$CRAWLO_GIT_PASS";; esac\n', 0o700)
                paths.append(askpass)
                env["GIT_ASKPASS"] = askpass
                env["GIT_ASKPASS_REQUIRE"] = "force"
                env["GIT_TERMINAL_PROMPT"] = "0"
                env["CRAWLO_GIT_USER"] = username or "x-access-token"
                env["CRAWLO_GIT_PASS"] = password or ""
                if password:
                    secrets.append(password)
                if username and password:
                    secrets.append(username)
            elif getattr(cred, "git_auth_type", "password") == "ssh" and ssh_key:
                fd, key_path = tempfile.mkstemp(prefix="crawlo_git_key_")
                os.close(fd)
                _write_secret(key_path, ssh_key, 0o600)
                paths.append(key_path)
                env["GIT_SSH_COMMAND"] = (
                    f"ssh -i {key_path} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"
                )
                if passphrase:
                    fd, askpass = tempfile.mkstemp(prefix="crawlo_git_askpass_", text=True)
                    os.close(fd)
                    _write_secret(askpass, '#!/bin/sh\nprintf "%s" "$CRAWLO_GIT_PASS"\n', 0o700)
                    paths.append(askpass)
                    env["SSH_ASKPASS"] = askpass
                    env["SSH_ASKPASS_REQUIRE"] = "force"
                    env["CRAWLO_GIT_PASS"] = passphrase
                    secrets.append(passphrase)
        yield env, secrets
    finally:
        for p in paths:
            try:
                os.unlink(p)
            except OSError:
                pass


def fetch_mirror(project_id, git_url: str, *, env: Optional[dict] = None, env_extra: Optional[dict] = None,
                 validate_url: bool = True, timeout: int = 300) -> Path:
    """建立 / 更新项目的裸镜像（clone --mirror 首次，之后 fetch --prune --tags）。返回镜像路径"""
    if validate_url:
        git_url = validate_git_url(git_url)
    if not git_url or git_url.startswith("-"):
        raise GitSyncError("Git 地址非法")
    run_env = env if env is not None else _base_env(env_extra)
    mirror = mirror_path(project_id)
    mirror.parent.mkdir(parents=True, exist_ok=True)
    if not (mirror / "HEAD").exists():
        if mirror.exists():
            shutil.rmtree(mirror, ignore_errors=True)
        tmp = mirror.with_name(f".{mirror.name}.tmp-{uuid.uuid4().hex[:8]}")
        try:
            rc, out, err = _run_git(git_base_cmd() + ["clone", "--mirror", "--", git_url, str(tmp)],
                                    cwd=str(mirror.parent), env=run_env, timeout=timeout)
            if rc != 0:
                raise GitSyncError(_text(err) or _text(out) or "git clone --mirror 失败")
            os.replace(tmp, mirror)
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
        return mirror

    # 已有镜像：确保 origin 指向当前项目地址（不含凭据），然后 fetch
    rc, out, err = _run_git(git_base_cmd() + ["remote", "set-url", "origin", git_url],
                            cwd=str(mirror), env=run_env, timeout=60)
    if rc != 0:
        raise GitSyncError(_text(err) or _text(out) or "更新 origin 地址失败")
    rc, out, err = _run_git(git_base_cmd() + ["fetch", "--prune", "--tags", "origin"],
                            cwd=str(mirror), env=run_env, timeout=timeout)
    if rc != 0:
        raise GitSyncError(_text(err) or _text(out) or "git fetch 失败")
    return mirror


def resolve_ref(mirror: Path, ref: str) -> str:
    """把分支 / tag / commit 解析成 40 位 commit sha"""
    ref = validate_ref(ref)
    if ref.startswith("refs/"):
        candidates = [ref]
    elif HEX_RE.match(ref):
        candidates = [ref, f"refs/heads/{ref}", f"refs/tags/{ref}"]
    else:
        candidates = [f"refs/heads/{ref}", f"refs/tags/{ref}", ref]
    for cand in candidates:
        rc, out, _err = _run_git(git_base_cmd() + ["rev-parse", "--verify", f"{cand}^{{commit}}"],
                                 cwd=str(mirror), env=_base_env(), timeout=60)
        sha = _text(out)
        if rc == 0 and re.fullmatch(r"[0-9a-f]{40}", sha):
            return sha
    raise GitSyncError(f"找不到 Git ref：{ref}")


def commit_message(mirror: Path, commit: str) -> Optional[str]:
    rc, out, _err = _run_git(git_base_cmd() + ["log", "-1", "--format=%s", commit],
                             cwd=str(mirror), env=_base_env(), timeout=60)
    msg = _text(out)
    return msg[:512] if rc == 0 and msg else None


def archive_tree(mirror: Path, commit: str, subdir: Optional[str] = None) -> bytes:
    """git archive <commit> [subdir] → tar 流（bytes）"""
    if not re.fullmatch(r"[0-9a-f]{40}", commit or ""):
        raise GitSyncError("commit 非法")
    sub = validate_subdir(subdir)
    cmd = git_base_cmd() + ["archive", "--format=tar", commit]
    if sub:
        cmd.append(sub)
    rc, out, err = _run_git(cmd, cwd=str(mirror), env=_base_env(), timeout=180)
    if rc != 0:
        detail = _text(err) or _text(out) or "git archive 失败"
        if sub:
            detail = f"{detail}（subdir={sub}）"
        raise GitSyncError(detail)
    return out


def _detect_archive_subdir(tar_bytes: bytes) -> str:
    """仓库根没有 crawlo.cfg、但唯一一层子目录有 crawlo.cfg 时返回该子目录（否则空串）"""
    import tarfile as _tarfile
    try:
        with _tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:*") as tf:
            names = []
            for m in tf:
                name = (m.name or "").replace("\\", "/")
                while name.startswith("./"):
                    name = name[2:]
                if name.startswith("/") or ".." in name.split("/"):
                    continue
                names.append(name.rstrip("/"))
    except Exception:
        return ""
    if "crawlo.cfg" in names:
        return ""
    candidates = sorted({n.split("/")[0] for n in names if n.count("/") == 1 and n.endswith("/crawlo.cfg")})
    return candidates[0] if len(candidates) == 1 else ""


def sync_project_git(
    db,
    project,
    *,
    ref: Optional[str] = None,
    actor=None,
    created_by: Optional[int] = None,
    env_extra: Optional[dict] = None,
    validate_url: bool = True,
    log=None,
) -> dict:
    """同步项目 Git 仓库：fetch → 解析 ref → archive → 规范化打包 → 生成版本（可选发布由调用方决定）。

    返回 {"revision", "created", "commit", "ref", "mirror", "analysis"}。
    代码包缺少 crawlo.cfg 时写入 failed 版本并抛 GitSyncError(revision_id=...)。
    """
    git_url = (getattr(project, "git_url", None) or "").strip()
    if not git_url:
        raise GitSyncError("项目未配置 Git 仓库地址")
    target_ref = validate_ref(ref or getattr(project, "git_ref", None) or "main")
    subdir = validate_subdir(getattr(project, "subdir", None))
    cred = resolve_project_credential(db, project, actor_user_id=created_by)
    if log:
        log(f"开始同步 {git_url} @ {target_ref}")

    with git_auth_env(cred, extra=env_extra) as (env, secrets):
        try:
            url = validate_git_url(git_url) if validate_url else git_url
            url = _sshify_url(url, cred)
            mirror = fetch_mirror(project.id, url, env=env, validate_url=False, timeout=300)
            commit = resolve_ref(mirror, target_ref)
            message = commit_message(mirror, commit)
            if log:
                log(f"镜像已更新，{target_ref} → {commit[:12]}")
            tar_bytes = archive_tree(mirror, commit, subdir or None)
        except GitSyncError as e:
            raise GitSyncError(redact_git_output(str(e), secrets)) from None
        except Exception as e:  # noqa: BLE001
            raise GitSyncError(redact_git_output(f"Git 同步失败: {e}", secrets)) from None

    # 规范化打包（纯本地，不需要凭据环境）；未配置 subdir 时自动识别唯一一层含 crawlo.cfg 的目录
    effective_subdir = subdir
    if not subdir:
        detected = _detect_archive_subdir(tar_bytes)
        if detected:
            effective_subdir = detected
            try:
                project.subdir = detected
                db.commit()
            except Exception:
                db.rollback()
    stream = io.BytesIO(tar_bytes)
    try:
        pack = revisions.pack_tar_stream(stream, strip_prefix=effective_subdir or "",
                                         out_dir=revisions.artifacts_dir() / ".tmp")
    except PackageError:
        raise
    except Exception as e:
        raise GitSyncError(f"规范化代码包失败: {e}") from None

    try:
        analysis = spider_discovery.analyze_artifact(pack.tmp_path)
        if not analysis["check_result"].get("crawlo_cfg"):
            err_msg = "代码包缺少 crawlo.cfg" + (f"（subdir={subdir}）" if subdir else "")
            if "crawlo.cfg" not in analysis["check_result"].get("errors", []):
                analysis["check_result"].setdefault("errors", []).append(err_msg)
            analysis["check_result"]["ok"] = False
            failed, _created = revisions.create_project_revision(
                db, project, pack, source="git", message=message, git_commit=commit,
                python_version=analysis.get("python_version"), crawlo_version=analysis.get("crawlo_version"),
                created_by=created_by, spiders=analysis["spiders"],
                check_result=analysis["check_result"], build_log=err_msg, status="failed", discover=False,
            )
            pack.tmp_path.unlink(missing_ok=True)
            _record_event(db, project.id, "sync", project.current_revision_id, failed.id, actor)
            db.commit()
            if log:
                log(f"失败：{err_msg}")
            raise GitSyncError(err_msg, revision_id=failed.id)
        rev, created = revisions.create_project_revision(
            db, project, pack, source="git", message=message, git_commit=commit,
            python_version=analysis.get("python_version"), crawlo_version=analysis.get("crawlo_version"),
            created_by=created_by, spiders=analysis["spiders"],
            check_result=analysis["check_result"], discover=False,
        )
        if pack.tmp_path.exists():
            pack.tmp_path.unlink(missing_ok=True)
    finally:
        if pack.tmp_path.exists():
            pack.tmp_path.unlink(missing_ok=True)

    _record_event(db, project.id, "sync", project.current_revision_id, rev.id, actor)
    db.commit()
    if log:
        log(f"已生成版本 #{rev.seq}（{rev.source}，digest {rev.digest[:12]}）"
            + ("" if created else "（内容未变，复用已有版本）"))
    return {
        "revision": rev,
        "created": created,
        "commit": commit,
        "ref": target_ref,
        "mirror": str(mirror),
        "analysis": analysis,
    }


# 别名（供调用方 / 测试使用）
sync_project = sync_project_git


def branches(project_id) -> dict:
    """裸镜像里的分支 / tag 列表（只读）"""
    mirror = mirror_path(project_id)
    if not (mirror / "HEAD").exists():
        return {"branches": [], "tags": []}
    rc, out, _ = _run_git(git_base_cmd() + ["for-each-ref", "--format=%(refname:short)",
                                            "refs/heads", "refs/tags"], cwd=str(mirror), env=_base_env(), timeout=60)
    refs = [line.strip() for line in _text(out).splitlines() if line.strip()] if rc == 0 else []
    rc2, out2, _ = _run_git(git_base_cmd() + ["for-each-ref", "--format=%(refname:short)", "refs/heads"],
                            cwd=str(mirror), env=_base_env(), timeout=60)
    heads = set(line.strip() for line in _text(out2).splitlines() if line.strip()) if rc2 == 0 else set()
    return {"branches": sorted(heads), "tags": sorted(r for r in refs if r not in heads)}


def auto_sync_tick(db=None) -> dict:
    """周期任务：检查 auto_sync 的 git 项目是否需要同步（无新提交则不产生新版本）。

    返回 {"checked": n, "synced": [project_id...], "errors": {project_id: msg}}。"""
    from app.core.database import SessionLocal
    from app.models import Project, ProjectStatus
    own = db is None
    db = db or SessionLocal()
    out = {"checked": 0, "synced": [], "errors": {}}
    try:
        projects = (db.query(Project)
                    .filter(Project.status != ProjectStatus.DELETED,
                            Project.source_type == "git",
                            Project.auto_sync == True,  # noqa: E712
                            Project.git_url.isnot(None))
                    .all())
        for project in projects:
            out["checked"] += 1
            try:
                result = sync_project_git(db, project)
                if result["created"]:
                    out["synced"].append(project.id)
            except Exception as e:  # noqa: BLE001
                out["errors"][project.id] = str(e)[:300]
                logger.warning(f"项目 {project.id} 自动同步失败: {e}")
                db.rollback()
    finally:
        if own:
            db.close()
    return out
