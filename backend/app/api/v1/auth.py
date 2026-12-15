import logging
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.core.audit import AuditContext, audit_action, diff_changes, get_audit, no_audit
from app.core.auth import client_ip, generate_api_token, issue_access_token, revoke_user_sessions
from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import ApiError, get_current_user_optional, get_principal
from app.core.permissions import Perm, Principal, normalize_scopes, requires, AUTHENTICATED, PUBLIC
from app.core.security import get_password_hash, verify_password
from app.core.time_utils import cn_now
from app.models import ApiToken, GitCredential, LoginLog, Team, User, UserStatus
from app.schemas.user import (
    ApiTokenCreate, ApiTokenCreated, ApiTokenOut, ChangePasswordRequest, GitCredentialInfo,
    GitCredentialPayload, ProfileUpdate, RegisterRequest, Token, UserOut,
)
from app.services.account_service import (
    check_password_policy, me_payload, permission_catalog, set_password,
)

router = APIRouter(prefix="/auth", tags=["authentication"])

logger = logging.getLogger(__name__)


def _get_client_ip(request: Request) -> str:
    """来源 IP（遵守 TRUSTED_PROXIES，见 core.auth.client_ip）"""
    return client_ip(request)


def _record_login(db: Session, user_id, username: str, ip: str, user_agent: str,
                  success: bool, detail: str = None, failure_code: str = None, method: str = "password"):
    """写入一条登录日志（成功/失败均记录）"""
    try:
        db.add(LoginLog(
            user_id=user_id,
            username=username or "",
            ip=(ip or "")[:64],
            user_agent=(user_agent or "")[:256],
            success=success,
            detail=detail,
            failure_code=failure_code,
            method=method,
            login_at=cn_now(),
        ))
        db.commit()
    except Exception as e:
        logger.warning(f"写入登录日志失败: {e}")
        db.rollback()


def _mask_unknown_username(username: str) -> str:
    """用户名不存在时只记录截断值：用户常把密码误填进用户名框，原样落库等于明文存密码"""
    username = username or ""
    return f"{username[:2]}***" if username else ""


@router.get("/config")
@requires(PUBLIC)
def auth_config():
    """公开的认证配置（登录页据此决定是否显示注册入口）"""
    return {"allow_register": bool(settings.ALLOW_OPEN_REGISTER)}


@router.get("/permissions")
@requires(AUTHENTICATED)
def permissions_catalog(principal: Principal = Depends(get_principal)):
    """权限码与团队角色预设（前端展示用）"""
    return permission_catalog()


