"""
运行参数分层合并、密钥引用与日志掩码（V3 P3，docs/v3-refactor-plan.md 4.2 / 6.2）。

## 四层合并（后者覆盖前者，按 key 合并）

1. 项目：``project.default_settings`` / ``project.default_env``
2. 爬虫：``spider.default_args`` / ``spider.default_settings`` / ``spider.default_env``
3. 调度：``schedule.spider_args`` / ``schedule.settings`` / ``schedule.env``
   （读旧值时兼容 ``schedule.retry_strategy`` 里被挪用的同名 key 一个版本）
4. 单次运行：``create_run(..., spider_args=..., settings=..., env=...)``

**``None`` 规则**：任意一层中某个 key 的值为 ``None`` 表示删除该 key（墓碑），
即从合并结果中移除它，下层（更早的层）设置的同名值也不会生效；最终结果不含值为 ``None`` 的键。
空对象 ``{}`` 表示"这一层不覆盖任何东西"（不做删除）。

## 密钥引用

``env`` 的值若为字符串 ``secret:<name>``，在 Agent 领取、构造 run spec 时解析为真实值：
先找该项目的项目级启用密钥，再找团队级启用密钥（同团队、project_id 为空）；找不到或已停用则
运行规格生成失败（运行标记 failed / env_error）。真实值只存在于内存与发往 Agent 的响应中，
**不写回 run.env**（run.env 始终保存 ``secret:<name>`` 引用，便于审计与掩码）。

日志读取接口（分页 / 下载 / SSE / 旧日志接口）输出时按运行 env 中引用的密钥真实值替换为
``******``；文件里的原始日志和 offset 语义保持不变（不在写入前改写，避免字节偏移错位）。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

import json

from app.core.crypto import decrypt_text, encrypt_text
from app.models import Project, Schedule, Secret, Spider

SECRET_REF_PREFIX = "secret:"
MASK = "******"


class SecretResolutionError(ValueError):
    """env 引用的密钥不存在 / 已停用 / 无法解密"""


# ==================== 合并 ====================

def merge_maps(*layers: Optional[dict]) -> Dict[str, Any]:
    """按 key 合并多层 dict。值为 None 表示删除该 key（墓碑）。"""
    out: Dict[str, Any] = {}
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        for key, value in layer.items():
            k = str(key)
            if value is None:
                out.pop(k, None)
            else:
                out[k] = value
    return out


def schedule_effective_params(sched: Optional[Schedule]) -> Tuple[Optional[dict], Optional[dict], Optional[dict]]:
    """调度层参数 (spider_args, settings, env)：新列优先，空列时读旧 ``retry_strategy``（兼容一个版本）。"""
    if sched is None:
        return None, None, None
    legacy = sched.retry_strategy if isinstance(sched.retry_strategy, dict) else {}

    def pick(column_value, key):
        if column_value is not None:
            return column_value if isinstance(column_value, dict) else None
        value = legacy.get(key)
        return value if isinstance(value, dict) else None

    return pick(sched.spider_args, "spider_args"), pick(sched.settings, "settings"), pick(sched.env, "env")


def merge_run_params(db, *, spider_id: int, schedule_id: Optional[int] = None,
                     settings: Optional[dict] = None, spider_args: Optional[dict] = None,
                     env: Optional[dict] = None) -> Tuple[Optional[dict], Optional[dict], Optional[dict]]:
    """四层合并，返回最终 (settings, spider_args, env)。空结果返回 None。"""
    spider = db.query(Spider).filter(Spider.id == spider_id).first()
    project = None
    if spider is not None:
        project = db.query(Project).filter(Project.id == spider.project_id).first()
    sched = db.query(Schedule).filter(Schedule.id == schedule_id).first() if schedule_id else None
    sched_args, sched_settings, sched_env = schedule_effective_params(sched)

    merged_settings = merge_maps(
        project.default_settings if project is not None else None,
        spider.default_settings if spider is not None else None,
        sched_settings,
        settings,
    )
    merged_args = merge_maps(
        spider.default_args if spider is not None else None,
        sched_args,
        spider_args,
    )
    merged_env = merge_maps(
        project.default_env if project is not None else None,
        spider.default_env if spider is not None else None,
        sched_env,
        env,
    )
    return merged_settings or None, merged_args or None, merged_env or None


# ==================== 密钥引用 ====================

def is_secret_ref(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(SECRET_REF_PREFIX) and len(value) > len(SECRET_REF_PREFIX)


def secret_ref_name(value: Any) -> Optional[str]:
    if not is_secret_ref(value):
        return None
    return value[len(SECRET_REF_PREFIX):]


def find_secret(db, *, team_id: Optional[int], project_id: Optional[int], name: str,
                active_only: bool = True) -> Optional[Secret]:
    """解析密钥：项目级优先，其次团队级；默认只返回启用中的。"""
    if not name:
        return None

    def _q(project_filter):
        q = db.query(Secret).filter(Secret.team_id == team_id, project_filter,
                                    Secret.name == name)
        if active_only:
            q = q.filter(Secret.is_active == True)  # noqa: E712
        return q.first()
    if project_id is not None:
        row = _q(Secret.project_id == project_id)
        if row is not None:
            return row
    if team_id is None:
        return None
    return _q(Secret.project_id.is_(None))


def resolve_secret_value(db, *, team_id: Optional[int], project_id: Optional[int], name: str) -> str:
    row = find_secret(db, team_id=team_id, project_id=project_id, name=name)
    if row is None:
        raise SecretResolutionError(f"密钥不存在或已停用：{SECRET_REF_PREFIX}{name}")
    value = decrypt_text(row.value_enc)
    if value is None:
        raise SecretResolutionError(f"密钥无法解密：{SECRET_REF_PREFIX}{name}")
    return value


def _run_scope(run) -> Tuple[Optional[int], Optional[int]]:
    """"(team_id, project_id)：优先运行记录快照，缺失时回退爬虫 / 项目。"""
    team_id = getattr(run, "team_id", None)
    project_id = getattr(run, "project_id", None)
    spider = getattr(run, "spider", None)
    if spider is not None:
        if project_id is None:
            project_id = getattr(spider, "project_id", None)
        if team_id is None and getattr(spider, "team_id", None) is not None:
            team_id = spider.team_id
        elif team_id is None and getattr(spider, "project", None) is not None:
            team_id = spider.project.team_id
    return team_id, project_id


