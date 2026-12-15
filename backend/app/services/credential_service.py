"""
Git 凭据服务（V3 P3：单表合并后的解析与授权）

职责：
1. 旧个人凭据（user.git_credentials，加密 JSON）的打包/解包/展示（只读兼容；迁移 p3_params 已转表）
2. Git 凭据解析（权限 + 主机校验的唯一入口，任何调用方都受约束）：
   - 个人凭据（scope=personal）：只有所有者可用
   - 团队凭据（scope=team）：仅该团队成员（credential:use）可用，且项目团队一致
   - 平台凭据（scope=platform）：仅平台管理员可引用（沿用 P0 规则）
   - 主机绑定：credential.host 必须与爬虫 / 项目 git_url 的主机一致；
     host 为空时仅管理员可用（系统内部调用不传 actor 时视为内部主体，仍校验非空 host）
3. 个人凭据读取/写入（/auth/me/git-credentials 使用 scope='personal' 行）
"""
from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Optional
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from app.core.crypto import encrypt_text, decrypt_text, decrypt_or_plain
from app.models import User, GitCredential, Project

SCOPES = ("personal", "team", "platform")
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,253}[a-z0-9])?$")
_SCP_RE = re.compile(r"^(?P<user>[A-Za-z0-9_][A-Za-z0-9._~-]*)@(?P<host>[A-Za-z0-9][A-Za-z0-9.-]*):(?P<path>[^\s]+)$")


class CredentialError(ValueError):
    """凭据不可用（带 HTTP 状态码，路由层转 HTTPException）"""

    def __init__(self, message: str, status_code: int = 403):
        super().__init__(message)
        self.status_code = status_code


# ==================== 主机 ====================

def parse_git_host(url: Optional[str]) -> Optional[str]:
    """从 Git 地址解析主机（小写）；无法解析返回 None。支持 https://、ssh://、user@host:path。"""
    if not url:
        return None
    url = str(url).strip()
    if not url:
        return None
    try:
        if "://" in url:
            parsed = urlparse(url)
            host = parsed.hostname
            return host.lower() if host else None
        m = _SCP_RE.match(url)
        if m:
            return m.group("host").lower()
    except ValueError:
        return None
    return None


def normalize_host(value: Optional[str]) -> Optional[str]:
    """校验并规范化 host（只填主机名，小写）。空值返回 None；非法抛 ValueError。"""
    if value is None:
        return None
    h = str(value).strip().lower()
    if not h:
        return None
    if "://" in h or "/" in h or "@" in h or ":" in h or any(c.isspace() for c in h):
        raise ValueError("host 只填写主机名，如 git.example.com")
    if len(h) > 255 or not _HOST_RE.match(h) or ".." in h:
        raise ValueError("host 格式非法")
    return h


# ==================== 旧个人凭据（user.git_credentials 兼容） ====================

def pack_user_credentials(payload: dict) -> str:
    """将个人凭据打包为加密 JSON 字符串"""
    data = {
        "auth_type": payload.get("auth_type") or "password",
        "username": payload.get("username") or "",
        "password": payload.get("password") or "",
        "ssh_key": payload.get("ssh_key") or "",
        "passphrase": payload.get("passphrase") or "",
        "default_branch": payload.get("default_branch") or "",
    }
    return encrypt_text(json.dumps(data, ensure_ascii=False))


def unpack_user_credentials(user: User) -> Optional[dict]:
    """解包旧个人凭据；未配置或解密失败返回 None"""
    if not getattr(user, "git_credentials", None):
        return None
    plain = decrypt_text(user.git_credentials)
    if not plain:
        return None
    try:
        return json.loads(plain)
    except json.JSONDecodeError:
        return None


def mask_user_credentials(user: User) -> Optional[dict]:
    """旧个人凭据的脱敏展示（不回传秘密本体）"""
    data = unpack_user_credentials(user)
    if data is None:
        return None
    return mask_credential_fields(data)


