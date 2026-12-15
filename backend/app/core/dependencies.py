"""
认证与鉴权依赖（V3 P1）

- get_principal：从 Authorization: Bearer <JWT 或 cpt_ API Token> 认证，返回 Principal。
  Principal 把未定义的属性委托给 User，原来写 `current_user.id / .username` 的代码不用改。
  get_current_user 是它的别名（兼容既有路由）。
- must_change_password 为真时，除 ALLOWED_WHEN_MUST_CHANGE_PASSWORD 之外的接口一律 403，
  响应体带 code=password_change_required，前端据此跳转改密页。
- require(perm)：平台级权限（platform:*、metrics:read）或"在任意团队拥有该权限"。
  按资源（项目 / 爬虫 / 任务 / 调度）鉴权请用 core.access.get_*_for_user(..., perm=...)。
"""
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.audit import audit_state, bind_principal
from app.core.auth import AuthError, authenticate_token, client_ip
from app.core.database import get_db
from app.core.permissions import Perm, Principal, authorize

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")
oauth2_scheme_optional = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)

PASSWORD_CHANGE_REQUIRED = "password_change_required"

# must_change_password 为真时仍可访问的接口（方法, 去掉 API 前缀后的路径）
ALLOWED_WHEN_MUST_CHANGE_PASSWORD = {
    ("GET", "/auth/me"),
    ("PUT", "/auth/me/password"),
    ("POST", "/auth/logout"),
}


class ApiError(HTTPException):
    """带机器可读错误码的 HTTP 异常：响应体为 {"detail": 说明, "code": 错误码}"""

    def __init__(self, status_code: int, code: str, detail: str, headers: Optional[dict] = None):
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.code = code


def _unauthorized(code: str, message: str = "Could not validate credentials") -> ApiError:
    return ApiError(status.HTTP_401_UNAUTHORIZED, code, message, headers={"WWW-Authenticate": "Bearer"})


def _relative_path(request: Request) -> str:
    from app.core.config import settings
    path = request.url.path
    prefix = settings.API_PREFIX
    return path[len(prefix):] if prefix and path.startswith(prefix) else path


def _enforce_password_change(request: Request, principal: Principal) -> None:
    if not getattr(principal.user, "must_change_password", False):
        return
    if (request.method.upper(), _relative_path(request)) in ALLOWED_WHEN_MUST_CHANGE_PASSWORD:
        return
    raise ApiError(status.HTTP_403_FORBIDDEN, PASSWORD_CHANGE_REQUIRED, "请先修改密码")


def get_principal(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> Principal:
    try:
        principal = authenticate_token(db, token, ip=client_ip(request))
    except AuthError as e:
        raise _unauthorized(e.code, e.message)
    state = audit_state(request)
    principal.audit_state = state
    bind_principal(state, principal)
    _enforce_password_change(request, principal)
    return principal


# 兼容名：既有路由仍写 Depends(get_current_user)，拿到的是 Principal
get_current_user = get_principal


def get_current_user_optional(
    request: Request,
    token: Optional[str] = Depends(oauth2_scheme_optional),
    db: Session = Depends(get_db),
) -> Optional[Principal]:
    """可选认证：无 token 或 token 无效时返回 None（不抛 401）"""
    if not token:
        return None
    try:
        principal = authenticate_token(db, token, ip=client_ip(request))
    except AuthError:
        return None
    state = audit_state(request)
    principal.audit_state = state
    bind_principal(state, principal)
    return principal


def require(perm: str):
    """依赖工厂：平台级权限，或在任意一个团队拥有 perm。没有时 403（并记 denied 审计）。"""
    def checker(principal: Principal = Depends(get_principal)) -> Principal:
        authorize(principal, perm)
        return principal
    checker.__name__ = f"require_{perm.replace(':', '_').replace('*', 'all')}"
    return checker


def require_admin(principal: Principal = Depends(get_principal)) -> Principal:
    """平台管理员（is_superuser）。已弃用：V3 P5 起接口一律用 require(Perm.PLATFORM_xxx) 表达具体的平台权限码
    （平台管理员默认拥有全部 platform:*；API Token 的作用域会进一步收窄），本函数不再被任何接口使用。"""
    if not principal.is_superuser:
        from app.core.permissions import mark_denied
        mark_denied(principal, "platform:*")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="需要管理员权限")
    return principal


__all__ = [
    "ApiError", "PASSWORD_CHANGE_REQUIRED", "Perm", "get_principal", "get_current_user",
    "get_current_user_optional", "require", "require_admin",
]
