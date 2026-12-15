"""V3 P4 运行环境与断点续爬：runtime 配置、能力匹配、spec、keep_checkpoint 停止与 resume。"""
import pytest

from conftest import API, auth
from app.core.config import settings
from app.core.permissions import TeamRole
from app.models import Project, Server, Spider, TaskInstance, TaskStatus
from app.services import agent_v1 as svc
from app.services import runtime_config

from test_agent_protocol_v1 import (  # noqa: F401
    Agent, _claim_run, _get, _update, agent_factory, enroll_token, make_server, queued_run,
)
from test_runs_api_p2 import coded_spider, no_legacy_dispatch  # noqa: F401

S = TaskStatus
V1 = "/api/agent/v1"


def _post(client, token, **body):
    return client.post(f"{API}/runs", json=body, headers=auth(token))


def _set_spider(db_session, spider_id, **values):
    db_session.query(Spider).filter(Spider.id == spider_id).update(values, synchronize_session=False)
    db_session.commit()


# ---------------------------------------------------------------------------
# runtime 配置校验与持久化
# ---------------------------------------------------------------------------
def test_project_spider_runtime_validation_and_persist(client, admin_token, make_project, make_spider):
    h = auth(admin_token)
    # 用 make_project（admin 在团队 A）
    p = make_project(runtime={"kind": "docker", "python": "3.11", "extras": ["render", "render"],
                              "image": "my-registry/crawlo:dev"})
    assert p["runtime"] == {"kind": "docker", "python": "3.11", "extras": ["render"],
                            "image": "my-registry/crawlo:dev"}
    sp = make_spider(project_id=p["id"], runtime={"kind": "venv", "extras": ["stealth"]},
                     checkpoint_enabled=True, checkpoint_keep_runs=3)
    assert sp["runtime"] == {"kind": "venv", "extras": ["stealth"]}
    assert sp["checkpoint_enabled"] is True and sp["checkpoint_keep_runs"] == 3
    # 默认值
    sp0 = make_spider(project_id=p["id"])
    assert sp0["checkpoint_enabled"] is False and sp0["checkpoint_keep_runs"] == 5
    assert sp0["runtime"] is None

    # 非法值
    bad = [
        {"kind": "podman"},
        {"extras": ["not-an-extra"]},
        {"python": "3.1"},
        {"unknown": 1},
        {"image": "bad image!"},
    ]
    for runtime in bad:
        r = client.post(f"{API}/projects", json={"name": "bad", "team_id": p["team_id"], "runtime": runtime},
                        headers=h)
        assert r.status_code == 422, (runtime, r.text)
        r2 = client.patch(f"{API}/spiders/{sp0['id']}", json={"runtime": runtime}, headers=h)
        assert r2.status_code == 422, (runtime, r2.text)
    # checkpoint_keep_runs 范围 / 类型
    assert client.patch(f"{API}/spiders/{sp0['id']}", json={"checkpoint_keep_runs": 0},
                        headers=h).status_code == 422
    assert client.patch(f"{API}/spiders/{sp0['id']}", json={"checkpoint_enabled": False,
                                                           "checkpoint_keep_runs": 8},
                        headers=h).json()["checkpoint_keep_runs"] == 8

    # 项目 runtime 可清除
    cleared = client.patch(f"{API}/projects/{p['id']}", json={"runtime": None}, headers=h)
    assert cleared.status_code == 200 and cleared.json()["runtime"] is None


