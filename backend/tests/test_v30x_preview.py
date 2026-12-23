"""3.0.x 运行预览 POST /api/v1/runs/preview：参数四层合并、argv 与 Agent 领取时一致、密钥不解析、
分布式 argv 带 --mode distributed 且不泄露 Redis 地址、权限同运行（task:run）、不创建运行。"""
from conftest import API, auth
from app.core.database import SessionLocal
from app.models import TaskInstance
from app.services.crawlo_command import RUN_DIR_PLACEHOLDER, argv_from_command

from test_agent_protocol_v1 import agent_factory, enroll_token, make_server  # noqa: F401
from test_p4_distributed import REDIS_SECRET, _conn  # noqa: F401
from test_runs_api_p2 import coded_spider, no_legacy_dispatch  # noqa: F401


def _preview(client, token, **body):
    return client.post(f"{API}/runs/preview", json=body, headers=auth(token))


def _count_runs():
    with SessionLocal() as db:
        return db.query(TaskInstance).count()


def test_preview_merges_layers_and_matches_claim_argv(client, admin_token, agent_factory, coded_spider,
                                                      make_project, no_legacy_dispatch, seed):
    agent = agent_factory()
    project = make_project(team_id=seed["team_a"])
    assert client.patch(f"{API}/projects/{project['id']}", json={
        "default_settings": {"A": "proj", "B": "proj", "DEL": "proj"}, "default_env": {"P": "proj", "X": "proj"},
    }, headers=auth(admin_token)).status_code == 200
    spider = coded_spider(project_id=project["id"], token=admin_token)
    assert client.patch(f"{API}/spiders/{spider['id']}", json={
        "default_args": {"arg": "spider"}, "default_settings": {"B": "spider", "DEL": None},
        "default_env": {"X": "spider"}, "timeout_seconds": 90,
    }, headers=auth(admin_token)).status_code == 200
    body = dict(spider_id=spider["id"], target={"server_id": agent.server_id},
                settings={"A": "run", "LOG_LEVEL": "DEBUG"}, spider_args={"date": "2026-12-01"},
                env={"FOO": "bar"})
    before = _count_runs()
    r = _preview(client, admin_token, **body)
    assert r.status_code == 200, r.text
    p = r.json()
    assert _count_runs() == before  # 不创建运行
    assert p["merged"]["settings"] == {"A": "run", "B": "spider", "LOG_LEVEL": "DEBUG"}
    assert p["merged"]["spider_args"] == {"arg": "spider", "date": "2026-12-01"}
    assert p["merged"]["env"] == {"P": "proj", "X": "spider", "FOO": "bar"}
    assert p["layers"]["settings"]["project"]["DEL"] == "proj" and p["layers"]["settings"]["run"]["A"] == "run"
    assert p["timeout_seconds"] == 90 and p["env"]["CRAWLOPILOT_TASK_TIMEOUT"] == "90"
    assert p["server_name"] and p["mode"] == "standalone"
    assert p["runtime"]["kind"] == "venv" and p["runtime"]["interpreter"] == "${VENV}/bin/python"
    argv = p["argv"]
    assert argv[:5] == ["${VENV}/bin/python", "-m", "crawlo.cli", "run", spider["name"]] and "--fresh" in argv
    assert f"STATS_RECORD_DIR={RUN_DIR_PLACEHOLDER}/stats" in argv  # 占位符原样
    assert "--mode" not in argv and "A=run" in argv and "date=2026-12-01" in argv

    # 与 Agent 领取时实际下发的 command 一致
    created = client.post(f"{API}/runs", json=body, headers=auth(admin_token))
    assert created.status_code == 201, created.text
    spec = agent.claim().json()["run"]
    assert spec["command"] == p["command"]
    assert argv_from_command(spec["command"], "${VENV}/bin/python", RUN_DIR_PLACEHOLDER) == argv


def test_preview_secret_refs_not_resolved(client, admin_token, coded_spider, no_legacy_dispatch, seed):
    spider = coded_spider()
    assert client.post(f"{API}/secrets", json={"team_id": seed["team_a"], "name": "API_KEY",
                                               "value": "super-secret-value"},
                       headers=auth(admin_token)).status_code == 201
    r = _preview(client, admin_token, spider_id=spider["id"], target={"any": True},
                 env={"TOKEN": "secret:API_KEY", "MISSING": "secret:NOPE"})
    assert r.status_code == 200, r.text
    assert "super-secret-value" not in r.text
    p = r.json()
    assert p["env"]["TOKEN"] == "secret:API_KEY" and p["env"]["MISSING"] == "secret:NOPE"
    by = {s["env"]: s for s in p["secrets"]}
    assert by["TOKEN"]["available"] is True and by["TOKEN"]["scope"] == "team"
    assert by["MISSING"]["available"] is False


def test_preview_distributed_argv_and_no_redis_leak(client, admin_token, coded_spider, no_legacy_dispatch, seed):
    conn = _conn(client, admin_token, team_id=seed["team_a"]).json()
    spider = coded_spider()
    r = _preview(client, admin_token, spider_id=spider["id"], target={"any": True}, mode="distributed",
                 worker_count=3)
    assert r.status_code == 200, r.text
    assert REDIS_SECRET not in r.text and "10.0.0.5" not in r.text
    p = r.json()
    argv = p["argv"]
    i = argv.index("--mode")
    assert argv[i + 1] == "distributed"
    assert f"REDIS_URL=cluster:{conn['id']}" in argv
    assert any(a.startswith("PROJECT_NAME=") for a in argv)
    assert p["cluster"]["worker_count"] == 3 and p["cluster"]["connection_name"] == conn["name"]
    assert p["worker_count"] == 3


def test_preview_validation_and_permission(client, admin_token, user2_token, coded_spider, no_legacy_dispatch):
    spider = coded_spider()
    assert _preview(client, admin_token, spider_id=spider["id"], target={"any": True},
                    mode="bogus").status_code == 422
    assert _preview(client, admin_token, spider_id=spider["id"], target={"any": True},
                    settings={"bad key": 1}).status_code == 422
    # 其他团队的用户看不到该爬虫
    assert _preview(client, user2_token, spider_id=spider["id"], target={"any": True}).status_code in (403, 404)