@router.post("/login", response_model=Token)
@no_audit("登录另有 login_log（含失败原因、来源 IP）")
@requires(PUBLIC)
def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db)
):
    ip = _get_client_ip(request)
    user_agent = request.headers.get("User-Agent", "")
    now = cn_now()

    user = db.query(User).filter(User.username == form_data.username).first()

    # 锁定期内直接拒绝，不校验密码（防止锁定期间继续爆破）
    if user is not None and user.locked_until is not None and user.locked_until > now:
        _record_login(db, user.id, user.username, ip, user_agent, success=False,
                      detail="账号已锁定", failure_code="locked")
        minutes = max(1, int((user.locked_until - now).total_seconds() // 60) + 1)
        raise ApiError(423, "account_locked", f"登录失败次数过多，账号已锁定，请 {minutes} 分钟后再试")

    if not user or not user.password_hash or not verify_password(form_data.password, user.password_hash):
        failure_code = "bad_credentials" if user else "unknown_user"
        detail = "用户名或密码错误"
        if user is not None:
            user.failed_login_count = (user.failed_login_count or 0) + 1
            if user.failed_login_count >= settings.LOGIN_MAX_FAILURES:
                user.locked_until = now + timedelta(minutes=settings.LOGIN_LOCK_MINUTES)
                user.failed_login_count = 0
                failure_code = "locked"
                detail = f"连续失败 {settings.LOGIN_MAX_FAILURES} 次，锁定 {settings.LOGIN_LOCK_MINUTES} 分钟"
            db.commit()
        _record_login(
            db, user.id if user else None,
            user.username if user else _mask_unknown_username(form_data.username),
            ip, user_agent, success=False, detail=detail, failure_code=failure_code,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.status == UserStatus.PENDING:
        _record_login(db, user.id, user.username, ip, user_agent, success=False,
                      detail="账号待审批", failure_code="pending")
        raise ApiError(status.HTTP_403_FORBIDDEN, "account_pending", "账号正在等待管理员审批")
    if user.status != UserStatus.ACTIVE:
        _record_login(db, user.id, user.username, ip, user_agent, success=False,
                      detail="账号已停用", failure_code="disabled")
        raise ApiError(status.HTTP_403_FORBIDDEN, "account_disabled", "账号已停用")

    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = now
    db.commit()
    access_token = issue_access_token(user)

    logger.info(f"User {user.username} logged in from IP {ip}")
    _record_login(db, user.id, user.username, ip, user_agent, success=True)
    return {"access_token": access_token, "token_type": "bearer",
            "must_change_password": bool(user.must_change_password)}


@router.post("/logout")
@audit_action("auth.logout", "user")
@requires(AUTHENTICATED)
def logout(
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """登出：令本账号已签发的全部登录 token 失效（所有设备）。API Token 不受影响。"""
    user = principal.user
    revoke_user_sessions(user)
    audit.log(resource=user)
    db.commit()
    return {"message": "已登出"}


@router.get("/login-logs")
@requires(AUTHENTICATED, Perm.PLATFORM_USERS)
def list_login_logs(
    skip: int = 0,
    limit: int = 20,
    username: str = None,
    success: bool = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """登录日志：有 platform:users 的管理员看全部，其他人只看自己"""
    from app.core.pagination import clamp_pagination
    skip, limit = clamp_pagination(skip, limit, default_limit=20)
    query = db.query(LoginLog)
    if not principal.has(Perm.PLATFORM_USERS):
        query = query.filter(LoginLog.user_id == principal.user.id)
    if username:
        query = query.filter(LoginLog.username.like(f"%{username}%"))
    if success is not None:
        query = query.filter(LoginLog.success == success)
    total = query.count()
    items = query.order_by(LoginLog.login_at.desc()).offset(skip).limit(limit).all()
    return {
        "total": total,
        "items": [
            {
                "id": log.id,
                "user_id": log.user_id,
                "username": log.username,
                "ip": log.ip,
                "user_agent": log.user_agent,
                "success": log.success,
                "detail": log.detail,
                "failure_code": log.failure_code,
                "method": log.method,
                "login_at": log.login_at.isoformat() if log.login_at else None,
            }
            for log in items
        ],
        "skip": skip,
        "limit": limit,
    }


@router.post("/register", response_model=UserOut)
@audit_action("auth.register", "user")
@requires(PUBLIC, Perm.PLATFORM_USERS)
def register(
    user_data: RegisterRequest,
    db: Session = Depends(get_db),
    current_user: Principal | None = Depends(get_current_user_optional),
    audit: AuditContext = Depends(get_audit),
):
    """注册。

    - 平台管理员调用：直接创建启用的账号（不属于任何团队，可在用户管理里分配）。
    - 开放注册（ALLOW_OPEN_REGISTER=true）时匿名调用：账号为"待审批"，不属于任何团队，
      管理员 POST /users/{id}/approve 后才能登录。
    - 未开放注册时匿名调用：403。"""
    by_admin = bool(current_user) and current_user.has(Perm.PLATFORM_USERS)
    if not by_admin and not settings.ALLOW_OPEN_REGISTER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="平台未开放注册，请联系管理员创建账号"
        )

    check_password_policy(user_data.password)

    if db.query(User).filter(User.username == user_data.username).first():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Username already registered")
    # 邮箱唯一性（可选项，仅在提供时检查；空值跳过避免 IS NULL 误判）
    if user_data.email and db.query(User).filter(User.email == user_data.email).first():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Email already registered")

    new_user = User(
        username=user_data.username,
        email=user_data.email,
        full_name=user_data.full_name,
        password_hash=get_password_hash(user_data.password),
        password_changed_at=cn_now(),
        status=UserStatus.ACTIVE if by_admin else UserStatus.PENDING,
    )
    db.add(new_user)
    db.flush()
    audit.log(resource=new_user, actor=current_user if by_admin else new_user,
              changes={"status": {"from": None, "to": new_user.status.value}})
    db.commit()
    db.refresh(new_user)
    return UserOut.from_user(new_user, teams=[])


# ==================== 本人 ====================

@router.get("/me")
@requires(AUTHENTICATED)
def get_current_user_info(
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """当前用户：{..., is_superuser, must_change_password, teams:[{id,name,role,permissions}]}"""
    return me_payload(db, principal)


@router.patch("/me")
@audit_action("user.profile.update", "user")
@requires(AUTHENTICATED)
def update_my_profile(
    body: ProfileUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """修改本人资料（姓名、邮箱）"""
    user = principal.user
    data = body.model_dump(exclude_unset=True)
    if data.get("email") and data["email"] != user.email:
        if db.query(User).filter(User.email == data["email"], User.id != user.id).first():
            raise HTTPException(status_code=400, detail="邮箱已被使用")
    changes = diff_changes(user, data)
    for key, value in data.items():
        setattr(user, key, value)
    audit.log(resource=user, changes=changes)
    db.commit()
    return me_payload(db, principal)


@router.put("/me/password")
@audit_action("auth.password.change", "user")
@requires(AUTHENTICATED)
def change_my_password(
    body: ChangePasswordRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """修改本人密码（需要旧密码）。成功后旧的登录 token 全部失效，响应里返回新的 access_token。"""
    if principal.token is not None:
        raise HTTPException(status_code=403, detail="API Token 不能修改密码，请登录后操作")
    user = principal.user
    if not user.password_hash or not verify_password(body.old_password, user.password_hash):
        raise HTTPException(status_code=400, detail="旧密码不正确")
    if body.old_password == body.new_password:
        raise HTTPException(status_code=400, detail="新密码不能与旧密码相同")
    set_password(user, body.new_password, must_change=False)
    audit.log(resource=user, changes={"password": {"from": "***", "to": "***"}})
    db.commit()
    return {"message": "密码已修改", "access_token": issue_access_token(user), "token_type": "bearer"}


# ==================== 个人 API Token ====================

def _token_query(db: Session, user_id: int):
    return db.query(ApiToken).filter(ApiToken.user_id == user_id)


@router.get("/me/tokens", response_model=list[ApiTokenOut])
@requires(AUTHENTICATED)
def list_my_tokens(
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    rows = _token_query(db, principal.user.id).order_by(ApiToken.created_at.desc(), ApiToken.id.desc()).all()
    return [ApiTokenOut.from_row(r) for r in rows]


@router.post("/me/tokens", response_model=ApiTokenCreated, status_code=201)
@audit_action("token.create", "api_token")
@requires(AUTHENTICATED, Perm.PLATFORM_TEAMS)
def create_my_token(
    body: ApiTokenCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """创建 API Token。明文（cpt_<prefix>_<secret>）只在这次响应里返回。

    - scopes 为空：与本人权限相同；否则有效权限 = 本人权限 ∩ scopes（如只给 Prometheus 用：["metrics:read"]）。
    - team_id：限定只在该团队内有效（本人必须是该团队成员）。"""
    if principal.token is not None:
        raise HTTPException(status_code=403, detail="不能用 API Token 创建新的 API Token")
    try:
        scopes = normalize_scopes(body.scopes)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if body.team_id is not None:
        team = db.query(Team).filter(Team.id == body.team_id, Team.archived_at.is_(None)).first()
        if team is None or (body.team_id not in principal.memberships and not principal.has(Perm.PLATFORM_TEAMS)):
            raise HTTPException(status_code=404, detail="团队不存在")
    token, prefix, token_hash = generate_api_token()
    row = ApiToken(
        user_id=principal.user.id, team_id=body.team_id, name=body.name, prefix=prefix,
        token_hash=token_hash, scopes=scopes,
        expires_at=cn_now() + timedelta(days=body.expires_in_days) if body.expires_in_days else None,
        created_at=cn_now(),
    )
    db.add(row)
    db.flush()
    audit.log(resource=row, team_id=body.team_id,
              changes={"scopes": {"from": None, "to": scopes}, "team_id": {"from": None, "to": body.team_id}})
    db.commit()
    db.refresh(row)
    return ApiTokenCreated(**ApiTokenOut.from_row(row).model_dump(), token=token)


@router.delete("/me/tokens/{token_id}")
@audit_action("token.revoke", "api_token")
@requires(AUTHENTICATED)
def revoke_my_token(
    token_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    row = _token_query(db, principal.user.id).filter(ApiToken.id == token_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Token 不存在")
    if row.revoked_at is None:
        row.revoked_at = cn_now()
        audit.log(resource=row, team_id=row.team_id)
        db.commit()
    return {"message": "已吊销", "id": token_id}


# ==================== 个人 Git 凭据 ====================

@router.get("/me/git-credentials", response_model=GitCredentialInfo)
@requires(AUTHENTICATED)
def get_my_git_credentials(
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal),
):
    """获取当前用户的个人 Git 凭据（V3 P3：读 git_credential(scope='personal')，脱敏不回传秘密）"""
    from app.services.credential_service import (
        get_personal_credential, mask_credential_fields, mask_git_credential,
    )

    user = current_user.user
    row = get_personal_credential(db, user.id)
    if row is not None:
        return GitCredentialInfo(configured=True, **mask_git_credential(row))
    # 兼容：尚未迁移的旧 user.git_credentials 加密 JSON（只读）
    from app.services.credential_service import unpack_user_credentials
    legacy = unpack_user_credentials(user)
    if legacy:
        return GitCredentialInfo(configured=True, **mask_credential_fields(legacy))
    return GitCredentialInfo(configured=False)


@router.put("/me/git-credentials", response_model=GitCredentialInfo)
@audit_action("user.git_credential.update", "user")
@requires(AUTHENTICATED)
def save_my_git_credentials(
    payload: GitCredentialPayload,
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """保存/更新当前用户的个人 Git 凭据（写入 git_credential(scope='personal')，秘密字段留空保留原值）"""
    from app.core.crypto import encrypt_text
    from app.services.credential_service import (
        get_personal_credential, mask_git_credential, normalize_host,
        unpack_user_credentials, unique_credential_name,
    )

    user = current_user.user
    if payload.auth_type not in ("password", "ssh"):
        raise HTTPException(status_code=400, detail="认证方式仅支持 password 或 ssh")

    row = get_personal_credential(db, user.id)
    legacy = (unpack_user_credentials(user) or {}) if row is None else {}

    has_password = bool(payload.password) or bool(row.password if row else legacy.get("password"))
    has_ssh_key = bool(payload.ssh_key) or bool(row.ssh_key if row else legacy.get("ssh_key"))
    if payload.auth_type == "password" and not has_password:
        raise HTTPException(status_code=400, detail="密码/Token 不能为空")
    if payload.auth_type == "ssh" and not has_ssh_key:
        raise HTTPException(status_code=400, detail="SSH 私钥不能为空")

    if payload.host is not None:
        try:
            host = normalize_host(payload.host)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        host = row.host if row is not None else None

    if payload.password:
        password_enc = encrypt_text(payload.password)
    elif row is not None:
        password_enc = row.password
    elif legacy.get("password"):
        password_enc = encrypt_text(legacy.get("password"))
    else:
        password_enc = None
    if payload.ssh_key:
        ssh_key_enc = encrypt_text(payload.ssh_key)
    elif row is not None:
        ssh_key_enc = row.ssh_key
    elif legacy.get("ssh_key"):
        ssh_key_enc = encrypt_text(legacy.get("ssh_key"))
    else:
        ssh_key_enc = None
    if payload.passphrase:
        passphrase_enc = encrypt_text(payload.passphrase)
    elif row is not None:
        passphrase_enc = row.passphrase
    elif legacy.get("passphrase"):
        passphrase_enc = encrypt_text(legacy.get("passphrase"))
    else:
        passphrase_enc = None

    username = payload.username if payload.username is not None else (
        row.username if row is not None else legacy.get("username"))
    default_branch = payload.default_branch if payload.default_branch is not None else (
        row.default_branch if row is not None else legacy.get("default_branch"))

    if row is None:
        row = GitCredential(
            name=unique_credential_name(db, f"personal:{user.username or user.id}"),
            description="个人 Git 凭据",
            scope="personal",
            owner_user_id=user.id,
            team_id=None,
            host=host,
            auth_type=payload.auth_type,
            username=username,
            password=password_enc,
            ssh_key=ssh_key_enc,
            passphrase=passphrase_enc,
            default_branch=default_branch,
            is_active=True,
            created_by=user.id,
        )
        db.add(row)
        db.flush()
    else:
        row.host = host
        row.auth_type = payload.auth_type
        row.username = username
        row.password = password_enc
        row.ssh_key = ssh_key_enc
        row.passphrase = passphrase_enc
        row.default_branch = default_branch
        row.is_active = True

    # 旧列保留但清空（下一版删除）
    user.git_credentials = None
    audit.log(resource=user, changes={"auth_type": payload.auth_type, "scope": "personal",
                                      "git_password": "***"})
    db.commit()
    db.refresh(row)
    return GitCredentialInfo(configured=True, **mask_git_credential(row))


@router.delete("/me/git-credentials")
@audit_action("user.git_credential.delete", "user")
@requires(AUTHENTICATED)
def delete_my_git_credentials(
    db: Session = Depends(get_db),
    current_user: Principal = Depends(get_principal),
    audit: AuditContext = Depends(get_audit),
):
    """清除当前用户的个人 Git 凭据（删除 scope='personal' 行；兼容列一并清空）"""
    user = current_user.user
    rows = (db.query(GitCredential)
            .filter(GitCredential.scope == "personal", GitCredential.owner_user_id == user.id)
            .all())
    for row in rows:
        db.delete(row)
    user.git_credentials = None
    audit.log(resource=user, changes={"scope": {"from": "personal", "to": None}})
    db.commit()
    return {"message": "已清除个人 Git 凭据"}