def test_crawlo_version_platform_pin_and_allowed_override(client, admin_token, make_project,
                                                          make_spider, monkeypatch):
    monkeypatch.setattr(settings, "CRAWLO_DEFAULT_VERSION", "1.8.0")
    monkeypatch.setattr(settings, "CRAWLO_ALLOWED_VERSIONS", "1.8.0,1.8.1")
    default = runtime_config.resolve_runtime(None, None)
    assert default["crawlo_version"] == "1.8.0"

    p = make_project(runtime={"kind": "venv", "crawlo_version": "1.8.1"})
    assert p["runtime"]["crawlo_version"] == "1.8.1"
    sp = make_spider(project_id=p["id"], runtime={"kind": "venv", "crawlo_version": "1.8.0"})
    assert runtime_config.resolve_runtime(p["runtime"], sp["runtime"])["crawlo_version"] == "1.8.0"

    # 不在允许列表 → 422
    r = client.post(f"{API}/projects", json={"name": "badver", "team_id": p["team_id"],
                                             "runtime": {"kind": "venv", "crawlo_version": "1.7.3"}},
                    headers=auth(admin_token))
    assert r.status_code == 422 and "允许" in r.text
    # 允许列表为空 → 不允许覆盖
    monkeypatch.setattr(settings, "CRAWLO_ALLOWED_VERSIONS", "")
    r = client.post(f"{API}/projects", json={"name": "noallow", "team_id": p["team_id"],
                                             "runtime": {"kind": "venv", "crawlo_version": "1.8.0"}},
                    headers=auth(admin_token))
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# required_runtime / capability_ok / build_run_spec
# ---------------------------------------------------------------------------
def test_required_runtime_and_capability_ok(client, admin_token, make_project, make_spider,
                                            db_session, monkeypatch):
    p = make_project(runtime={"kind": "venv", "python": "3.12"})
    sp = make_spider(project_id=p["id"], runtime={"kind": "docker", "python": "3.11", "extras": ["render"]})
    project = db_session.get(Project, p["id"])
    spider = db_session.get(Spider, sp["id"])
    run = TaskInstance(team_id=p["team_id"], project_id=p["id"], spider_id=sp["id"], spider_name=sp["name"],
                       status=S.PENDING)
    db_session.add(run)
    db_session.commit()
    assert svc.required_runtime(run) == "docker"

    venv_srv = Server(name="venv-only", host="h1", capabilities={"runtimes": ["venv"], "pythons": ["3.11"]})
    docker_srv = Server(name="docker-srv", host="h2",
                        capabilities={"runtimes": ["venv", "docker"], "pythons": ["3.11"]})
    assert svc.capability_ok(venv_srv, run) is False
    assert svc.capability_ok(docker_srv, run) is True  # docker 不要求 pythons 含 python
    # 爬虫级覆盖项目级
    spider.runtime = {"kind": "venv", "python": "3.12"}
    db_session.commit()
    db_session.refresh(run)
    assert svc.required_runtime(run) == "venv"
    assert svc.capability_ok(venv_srv, run) is False  # pythons 缺 3.12
    venv_srv.capabilities = {"runtimes": ["venv"], "pythons": ["3.11", "3.12"]}
    assert svc.capability_ok(venv_srv, run) is True
    # 项目级 python 3.12 未覆盖时也生效
    spider.runtime = None
    spider.project.runtime = {"kind": "venv", "python": "3.12"}
    db_session.commit()
    db_session.refresh(run)
    assert svc.capability_ok(venv_srv, run) is True
    venv_srv.capabilities = {"runtimes": ["venv"], "pythons": ["3.11"]}
    assert svc.capability_ok(venv_srv, run) is False


def test_claim_requires_matching_runtime(client, admin_token, agent_factory, coded_spider,
                                         no_legacy_dispatch):
    agent = agent_factory()
    spider = coded_spider(runtime={"kind": "docker", "python": "3.11", "extras": ["render"]})
    resp = _post(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id})
    assert resp.status_code == 201, resp.text
    rid = resp.json()["id"]
    assert resp.json()["runtime"]["kind"] == "docker" and resp.json()["runtime"]["extras"] == ["render"]
    assert agent.claim().json()["run"] is None  # 该服务器只上报 venv
    _update(Server, agent.server_id, capabilities={"runtimes": ["venv", "docker"], "pythons": []})
    spec = agent.claim().json()["run"]
    assert spec and spec["run_id"] == rid
    assert spec["runtime"]["kind"] == "docker"
    assert spec["runtime"]["python"] == "3.11"
    assert spec["runtime"]["extras"] == ["render"]
    assert spec["runtime"]["image"] is None and "requirements_digest" in spec["runtime"]