def resolve_run_env(db, run, env: Optional[dict] = None) -> Dict[str, str]:
    """把 env 里的 ``secret:<name>`` 引用解析为真实值（仅返回新 dict，不改 run.env）。"""
    source = run.env if env is None else env
    team_id, project_id = _run_scope(run)
    out: Dict[str, str] = {}
    for key, value in (source or {}).items():
        name = secret_ref_name(value)
        if name is not None:
            out[str(key)] = resolve_secret_value(db, team_id=team_id, project_id=project_id, name=name)
        else:
            out[str(key)] = str(value)
    return out


def snapshot_secret_values(run) -> List[str]:
    """运行上保存的密钥值快照（领取时记录；解密失败视为空）。"""
    token = getattr(run, "secret_values_enc", None)
    if not token:
        return []
    try:
        data = json.loads(decrypt_text(token) or "[]")
    except (ValueError, TypeError):
        return []
    return [str(v) for v in data if v]


def record_secret_snapshot(run, values: Iterable[str]) -> bool:
    """把本次领取解析出的密钥值并入运行的快照（加密保存）。返回是否有变化（调用方负责提交）。

    快照只增不减：同一运行多次领取（重发、分布式多个 worker）期间密钥被轮换时，新旧值都保留，
    日志里出现的任一值都能被打码。"""
    new = {str(v) for v in values if v}
    if not new:
        return False
    current = set(snapshot_secret_values(run))
    if new <= current:
        return False
    run.secret_values_enc = encrypt_text(json.dumps(sorted(current | new), ensure_ascii=False))
    return True


def secret_values_for_run(db, run) -> List[str]:
    """运行日志需要打码的密钥值：领取时的快照 + 引用密钥的当前值（停用密钥也掩码，解析失败忽略）。

    只用当前值的话，密钥轮换或删除后旧日志里的旧值会以明文显示；快照保证"运行当时用过的值"始终被打码。
    没有快照的旧运行（快照功能上线前领取的）仍按当前值打码。"""
    values: List[str] = list(snapshot_secret_values(run))
    team_id, project_id = _run_scope(run)
    for value in (getattr(run, "env", None) or {}).values():
        name = secret_ref_name(value)
        if name is None:
            continue
        row = find_secret(db, team_id=team_id, project_id=project_id, name=name, active_only=False)
        if row is None:
            continue
        plain = decrypt_text(row.value_enc)
        if plain:
            values.append(plain)
    # 长值优先，避免短值先替换破坏长值匹配
    return sorted(set(values), key=len, reverse=True)


def mask_text(text: str, values: Optional[Iterable[str]]) -> str:
    if not text or not values:
        return text
    out = text
    for value in values:
        if value:
            out = out.replace(value, MASK)
    return out


def masked_env(env: Optional[dict]) -> Optional[dict]:
    """GET /runs/{id} 等接口输出 env 时的脱敏：敏感键名与密钥引用的值都显示 ******。"""
    if not isinstance(env, dict):
        return None
    from app.core.audit import is_sensitive
    out = {}
    for k, v in env.items():
        if is_sensitive(str(k)) or is_secret_ref(v):
            out[k] = MASK
        else:
            out[k] = v
    return out
