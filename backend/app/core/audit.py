"""
操作审计（V3 P1，docs/v3-refactor-plan.md 6.1 节"操作审计"）

1. 每个写接口（非 GET）都要声明审计动作：`@audit_action("spider.update", "spider")`，
   或显式标注 `@no_audit("原因")`。tests/test_audit.py 枚举全部路由检查这一点。
2. 业务代码通过依赖拿到 AuditContext，在同一个事务里显式记录：
       audit.log(resource=spider, changes=diff_changes(spider, data))
       db.commit()
   不传 action 时使用接口声明的动作。changes 里的敏感字段（密码、密钥、token 等）记为 "***"。
3. 兜底（AuditMiddleware）：
   - 接口成功返回但业务代码没有显式记录 → 用声明的动作补记一条（资源 ID 取自路径参数）；
   - 鉴权拒绝（authorize 记下的 denied，以及 403）→ 记 result=denied；
   - 其他 4xx（401、422 与普通 404 除外）/ 5xx → 记 result=failed。
   兜底记录用独立会话写入，不影响业务事务。
4. 每个请求都有 request_id（沿用 X-Request-ID 请求头或新生成），写进审计记录并回传到响应头。
"""
from __future__ import annotations

import logging
import re
import uuid
from typing import Any, Callable, Optional

from fastapi import Depends, Request
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.core.database import get_db

logger = logging.getLogger(__name__)

AUDIT_SCOPE_KEY = "crawlopilot.audit"
SENSITIVE_MASK = "***"
_SENSITIVE_RE = re.compile(
    r"(password|passwd|secret|token|ssh_key|private_key|passphrase|credential|webhook|api_key|git_password)",
    re.IGNORECASE,
)


# ==================== 声明 ====================

def audit_action(action: str, resource_type: Optional[str] = None) -> Callable:
    """声明接口的审计动作（点分枚举值，如 spider.update）。只在函数上留标记、不包装函数，sync / async 路由都适用"""
    def deco(fn):
        fn.__audit__ = {"action": action, "resource_type": resource_type}
        return fn
    return deco


def no_audit(reason: str) -> Callable:
    """显式声明某个写接口不记审计（如 Agent 心跳、登录——登录另有 login_log）"""
    def deco(fn):
        fn.__no_audit__ = reason
        return fn
    return deco


def endpoint_audit(endpoint) -> Optional[dict]:
    return getattr(endpoint, "__audit__", None) if endpoint is not None else None


# ==================== 脱敏与差异 ====================

def is_sensitive(key: str) -> bool:
    return bool(_SENSITIVE_RE.search(key or ""))