def mask_credential_fields(data: dict) -> dict:
    return {
        "auth_type": data.get("auth_type") or "password",
        "username": data.get("username") or "",
        "default_branch": data.get("default_branch") or "",
        "has_password": bool(data.get("password")),
        "has_ssh_key": bool(data.get("ssh_key")),
        "has_passphrase": bool(data.get("passphrase")),
    }


def mask_git_credential(cred: GitCredential) -> dict:
    """GitCredential 行的脱敏展示（/auth/me/git-credentials 用）"""
    return {
        "auth_type": cred.auth_type or "password",
        "username": cred.username or "",
        "default_branch": cred.default_branch or "",
        "host": cred.host,
        "has_password": bool(cred.password),
        "has_ssh_key": bool(cred.ssh_key),
        "has_passphrase": bool(cred.passphrase),
    }


def unique_credential_name(db: Session, base: str, exclude_id: Optional[int] = None) -> str:
    """git_credential.name 全局唯一（表约束）：冲突时追加 -2/-3..."""
    base = (base or "credential")[:100]
    candidate = base
    n = 2
    while True:
        q = db.query(GitCredential.id).filter(GitCredential.name == candidate)
        if exclude_id is not None:
            q = q.filter(GitCredential.id != exclude_id)
        if q.first() is None:
            return candidate
        suffix = f"-{n}"
        candidate = base[:100 - len(suffix)] + suffix
        n += 1


def get_personal_credential(db: Session, user_id: int, *, active_only: bool = False) -> Optional[GitCredential]:
    q = db.query(GitCredential).filter(
        GitCredential.scope == "personal", GitCredential.owner_user_id == user_id)
    if active_only:
        q = q.filter(GitCredential.is_active == True)  # noqa: E712
    return q.order_by(GitCredential.id).first()


def ensure_personal_credential(db: Session, user: User) -> Optional[GitCredential]:
    """取用户个人凭据行；没有时把旧 user.git_credentials JSON 转成 scope='personal' 行（按需迁移）。"""
    cred = get_personal_credential(db, user.id)
    if cred is not None:
        return cred
    legacy = unpack_user_credentials(user)
    if not legacy:
        return None
    cred = GitCredential(
        name=unique_credential_name(db, f"personal:{user.username or user.id}"),
        description="个人 Git 凭据",
        scope="personal",
        owner_user_id=user.id,
        team_id=None,
        host=None,
        auth_type=legacy.get("auth_type") or "password",
        username=legacy.get("username") or None,
        password=encrypt_text(legacy.get("password")) if legacy.get("password") else None,
        ssh_key=encrypt_text(legacy.get("ssh_key")) if legacy.get("ssh_key") else None,
        passphrase=encrypt_text(legacy.get("passphrase")) if legacy.get("passphrase") else None,
        default_branch=legacy.get("default_branch") or None,
        is_active=True,
        created_by=user.id,
    )
    db.add(cred)
    user.git_credentials = None
    db.flush()
    return cred


# ==================== 作用域与主机校验 ====================

def _principal(actor, db: Session):
    from app.core.permissions import as_principal
    return as_principal(actor, db)


def _is_admin(principal) -> bool:
    from app.core.permissions import Perm
    return principal.has(Perm.PLATFORM_CREDENTIALS)


