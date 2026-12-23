"""
运行预览（3.0.x，``POST /api/v1/runs/preview``）：不创建运行，按与 ``POST /runs`` 相同的输入算出

- 四层合并后的最终参数（settings / spider_args / env，及各层来源）；
- Agent 将执行的 argv（与 build_run_spec → crawlo_command.argv_from_command 同一套逻辑，
  ``${RUN_DIR}`` / ``${AGENT_DATA_DIR}`` 等占位符原样显示，解释器显示为占位）；
- 环境变量：``secret:<名称>`` 引用原样显示，**不解析、不解密真实值**，只报告该密钥当前是否可用；
  分布式运行的 REDIS_URL 显示为集群连接引用 ``cluster:<id>``（不显示地址与密码）；
- 选中的运行环境（venv / docker、Python、crawlo 版本、镜像）。
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, Optional

from app.core.config import settings as app_settings
from app.models import Project, Server, Spider
from app.services import runtime_config
from app.services.crawlo_command import RUN_DIR_PLACEHOLDER, argv_from_command
from app.services.run_service import (
    RunCreateError, _resolve_cluster_connection, check_params, check_resources, ensure_project_not_deleted,
    normalize_target, server_visible_to_team,
)

VENV_PYTHON_PLACEHOLDER = "${VENV}/bin/python"   # venv：Agent 按运行环境准备的虚拟环境里的解释器
DOCKER_PYTHON = "python"                         # docker：官方 runner 镜像内 PATH 指向 /opt/venv/bin


def preview_run(db, spider: Spider, *, actor=None, target: Any = None, node_id: Any = None,
                settings: Optional[dict] = None, spider_args: Optional[dict] = None, env: Optional[dict] = None,
                legacy_args: Optional[str] = None, timeout_seconds: Optional[int] = None,
                resources: Optional[dict] = None, mode: Optional[str] = None, worker_count: Optional[int] = None,
                cluster_connection_id: Optional[int] = None, project_name: Optional[str] = None) -> Dict[str, Any]:
    from app.services import agent_v1, task_service
    from app.services.cluster_service import (
        CLUSTER_REDIS_REF_PREFIX, default_project_name, validate_project_name,
    )
    from app.services.run_params import find_secret, merge_run_params, secret_ref_name

    ensure_project_not_deleted(db, spider.id)
    tgt = normalize_target(target, node_id)
    run_settings, run_args, run_env = check_params(settings, spider_args, env)
    merged_settings, merged_args, merged_env = merge_run_params(
        db, spider_id=spider.id, settings=run_settings, spider_args=run_args, env=run_env)
    memory, cpus = check_resources(resources)
    project = db.get(Project, spider.project_id) if spider.project_id else None
    team_id = project.team_id if project is not None else spider.team_id

    mode_val = str(mode or "standalone").strip().lower()
    if mode_val not in ("standalone", "distributed"):
        raise RunCreateError("mode 只能是 standalone 或 distributed", 422)
    distributed = mode_val == "distributed"
    runtime = runtime_config.runtime_for_objects(project, spider)
    workers = 1
    cluster = None
    settings_dict = dict(merged_settings or {})
    if distributed:
        if tgt is not None and "node_id" in tgt:
            raise RunCreateError("分布式运行不支持旧执行器节点，请使用服务器 / 标签 / 任意目标", 400)
        if runtime.get("kind") == "docker":
            raise RunCreateError("分布式运行暂不支持 Docker 运行时，请改用 venv 或单机运行", 400)
        try:
            workers = int(worker_count or 1)
        except (TypeError, ValueError):
            raise RunCreateError("worker_count 必须是整数", 422)
        if workers < 1 or workers > 64:
            raise RunCreateError("worker_count 必须在 1..64 之间", 422)
        conn = _resolve_cluster_connection(db, cluster_connection_id, team_id, actor)
        try:
            pname = validate_project_name(project_name) if project_name else default_project_name(project, spider)
        except ValueError as e:
            raise RunCreateError(str(e), 422)
        # 与 _create_v1_run 的快照一致：REDIS_URL 只显示连接引用（Agent 领取时才解析为真实地址）
        settings_dict["PROJECT_NAME"] = pname
        settings_dict["REDIS_URL"] = f"{CLUSTER_REDIS_REF_PREFIX}{conn.id}"
        compat = (app_settings.DISTRIBUTED_SERIALIZATION_COMPAT or "").strip()
        if compat:
            settings_dict["QUEUE_SERIALIZATION_COMPAT"] = compat
        cluster = {"connection_id": conn.id, "connection_name": conn.name, "project_name": pname,
                   "namespace": f"{pname}:{spider.name}", "worker_count": workers}
    elif cluster_connection_id is not None:
        raise RunCreateError("只有分布式运行支持 cluster_connection_id", 422)

    fake_run = SimpleNamespace(
        trigger="manual", checkpoint_dir=None, project_id=spider.project_id, spider_id=spider.id,
        spider_args=merged_args, legacy_args=legacy_args or None,
    )
    command, checkpoint = agent_v1.command_for_run(fake_run, spider, spider.name, spider.entry_file,
                                                   settings_dict, distributed)
    python = DOCKER_PYTHON if runtime.get("kind") == "docker" else VENV_PYTHON_PLACEHOLDER
    argv = argv_from_command(command, python, RUN_DIR_PLACEHOLDER)  # data_dir 不给：${AGENT_DATA_DIR} 原样

    env_out: Dict[str, str] = {}
    secrets = []
    for key, value in (merged_env or {}).items():
        name = secret_ref_name(value)
        env_out[str(key)] = str(value)  # secret:<名称> 原样
        if name is not None:
            row = find_secret(db, team_id=team_id, project_id=spider.project_id, name=name)
            secrets.append({"env": str(key), "name": name, "ref": str(value),
                            "available": row is not None,
                            "scope": (None if row is None else ("project" if row.project_id else "team"))})
    timeout = task_service.resolve_timeout(timeout_seconds, spider)
    env_out.update({"CRAWLOPILOT_RUN_ID": "${RUN_ID}", "CRAWLOPILOT_RUN_ATTEMPT": "1",
                    "CRAWLOPILOT_TASK_TIMEOUT": str(int(timeout or 0))})

    target_info: Dict[str, Any] = {"target": tgt}
    if tgt and "server_id" in tgt:
        server = db.get(Server, int(tgt["server_id"]))
        if server is None or not server_visible_to_team(server, team_id):
            raise RunCreateError("服务器不存在", 404)
        target_info["server_name"] = server.name

    # 各层来源（手动运行没有调度层；合并规则见 run_params.merge_maps：值为 None 表示删除该键）
    layers = {
        "settings": {"project": (project.default_settings if project else None) or {},
                     "spider": spider.default_settings or {}, "schedule": {},
                     "run": run_settings or {}},
        "spider_args": {"spider": spider.default_args or {}, "schedule": {}, "run": run_args or {}},
        "env": {"project": (project.default_env if project else None) or {},
                "spider": spider.default_env or {}, "schedule": {}, "run": run_env or {}},
    }
    return {
        "spider_id": spider.id,
        "spider_name": spider.name,
        "mode": mode_val,
        "worker_count": workers,
        "cluster": cluster,
        **target_info,
        "merged": {"settings": merged_settings or {}, "spider_args": merged_args or {}, "env": merged_env or {}},
        "layers": layers,
        "command": command,
        "argv": argv,
        "cwd": "${CODE_DIR}/<项目目录>" if command.get("kind") == "crawlo" else "${CODE_DIR}",
        "env": env_out,
        "secrets": secrets,
        "runtime": {
            "kind": runtime.get("kind"),
            "python": runtime.get("python"),
            "crawlo_version": runtime.get("crawlo_version"),
            "extras": list(runtime.get("extras") or []),
            "image": runtime_config.runner_image(runtime) if runtime.get("kind") == "docker" else None,
            "interpreter": python,
        },
        "timeout_seconds": int(timeout or 0),
        "resources": {"memory": memory, "cpus": cpus},
        "checkpoint": checkpoint,
        "placeholders": {
            "${RUN_DIR}": "本次运行目录（Agent 替换为绝对路径）",
            "${AGENT_DATA_DIR}": "节点数据目录（检查点）",
            "${VENV}": "Agent 按运行环境准备的虚拟环境",
            "${CODE_DIR}": "解包后的代码目录",
            "${RUN_ID}": "创建后的运行 ID",
        },
    }
