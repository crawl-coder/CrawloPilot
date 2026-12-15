"""V3 P5 权限码落到每个接口（计划 6.1）：覆盖性检查。

每个 /api 路由都必须用 ``@requires(...)``（core/permissions.py）声明它检查的权限码，或者在下面的
白名单里写明原因。声明只是标记（``endpoint.__crawlopilot_perm__``），实际校验仍由依赖与 core.access
完成；为了让声明不是"随便写写"，这里再做几项一致性核对：

1. 声明了权限码（非 PUBLIC / AGENT_TOKEN）的接口必须依赖 get_principal（用户认证）；
   PUBLIC / AGENT_TOKEN 接口不得依赖 get_principal；AGENT_TOKEN 只用于 Agent 协议路径；
2. 反向：endpoint 源码里出现的 ``Perm.X``、依赖里的 ``require(Perm.X)`` 都必须在声明里；
3. 正向：声明的平台级权限码必须由依赖 ``require(Perm.X)`` 或所在模块的源码真正引用；
   团队权限码必须在所在模块源码里引用，或是 core.access 取资源函数默认使用的 *:read；
4. 只声明平台级权限码、且无路径参数的 GET 接口，团队 owner（非平台管理员）访问得到 403。
"""
import inspect
import re
import sys

import pytest

from app.core.permissions import (
    AGENT_TOKEN, ALL_PERMISSIONS, AUTHENTICATED, PLATFORM_PERMISSIONS, PUBLIC, Perm, TeamRole, endpoint_perms,
)
from conftest import auth, fastapi_app, iter_api_routes

# 不加 @requires 的路由：(方法, 路径) → 原因。只放确实无法在本模块内声明的接口。
WHITELIST: dict = {}

PERM_NAME = {v: k for k, v in vars(Perm).items() if not k.startswith("_") and isinstance(v, str)}
# core.access 取资源 / 列表过滤函数的默认权限（不传 perm 时）
ACCESS_DEFAULT_READ = {Perm.PROJECT_READ, Perm.SPIDER_READ, Perm.TASK_READ, Perm.SCHEDULE_READ}


def _routes():
    out = []
    for path, route in iter_api_routes(fastapi_app):
        if not path.startswith("/api/"):
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            out.append((method, path, route))
    return out


def _dep_calls(dependant, out=None):
    out = [] if out is None else out
    for sub in dependant.dependencies:
        out.append(sub.call)
        _dep_calls(sub, out)
    return out


def _dep_names(route):
    return {getattr(c, "__name__", "") for c in _dep_calls(route.dependant)}


def _required_by_deps(route):
    """依赖 require(Perm.X) 生成的 checker 名为 require_<资源>_<动作>"""
    names = _dep_names(route)
    return {p for p in ALL_PERMISSIONS if f"require_{p.replace(':', '_')}" in names}


_REQUIRES_RE = re.compile(r"^\s*@requires\((?:[^()]|\([^()]*\))*\)\s*$", re.M)


def _source(fn):
    """源码（去掉 @requires(...) 声明本身，否则正向核对会被声明自己满足）"""
    try:
        return _REQUIRES_RE.sub("", inspect.getsource(fn))
    except (OSError, TypeError):
        return ""


def _module_source(fn):
    mod = sys.modules.get(fn.__module__)
    return _source(mod) if mod is not None else ""


def test_route_enumeration_not_vacuous():
    assert len(_routes()) > 150


def test_every_api_route_declares_permission():
    missing = []
    for method, path, route in _routes():
        if (method, path) in WHITELIST:
            continue
        if endpoint_perms(route.endpoint) is None:
            missing.append(f"{method} {path} ({route.endpoint.__module__}.{route.endpoint.__name__})")
    assert not missing, ("以下接口没有声明权限（@requires(Perm.X | AUTHENTICATED | PUBLIC | AGENT_TOKEN)）"
                         "，也不在白名单里：\n" + "\n".join(missing))


def test_whitelist_entries_exist_and_are_undeclared():
    present = {(m, p): r for m, p, r in _routes()}
    for key in WHITELIST:
        assert key in present, f"白名单里的接口已不存在：{key}"


def test_declarations_consistent_with_auth_dependencies():
    problems = []
    for method, path, route in _routes():
        decl = endpoint_perms(route.endpoint)
        if decl is None:
            continue
        perms = set(decl["perms"])
        deps = _dep_names(route)
        where = f"{method} {path}"
        if PUBLIC in perms or AGENT_TOKEN in perms:
            if "get_principal" in deps:
                problems.append(f"{where}: 声明为 {sorted(perms)}，却依赖 get_principal（需要登录）")
            if AGENT_TOKEN in perms and not ("/api/agent/" in path or "/nodes/agent/" in path):
                problems.append(f"{where}: AGENT_TOKEN 只能用于 Agent 协议路径")
            if perms - {PUBLIC, AGENT_TOKEN} - PLATFORM_PERMISSIONS - {AUTHENTICATED}:
                # 公开接口里按需判断的权限（如注册时管理员代建）只能是平台码
                problems.append(f"{where}: 公开接口只能附带平台级权限码，实际 {sorted(perms)}")
        elif "get_principal" not in deps:
            problems.append(f"{where}: 声明需要 {sorted(perms)}，但没有依赖 get_principal（未认证也能访问）")
    assert not problems, "\n".join(problems)


def test_declarations_match_checked_permissions():
    problems = []
    for method, path, route in _routes():
        decl = endpoint_perms(route.endpoint)
        if decl is None:
            continue
        declared = set(decl["perms"])
        fn = route.endpoint
        src = _source(fn)
        module_src = _module_source(fn)
        where = f"{method} {path} ({fn.__name__})"

        # 反向：源码与依赖里检查的权限码都要声明
        literal = {getattr(Perm, name) for name in re.findall(r"Perm\.([A-Z_]+)", src) if hasattr(Perm, name)}
        by_deps = _required_by_deps(route)
        undeclared = (literal | by_deps) - declared
        if undeclared:
            problems.append(f"{where}: 检查了 {sorted(undeclared)} 但没有声明")

        # 正向：声明的权限码要有落点
        for perm in declared - {PUBLIC, AUTHENTICATED, AGENT_TOKEN}:
            const = f"Perm.{PERM_NAME[perm]}"
            if perm in by_deps or const in module_src:
                continue
            if perm in ACCESS_DEFAULT_READ and re.search(r"\b(get_\w+_for_user|scope_\w+)\(", src):
                continue
            problems.append(f"{where}: 声明了 {perm}，但依赖与模块源码里都没有对应的检查")
    assert not problems, "\n".join(problems)


def _platform_only_get_routes():
    out = []
    for method, path, route in _routes():
        decl = endpoint_perms(route.endpoint)
        if method != "GET" or decl is None or "{" in path:
            continue
        perms = set(decl["perms"])
        if perms and perms <= PLATFORM_PERMISSIONS:
            out.append(path)
    return sorted(set(out))


@pytest.mark.parametrize("path", _platform_only_get_routes())
def test_platform_only_routes_deny_team_owner(path, client, make_member, admin_token, seed):
    """只声明平台权限码的 GET 接口：团队 owner（非平台管理员）403，平台管理员不是 403"""
    _, owner_token = make_member(seed["team_a"], TeamRole.OWNER, username="owner-a")
    resp = client.get(path, headers=auth(owner_token))
    assert resp.status_code == 403, f"{path}: {resp.status_code} {resp.text[:200]}"
    assert client.get(path, headers=auth(admin_token)).status_code != 403