def validate_credential_reference(db: Session, actor, cred: GitCredential, *,
                                  project_team_id: Optional[int] = None,
                                  git_url: Optional[str] = None) -> None:
    """校验 actor 能否引用/使用该凭据；不通过抛 CredentialError（带状态码与 denied 审计标记）。"""
    from app.core.permissions import Perm, mark_denied
    p = _principal(actor, db)
    scope = cred.scope or "platform"
    if scope == "platform":
        if not p.has(Perm.PLATFORM_CREDENTIALS):
            mark_denied(p, Perm.PLATFORM_CREDENTIALS, resource=("git_credential", cred.id))
            raise CredentialError("平台 Git 凭据只能由管理员引用，请使用个人凭据或团队凭据", 403)
    elif scope == "team":
        if cred.team_id is None:
            raise CredentialError("团队 Git 凭据缺少 team_id", 400)
        team_id = int(cred.team_id)
        is_member = team_id in getattr(p, "memberships", {})
        if not p.is_superuser and not is_member:
            mark_denied(p, Perm.CREDENTIAL_USE, team_id, resource=("git_credential", cred.id))
            raise CredentialError("Git 凭据不存在", 404)
        if not p.has(Perm.CREDENTIAL_USE, team_id):
            mark_denied(p, Perm.CREDENTIAL_USE, team_id, resource=("git_credential", cred.id))
            raise CredentialError("没有权限使用该团队 Git 凭据（需要 credential:use）", 403)
        if project_team_id is not None and int(project_team_id) != team_id:
            raise CredentialError("该团队 Git 凭据不属于此项目团队", 403)
    elif scope == "personal":
        if cred.owner_user_id is None or int(cred.owner_user_id) != int(p.user.id):
            raise CredentialError("Git 凭据不存在", 404)
    else:
        raise CredentialError(f"未知的 Git 凭据作用域：{scope}", 400)

    # 主机校验：有 host 时必须与仓库主机一致；host 为空仅管理员可用
    if cred.host:
        actual = parse_git_host(git_url)
        if not actual or actual != str(cred.host).strip().lower():
            raise CredentialError(
                f"Git 凭据仅允许用于主机 {cred.host}，与仓库主机 {actual or '未知'} 不一致", 400)
    elif not _is_admin(p):
        raise CredentialError("该 Git 凭据未绑定主机，仅管理员可用", 403)


# ==================== 爬虫凭据解析（唯一入口） ====================

def resolve_spider_git_credentials(db: Session, spider, actor=None) -> SimpleNamespace:
    """
    解析爬虫 Git 操作实际使用的凭据，返回带 git_* 属性的轻量对象：
    - spider.git_credential_id 指向有效凭据 → 校验作用域与主机后解密使用
    - 否则 → 使用爬虫自身内联凭据（旧数据兼容）
    actor 为空表示系统内部调用（如后台同步）：仍校验非空 host 与仓库主机一致，空 host 视为内部可用。
    """
    project = None
    if getattr(spider, "project", None) is not None:
        project = spider.project
    elif getattr(spider, "project_id", None) is not None:
        project = db.query(Project).filter(Project.id == spider.project_id).first()
    project_team_id = project.team_id if project is not None else getattr(spider, "team_id", None)
    git_url = getattr(spider, "git_url", None) or (project.git_url if project is not None else None)

    if spider.git_credential_id:
        cred = db.query(GitCredential).filter(
            GitCredential.id == spider.git_credential_id,
            GitCredential.is_active == True,  # noqa: E712
        ).first()
        if cred:
            if actor is not None:
                validate_credential_reference(db, actor, cred, project_team_id=project_team_id, git_url=git_url)
            elif cred.host:
                actual = parse_git_host(git_url)
                if not actual or actual != str(cred.host).strip().lower():
                    raise CredentialError(
                        f"Git 凭据仅允许用于主机 {cred.host}，与仓库主机 {actual or '未知'} 不一致", 400)
            else:
                # 系统内部调用（未带 actor）也不能绕过"空 host 仅管理员可用"
                raise CredentialError("该 Git 凭据未绑定主机，仅管理员可用", 403)
            return SimpleNamespace(
                git_url=git_url,
                git_auth_type=cred.auth_type or "password",
                git_username=cred.username,
                git_password=decrypt_text(cred.password),
                git_ssh_key=decrypt_text(cred.ssh_key),
                git_passphrase=decrypt_text(cred.passphrase),
            )
    # 内联凭据：加密落库后统一解密；存量明文通过 decrypt_or_plain 兼容
    return SimpleNamespace(
        git_url=git_url,
        git_auth_type=spider.git_auth_type,
        git_username=spider.git_username,
        git_password=decrypt_or_plain(spider.git_password),
        git_ssh_key=decrypt_or_plain(spider.git_ssh_key),
        git_passphrase=decrypt_or_plain(spider.git_passphrase),
    )