def test_build_spec_runtime_extras_crawlo_and_checkpoint(client, admin_token, agent_factory,
                                                          coded_spider, no_legacy_dispatch, monkeypatch):
    monkeypatch.setattr(settings, "CRAWLO_DEFAULT_VERSION", "1.8.0")
    agent = agent_factory()
    _update(Server, agent.server_id, capabilities={"runtimes": ["venv", "docker"], "pythons": ["3.11", "3.12"]})
    spider = coded_spider(runtime={"kind": "venv", "python": "3.12", "extras": ["render", "stealth"],
                                   "crawlo_version": None},
                          checkpoint_enabled=True, checkpoint_keep_runs=4)
    # 允许列表为空 → 爬虫 runtime 里不能有覆盖；去掉字段后由平台默认钉住
    spider = coded_spider(runtime={"kind": "venv", "python": "3.12", "extras": ["render", "stealth"]},
                          checkpoint_enabled=True, checkpoint_keep_runs=4)
    resp = _post(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                 settings={"LOG_LEVEL": "DEBUG"})
    assert resp.status_code == 201, resp.text
    rid = resp.json()["id"]
    assert resp.json()["crawlo_version"] == "1.8.0"
    assert resp.json()["checkpoint_dir"] == f"checkpoints/{spider['project_id']}/{spider['id']}"
    assert resp.json()["has_checkpoint"] is False
    spec = agent.claim().json()["run"]
    assert spec["runtime"]["kind"] == "venv" and spec["runtime"]["python"] == "3.12"
    assert spec["runtime"]["extras"] == ["render", "stealth"]
    assert spec["runtime"]["crawlo_version"] == "1.8.0"
    assert spec["runtime"]["image"] is None
    cmd = spec["command"]
    assert cmd["fresh"] is True
    assert cmd["settings"]["CHECKPOINT_ENABLED"] == "True"
    assert cmd["settings"]["CHECKPOINT_SAVE_ON_SIGNAL"] == "True"
    assert cmd["settings"]["CHECKPOINT_DIR"] == \
        f"${{AGENT_DATA_DIR}}/checkpoints/{spider['project_id']}/{spider['id']}"
    assert cmd["settings"]["LOG_LEVEL"] == "DEBUG"
    assert spec["checkpoint"] == {"enabled": True,
                                  "dir": f"checkpoints/{spider['project_id']}/{spider['id']}",
                                  "keep_runs": 4}
    assert spec["limits"]["pids_limit"] >= 1
    assert agent.event(rid, "accepted").status_code == 200

    # 未开启断点：不注入 CHECKPOINT_*；--fresh 仍为 true
    spider2 = coded_spider()
    rid2 = _post(client, admin_token, spider_id=spider2["id"],
                 target={"server_id": agent.server_id}).json()["id"]
    spec2 = agent.claim().json()["run"]
    assert spec2["run_id"] == rid2
    assert "CHECKPOINT_ENABLED" not in spec2["command"]["settings"]
    assert "checkpoint" not in spec2
    assert spec2["command"]["fresh"] is True
    assert spec2["runtime"]["extras"] == []


def test_distributed_rejects_docker_and_checkpoint(client, admin_token, coded_spider, monkeypatch):
    # 建集群连接（复用分布式接口；连接地址会被校验）
    resp = client.post(f"{API}/cluster-connections", json={
        "name": "c1", "redis_url": "redis://:secret@127.0.0.1:6379/0"}, headers=auth(admin_token))
    assert resp.status_code == 201, resp.text
    cid = resp.json()["id"]
    docker_spider = coded_spider(runtime={"kind": "docker"})
    r = _post(client, admin_token, spider_id=docker_spider["id"], target={"any": True},
              mode="distributed", worker_count=1, cluster_connection_id=cid)
    assert r.status_code == 400 and "Docker" in r.text
    ckpt_spider = coded_spider(checkpoint_enabled=True)
    r = _post(client, admin_token, spider_id=ckpt_spider["id"], target={"any": True},
              mode="distributed", worker_count=1, cluster_connection_id=cid)
    assert r.status_code == 400 and "断点续爬" in r.text


# ---------------------------------------------------------------------------
# 停止并保留断点 / has_checkpoint / resume
# ---------------------------------------------------------------------------
def _running_checkpoint_run(client, admin_token, agent, coded_spider, **spider_fields):
    spider = coded_spider(checkpoint_enabled=True, checkpoint_keep_runs=5, **spider_fields)
    resp = _post(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                 settings={"LOG_LEVEL": "INFO"}, spider_args={"d": "2026-12-01"},
                 env={"FOO": "bar"}, timeout_seconds=120, resources={"memory": "256m", "cpus": 1})
    assert resp.status_code == 201, resp.text
    rid = resp.json()["id"]
    spec = agent.claim().json()["run"]
    assert spec["run_id"] == rid
    assert agent.event(rid, "accepted").status_code == 200
    assert agent.event(rid, "preparing", {"stage": "env"}).status_code == 200
    assert agent.event(rid, "started", {"pid": 4242}).status_code == 200
    return spider, rid, spec