def mask_changes(value: Any) -> Any:
    """递归脱敏：键名像密码 / 密钥 / token 的值一律记为 ***"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if is_sensitive(str(k)):
                out[k] = SENSITIVE_MASK if v not in (None, "") else v
                if isinstance(v, dict) and set(v) <= {"from", "to"}:
                    out[k] = {kk: (SENSITIVE_MASK if vv not in (None, "") else vv) for kk, vv in v.items()}
            else:
                out[k] = mask_changes(v)
        return out
    if isinstance(value, (list, tuple)):
        return [mask_changes(v) for v in value]
    return _jsonable(value)


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "value") and isinstance(getattr(value, "value"), (str, int)):
        return value.value  # Enum
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    return str(value)


def diff_changes(obj: Any, new_values: dict) -> dict:
    """对比对象当前值与即将写入的值：{"字段": {"from": 旧, "to": 新}}，只含有变化的字段"""
    changes = {}
    for key, new in (new_values or {}).items():
        old = getattr(obj, key, None)
        if _jsonable(old) != _jsonable(new):
            changes[key] = {"from": _jsonable(old), "to": _jsonable(new)}
    return changes


# ==================== 请求级状态 ====================

def audit_state(request_or_scope) -> dict:
    scope = request_or_scope.scope if hasattr(request_or_scope, "scope") else request_or_scope
    return scope.setdefault(AUDIT_SCOPE_KEY, {})


def bind_principal(state: dict, principal) -> None:
    """认证成功后记下主体与身份快照（user_id / username / actor_type / token_id）"""
    state["principal"] = principal
    user = principal.user
    state["actor"] = {
        "actor_type": principal.actor_type,
        "user_id": user.id,
        "username": user.username,
        "token_id": principal.token_id,
    }


def _request_ip(scope: dict, headers: dict) -> str:
    from app.core.auth import client_ip_from
    client = scope.get("client")
    peer = client[0] if client else None
    return client_ip_from(peer, headers.get("x-forwarded-for"))


class AuditContext:
    """请求级审计上下文：principal、ip（遵守 TRUSTED_PROXIES）、UA、request_id。"""

    def __init__(self, db: Optional[Session], state: dict, *, ip: str = "", user_agent: str = "",
                 request_id: str = "", method: str = "", path: str = "", endpoint=None):
        self.db = db
        self.state = state
        self.ip = ip
        self.user_agent = user_agent
        self.request_id = request_id
        self.method = method
        self.path = path
        self.endpoint = endpoint

    @property
    def principal(self):
        return self.state.get("principal")

    def set_team(self, team_id) -> None:
        """记下本次操作涉及的团队（兜底记录用）"""
        if team_id is not None:
            self.state["team_id"] = team_id

    def build(self, action: Optional[str] = None, *, resource: Any = None, resource_type: Optional[str] = None,
              resource_id: Any = None, resource_name: Optional[str] = None, team_id: Optional[int] = None,
              changes: Optional[dict] = None, result: str = "success", detail: Optional[str] = None,
              actor=None):
        from app.models import AuditLog

        declared = endpoint_audit(self.endpoint) or {}
        action = action or declared.get("action") or f"{(self.method or 'call').lower()}"
        if resource is not None:
            resource_type = resource_type or getattr(resource, "__tablename__", None)
            if resource_id is None:
                resource_id = getattr(resource, "id", None)
            if resource_name is None:
                resource_name = getattr(resource, "name", None) or getattr(resource, "username", None)
            if team_id is None:
                team_id = getattr(resource, "team_id", None)
        resource_type = resource_type or declared.get("resource_type")
        if team_id is None:
            team_id = self.state.get("team_id")
        if actor is not None:
            user = getattr(actor, "user", actor)
            ident = {
                "actor_type": getattr(actor, "actor_type", "user"),
                "user_id": getattr(user, "id", None),
                "username": getattr(user, "username", None),
                "token_id": getattr(actor, "token_id", None),
            }
        else:
            # 认证时记下的身份快照：兜底记录在请求结束后写，那时 ORM 对象可能已脱离会话
            ident = self.state.get("actor") or {}
        return AuditLog(
            actor_type=ident.get("actor_type") or "user",
            user_id=ident.get("user_id"),
            username=ident.get("username"),
            token_id=ident.get("token_id"),
            team_id=team_id,
            action=action[:64],
            result=result,
            resource_type=(resource_type or None) and str(resource_type)[:32],
            resource_id=None if resource_id is None else str(resource_id)[:64],
            resource_name=None if resource_name is None else str(resource_name)[:256],
            changes=mask_changes(changes) if changes else None,
            method=(self.method or "")[:8] or None,
            path=(self.path or "")[:512] or None,
            ip=(self.ip or "")[:64] or None,
            user_agent=(self.user_agent or "")[:256] or None,
            request_id=(self.request_id or "")[:64] or None,
            detail=detail,
        )

    def log(self, action: Optional[str] = None, **kwargs):
        """在业务会话里记一条审计（随业务事务一起提交）"""
        entry = self.build(action, **kwargs)
        if self.db is None:
            write_separately(entry)
        else:
            self.db.add(entry)
        if entry.result == "success":
            self.state["logged"] = True
        return entry


def get_audit(request: Request, db: Session = Depends(get_db)) -> AuditContext:
    state = audit_state(request)
    return AuditContext(
        db, state,
        ip=_request_ip(request.scope, {k.lower(): v for k, v in request.headers.items()}),
        user_agent=request.headers.get("user-agent", ""),
        request_id=state.get("request_id", ""),
        method=request.method,
        path=request.url.path,
        endpoint=request.scope.get("endpoint"),
    )


def write_separately(entry) -> None:
    """用独立会话写一条审计（兜底记录、拒绝记录；失败只打日志）"""
    from app.core.database import SessionLocal
    try:
        db = SessionLocal()
        try:
            db.add(entry)
            db.commit()
        finally:
            db.close()
    except Exception as e:  # pragma: no cover - 审计失败不影响请求
        logger.warning(f"审计记录写入失败: {e}")


# ==================== 中间件 ====================

_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class AuditMiddleware:
    """纯 ASGI 中间件：分配 request_id；请求结束后补记兜底审计与拒绝记录。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        incoming = headers.get("x-request-id", "")
        request_id = incoming if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", incoming or "") else uuid.uuid4().hex
        state = scope.setdefault(AUDIT_SCOPE_KEY, {})
        state["request_id"] = request_id
        status_holder = {}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [(b"x-request-id", request_id.encode())]
            await send(message)

        await self.app(scope, receive, send_wrapper)
        try:
            # 兜底审计会同步写库（write_separately 开独立会话）：放进线程池，不阻塞事件循环
            await run_in_threadpool(self._after, scope, headers, state, status_holder.get("status"))
        except Exception as e:  # pragma: no cover
            logger.warning(f"审计兜底记录失败: {e}")

    def _after(self, scope, headers, state, status_code):
        if status_code is None:
            return
        method = scope.get("method", "")
        endpoint = scope.get("endpoint")
        declared = endpoint_audit(endpoint)
        denied = state.get("denied")
        if denied is not None or status_code == 403:
            result = "denied"
        elif status_code < 400:
            if method not in _WRITE_METHODS or declared is None or state.get("logged"):
                return
            result = "success"
        elif status_code in (401, 404, 405, 422):
            return
        else:
            if method not in _WRITE_METHODS or declared is None:
                return
            result = "failed"
        if state.get("principal") is None and result != "success":
            # 未认证的请求不记（401 已在上面排除；这里是匿名接口的失败，如注册参数错误）
            return

        path_params = scope.get("path_params") or {}
        resource_id = None
        for key, value in path_params.items():
            if key.endswith("_id") or key == "id":
                resource_id = value
        detail = None
        team_id = state.get("team_id")
        if denied:
            detail = f"缺少权限 {denied.get('perm')}"
            team_id = denied.get("team_id") if denied.get("team_id") is not None else team_id
        elif result == "failed":
            detail = f"HTTP {status_code}"
        ctx = AuditContext(
            None, state,
            ip=_request_ip(scope, headers),
            user_agent=headers.get("user-agent", ""),
            request_id=state.get("request_id", ""),
            method=method,
            path=scope.get("path", ""),
            endpoint=endpoint,
        )
        action = (declared or {}).get("action") or "access.denied"
        if result == "denied" and declared is None:
            action = "access.denied"
        entry = ctx.build(action, resource_id=resource_id, team_id=team_id, result=result, detail=detail)
        write_separately(entry)
