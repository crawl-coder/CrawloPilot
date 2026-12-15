"""
运行环境配置（V3 P4，计划 5.4 / 5.7）

- ``runtime`` JSON 出现在项目（默认值）与爬虫（覆盖项目）上：
  ``{"kind": "venv"|"docker", "python": "3.11", "extras": ["render"], "image": null,
     "crawlo_version": null}``；
- ``crawlo_version`` 由平台统一钉住（``CRAWLO_DEFAULT_VERSION``），项目 / 爬虫只能在
  ``CRAWLO_ALLOWED_VERSIONS`` 允许列表内覆盖；
- ``image`` 是高级选项：项目自带 Dockerfile 或指定现成镜像，P4 仅保存与展示，不参与运行
  （官方 runner + 依赖层镜像由 Agent 构建）；
- 检查点目录按项目 + 爬虫固定：``checkpoints/<project_id>/<spider_id>``（节点 data_dir 下），
  不放运行工作目录（运行目录会被回收）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from app.core.config import settings

# Crawlo setup.cfg [options.extras_require] 的已知 extras（含元 extras db-all / all）
KNOWN_EXTRAS = frozenset({
    "cli", "dates", "database", "sqlite", "postgresql", "clickhouse", "elasticsearch",
    "hbase", "bloom", "render", "stealth", "mcp", "monitoring", "db-all", "all",
})
BROWSER_EXTRAS = frozenset({"render", "stealth"})
RUNTIME_KINDS = ("venv", "docker")
_RUNTIME_KEYS = frozenset({"kind", "python", "extras", "image", "crawlo_version"})
_PYTHON_RE = re.compile(r"^3\.(?:1[0-9]|[2-9][0-9])$")
_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@\-]{0,255}$")
_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+!\-]{0,31}$")

# settings 值里的占位符：由 Agent 替换为节点 data_dir（检查点目录在节点上固定）
AGENT_DATA_DIR_PLACEHOLDER = "${AGENT_DATA_DIR}"


class RuntimeConfigError(ValueError):
    """运行环境配置不合法（路由层转 422）"""


def allowed_crawlo_versions() -> List[str]:
    return [x.strip() for x in (settings.CRAWLO_ALLOWED_VERSIONS or "").split(",") if x.strip()]


def default_crawlo_version() -> Optional[str]:
    value = (settings.CRAWLO_DEFAULT_VERSION or "").strip()
    return value or None


def default_docker_python() -> str:
    value = (settings.CRAWLO_DEFAULT_PYTHON or "3.12").strip()
    return value if _PYTHON_RE.match(value) else "3.12"


def normalize_extras(value: Any) -> List[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise RuntimeConfigError("runtime.extras 必须是数组")
    out: List[str] = []
    for item in value:
        if not isinstance(item, str):
            raise RuntimeConfigError("runtime.extras 的每一项必须是字符串")
        name = item.strip()
        if name not in KNOWN_EXTRAS:
            raise RuntimeConfigError(
                f"未知的 extras：{name!r}（已知：{', '.join(sorted(KNOWN_EXTRAS))}）")
        if name not in out:
            out.append(name)
    return out


def normalize_runtime(value: Any) -> Optional[Dict[str, Any]]:
    """校验并规范化 runtime JSON；None 原样返回。不合法抛 RuntimeConfigError。"""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise RuntimeConfigError("runtime 必须是对象")
    unknown = sorted(set(str(k) for k in value) - _RUNTIME_KEYS)
    if unknown:
        raise RuntimeConfigError(f"runtime 不支持的字段：{', '.join(unknown)}")
    kind = str(value.get("kind") or "venv").strip().lower()
    if kind not in RUNTIME_KINDS:
        raise RuntimeConfigError(f"runtime.kind 只能是 venv 或 docker，收到 {kind!r}")
    out: Dict[str, Any] = {"kind": kind}
    py = value.get("python")
    if py not in (None, ""):
        if not isinstance(py, str) or not _PYTHON_RE.match(py.strip()):
            raise RuntimeConfigError("runtime.python 格式应为 3.11（主.次版本）")
        out["python"] = py.strip()
    extras = normalize_extras(value.get("extras"))
    if extras:
        out["extras"] = extras
    image = value.get("image")
    if image not in (None, ""):
        if not isinstance(image, str) or not _IMAGE_RE.match(image.strip()):
            raise RuntimeConfigError("runtime.image 不是合法的镜像名 / Dockerfile 标识")
        out["image"] = image.strip()
    cv = value.get("crawlo_version")
    if cv not in (None, ""):
        cv = str(cv).strip()
        if not _VERSION_RE.match(cv):
            raise RuntimeConfigError("runtime.crawlo_version 格式不合法")
        allowed = allowed_crawlo_versions()
        if not allowed:
            raise RuntimeConfigError("平台未开放 crawlo 版本覆盖（CRAWLO_ALLOWED_VERSIONS 为空）")
        if cv not in allowed:
            raise RuntimeConfigError(
                f"crawlo 版本 {cv} 不在平台允许列表内（{', '.join(sorted(allowed))}）")
        out["crawlo_version"] = cv
    return out


def resolve_runtime(project_runtime: Any, spider_runtime: Any) -> Dict[str, Any]:
    """爬虫级覆盖项目级（按字段覆盖，extras 整体覆盖），并补全平台 crawlo 版本与默认值。"""
    merged: Dict[str, Any] = {}
    for src in (project_runtime, spider_runtime):
        if not isinstance(src, dict):
            continue
        for key in ("kind", "python", "extras", "image", "crawlo_version"):
            val = src.get(key)
            if val not in (None, "", []):
                merged[key] = val
    kind = merged.get("kind") or "venv"
    if kind not in RUNTIME_KINDS:
        kind = "venv"
    python = merged.get("python")
    if kind == "docker" and not python:
        python = default_docker_python()
    extras = normalize_extras(merged.get("extras"))
    crawlo_version = merged.get("crawlo_version") or default_crawlo_version() or None
    return {
        "kind": kind,
        "python": python,
        "extras": extras,
        "image": merged.get("image"),
        "crawlo_version": crawlo_version,
    }


def runtime_for_run(run) -> Dict[str, Any]:
    """按运行对应的爬虫 / 项目解析生效 runtime（读取关系，必要时由会话懒加载）"""
    try:
        spider = getattr(run, "spider", None)
        project = getattr(spider, "project", None) if spider is not None else None
    except Exception:  # pragma: no cover - 脱离会话的旧对象
        spider = project = None
    return resolve_runtime(getattr(project, "runtime", None), getattr(spider, "runtime", None))


def runtime_for_objects(project, spider) -> Dict[str, Any]:
    return resolve_runtime(getattr(project, "runtime", None), getattr(spider, "runtime", None))


def browser_required(extras: Iterable[Any]) -> bool:
    return bool(set(extras or ()) & BROWSER_EXTRAS)


def crawlo_version_for(project_runtime: Any, spider_runtime: Any) -> Optional[str]:
    return resolve_runtime(project_runtime, spider_runtime).get("crawlo_version")


def checkpoint_dir_key(project_id: Any, spider_id: Any) -> str:
    """节点 data_dir 下的固定检查点目录标识（相对路径）"""
    return f"checkpoints/{int(project_id)}/{int(spider_id)}"


def checkpoint_dir_setting(rel_dir: str) -> str:
    """写入 Crawlo CHECKPOINT_DIR 的值（Agent 按节点 / 容器替换占位符）"""
    return f"{AGENT_DATA_DIR_PLACEHOLDER}/{rel_dir.strip('/')}"


def runner_image(runtime: Dict[str, Any]) -> str:
    """官方 runner 镜像：<prefix>:<crawlo版本>-py<python小版本>[-browser]"""
    prefix = (settings.DOCKER_RUNNER_IMAGE_PREFIX or "crawlopilot/runner").rstrip("/")
    version = str(runtime.get("crawlo_version") or "latest")
    version = re.sub(r"[^A-Za-z0-9_.-]", "-", version)
    python = str(runtime.get("python") or default_docker_python())
    minor = ".".join(python.split(".")[:2])
    suffix = "-browser" if browser_required(runtime.get("extras") or []) else ""
    return f"{prefix}:{version}-py{minor}{suffix}"


def env_image(env_key: str) -> str:
    prefix = (settings.DOCKER_ENV_IMAGE_PREFIX or "crawlopilot/env").rstrip("/")
    return f"{prefix}:{env_key}"