def test_stop_keep_checkpoint_sigint_and_has_checkpoint(client, admin_token, agent_factory,
                                                         coded_spider, no_legacy_dispatch, seed):
    agent = agent_factory()
    spider, rid, spec = _running_checkpoint_run(client, admin_token, agent, coded_spider)
    ckpt_dir = spec["checkpoint"]["dir"]

    # 运行中停止并保留断点
    r = client.post(f"{API}/runs/{rid}/stop?keep_checkpoint=true", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "stopping" and body.get("keep_checkpoint") is True
    run = _get(TaskInstance, rid)
    assert run.status == S.STOPPING and run.desired_state == "stop_checkpoint"
    assert run.desired_state_at is not None
    # 心跳指令：stop + checkpoint=true + signal=SIGINT（旧 Agent 忽略新字段仍可工作）
    hb = agent.heartbeat().json()
    stop_cmd = [c for c in hb["commands"] if c["type"] == "stop"]
    assert len(stop_cmd) == 1
    cmd = stop_cmd[0]
    assert cmd["run_id"] == rid and cmd["checkpoint"] is True and cmd["signal"] == "SIGINT"
    assert cmd["grace_s"] >= 5
    assert cmd["id"].startswith(f"stop:{rid}:1:")

    # 结束事件：stopped + reason=shutdown + Agent 检测到检查点有更新
    fin = agent.event(rid, "finished", {
        "exit_code": 0, "stopped": True, "has_checkpoint": True, "reason": "shutdown",
        "stats": {"spider": "s", "timestamp": 1, "stats": {"reason": "shutdown"}},
    })
    assert fin.status_code == 200, fin.text
    run = _get(TaskInstance, rid)
    assert run.status == S.CANCELLED and run.has_checkpoint is True
    assert run.finish_reason == "shutdown"
    detail = client.get(f"{API}/runs/{rid}", headers=auth(admin_token)).json()
    assert detail["has_checkpoint"] is True and detail["checkpoint_dir"] == ckpt_dir
    assert detail["runtime"]["kind"] == "venv"
    listed = client.get(f"{API}/runs", params={"spider_id": spider["id"]}, headers=auth(admin_token)).json()
    item = [x for x in listed["items"] if x["id"] == rid][0]
    assert item["has_checkpoint"] is True and item["runtime"]["kind"] == "venv"
    assert "checkpoint_enabled" in item and item["checkpoint_enabled"] is True


def test_normal_stop_does_not_mark_checkpoint(client, admin_token, agent_factory, coded_spider,
                                              no_legacy_dispatch):
    agent = agent_factory()
    spider, rid, spec = _running_checkpoint_run(client, admin_token, agent, coded_spider)
    r = client.post(f"{API}/runs/{rid}/stop", headers=auth(admin_token))
    assert r.status_code == 200 and r.json()["status"] == "stopping"
    run = _get(TaskInstance, rid)
    assert run.desired_state == "stop"
    hb = agent.heartbeat().json()
    cmd = [c for c in hb["commands"] if c["type"] == "stop"][0]
    assert cmd["checkpoint"] is False and "signal" not in cmd
    # 即使 Agent 上报 has_checkpoint，非 stop_checkpoint 不置位
    assert agent.event(rid, "finished", {"exit_code": 0, "stopped": True, "has_checkpoint": True,
                                        "reason": "shutdown"}).status_code == 200
    run = _get(TaskInstance, rid)
    assert run.status == S.CANCELLED and run.has_checkpoint is False


def test_stop_keep_checkpoint_via_body(client, admin_token, agent_factory, coded_spider,
                                      no_legacy_dispatch):
    agent = agent_factory()
    spider, rid, _ = _running_checkpoint_run(client, admin_token, agent, coded_spider)
    r = client.post(f"{API}/runs/{rid}/stop", json={"keep_checkpoint": True}, headers=auth(admin_token))
    assert r.status_code == 200, r.text
    run = _get(TaskInstance, rid)
    assert run.status == S.STOPPING and run.desired_state == "stop_checkpoint"


def test_stop_keep_checkpoint_validation(client, admin_token, agent_factory, coded_spider,
                                         no_legacy_dispatch):
    agent = agent_factory()
    spider, rid, _ = _running_checkpoint_run(client, admin_token, agent, coded_spider)
    # 旧 stop 兼容（不带参数）
    assert client.post(f"{API}/execution/tasks/{rid}/stop", headers=auth(admin_token)).status_code == 200
    # 新 run 未开断点
    spider2 = coded_spider(checkpoint_enabled=False)
    rid2 = _post(client, admin_token, spider_id=spider2["id"],
                 target={"server_id": agent.server_id}).json()["id"]
    r = client.post(f"{API}/runs/{rid2}/stop?keep_checkpoint=true", headers=auth(admin_token))
    assert r.status_code == 400 and "断点" in r.text
    # 排队中保留断点 → 400
    spider3 = coded_spider(checkpoint_enabled=True)
    rid3 = _post(client, admin_token, spider_id=spider3["id"],
                 target={"server_id": agent.server_id}).json()["id"]
    r = client.post(f"{API}/runs/{rid3}/stop?keep_checkpoint=true", headers=auth(admin_token))
    assert r.status_code == 400


def test_resume_requires_checkpoint_online_and_creates_same_server_revision(client, admin_token,
                                                                            agent_factory, coded_spider,
                                                                            no_legacy_dispatch, seed):
    agent = agent_factory()
    spider, rid, spec = _running_checkpoint_run(client, admin_token, agent, coded_spider)
    # 原运行未结束 → 400
    assert client.post(f"{API}/runs/{rid}/resume", headers=auth(admin_token)).status_code == 400
    # 未标记 has_checkpoint → 400
    assert client.post(f"{API}/runs/{rid}/stop", headers=auth(admin_token)).status_code == 200
    assert agent.event(rid, "finished", {"exit_code": 0, "stopped": True, "reason": "shutdown"}).status_code == 200
    r = client.post(f"{API}/runs/{rid}/resume", headers=auth(admin_token))
    assert r.status_code == 400 and "检查点" in r.text

    # 再造一次并正确标记 has_checkpoint
    spider2, rid2, spec2 = _running_checkpoint_run(client, admin_token, agent, coded_spider)
    assert client.post(f"{API}/runs/{rid2}/stop?keep_checkpoint=true",
                       headers=auth(admin_token)).status_code == 200
    assert agent.event(rid2, "finished", {"exit_code": 0, "stopped": True, "has_checkpoint": True,
                                         "reason": "shutdown"}).status_code == 200
    original = _get(TaskInstance, rid2)
    assert original.has_checkpoint is True

    # 服务器离线 → 409
    _update(Server, agent.server_id, agent_state="offline")
    r = client.post(f"{API}/runs/{rid2}/resume", headers=auth(admin_token))
    assert r.status_code == 409 and "在线" in r.text
    agent.hello()
    _update(Server, agent.server_id, agent_state="online")

    resp = client.post(f"{API}/runs/{rid2}/resume", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    new = resp.json()
    assert new["trigger"] == "resume" and new["resume_from_run_id"] == rid2
    assert new["server_id"] == original.server_id
    assert new["revision_id"] == original.revision_id
    assert new["checkpoint_dir"] == original.checkpoint_dir
    assert new["settings"] == original.settings and new["spider_args"] == original.spider_args
    assert new["env"] == original.env
    assert new["timeout_seconds"] == original.timeout_seconds
    assert new["memory_limit"] == original.memory_limit and new["cpu_limit"] == original.cpu_limit
    assert new["status"] == "pending"

    # 新运行领取：不带 --fresh，同一检查点目录与 CHECKPOINT 设置
    new_id = new["id"]
    claimed = agent.claim().json()["run"]
    assert claimed["run_id"] == new_id
    assert claimed["command"]["fresh"] is False
    assert claimed["command"]["settings"]["CHECKPOINT_ENABLED"] == "True"
    assert claimed["command"]["settings"]["CHECKPOINT_DIR"] == \
        f"${{AGENT_DATA_DIR}}/{original.checkpoint_dir}"
    assert claimed["checkpoint"]["dir"] == original.checkpoint_dir


def test_stop_resume_permissions(client, admin_token, user_token, user2_token, make_member,
                                 agent_factory, coded_spider, no_legacy_dispatch, seed):
    agent = agent_factory()
    spider, rid, _ = _running_checkpoint_run(client, admin_token, agent, coded_spider)
    # 跨团队不可见 → 404
    assert client.post(f"{API}/runs/{rid}/stop?keep_checkpoint=true",
                       headers=auth(user2_token)).status_code == 404
    assert client.post(f"{API}/runs/{rid}/resume", headers=auth(user2_token)).status_code == 404
    # viewer 无 task:run → 403
    _, viewer_token = make_member(seed["team_a"], TeamRole.VIEWER)
    assert client.post(f"{API}/runs/{rid}/stop?keep_checkpoint=true",
                       headers=auth(viewer_token)).status_code == 403
    assert client.post(f"{API}/runs/{rid}/resume", headers=auth(viewer_token)).status_code == 403
    # 团队 maintainer 有 task:run → 200
    assert client.post(f"{API}/runs/{rid}/stop?keep_checkpoint=true",
                       headers=auth(user_token)).status_code == 200
