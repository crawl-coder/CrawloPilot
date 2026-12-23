"""V3 P3：运行参数四层合并与 None 删除、密钥 CRUD 与权限、密钥引用解析、日志掩码、Git 凭据作用域与主机校验。"""
import gzip
import json

import pytest

from conftest import API, auth
from app.core.crypto import decrypt_text
from app.core.permissions import TeamRole
from app.models import GitCredential, Schedule, ScheduleType, Secret, Spider, TaskInstance, TaskStatus
from app.services.credential_service import CredentialError, resolve_spider_git_credentials
from app.services.run_params import merge_maps, merge_run_params, resolve_run_env

from test_agent_protocol_v1 import (  # noqa: F401  Agent 契约测试的 fixtures/helpers
    _claim_run, _get, _update, agent_factory, enroll_token, make_server,
)

S = TaskStatus


@pytest.fixture
def no_legacy_dispatch(monkeypatch):
    from app.services import task_service

    def boom(*a, **k):
        raise AssertionError("不应派发到旧执行器")
    for name in ("_dispatch_local", "_dispatch_ssh", "_dispatch_docker"):
        monkeypatch.setattr(task_service, name, boom)


@pytest.fixture
def coded_spider(make_spider, upload_dir):
    def _make(project_id=None, token=None, **fields):
        spider = make_spider(project_id=project_id, token=token, max_concurrent=0, **fields)
        code = upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}" / "proj"
        code.mkdir(parents=True, exist_ok=True)
        (code / "crawlo.cfg").write_text("[settings]\ndefault = proj.settings\n")
        (code / "spiders.py").write_text("print('hi')\n")
        return spider
    return _make


def _post_run(client, token, **body):
    return client.post(f"{API}/runs", json=body, headers=auth(token))


# ---------------------------------------------------------------------------
# 1. 四层合并与 None 删除
# ---------------------------------------------------------------------------
def test_merge_maps_none_deletes_key():
    assert merge_maps({"a": 1, "b": 2}, {"a": None, "c": 3}, None) == {"b": 2, "c": 3}
    assert merge_maps({"a": 1}, {"a": None}) == {}


def test_four_layer_merge_priority(client, admin_token, agent_factory, coded_spider, make_project,
                                   no_legacy_dispatch, seed):
    agent = agent_factory()
    project = make_project(team_id=seed["team_a"])
    # 项目层
    resp = client.patch(f"{API}/projects/{project['id']}", json={
        "default_settings": {"A": "proj", "B": "proj", "DEL": "proj"},
        "default_env": {"P": "proj", "X": "proj"},
    }, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["default_settings"]["A"] == "proj"

    # 爬虫层
    spider = coded_spider(project_id=project["id"], token=admin_token)
    resp = client.patch(f"{API}/spiders/{spider['id']}", json={
        "default_args": {"arg": "spider", "common": "spider"},
        "default_settings": {"B": "spider", "C": "spider", "DEL": None},
        "default_env": {"X": "spider", "S": "spider"},
        "timeout_seconds": 90,
    }, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["default_settings"] == {"B": "spider", "C": "spider", "DEL": None}
    assert body["default_env"] == {"X": "spider", "S": "spider"}
    assert body["default_args"] == {"arg": "spider", "common": "spider"}
    assert body["timeout_seconds"] == 90

    # 调度层（新列）
    sresp = client.post(f"{API}/schedules", json={
        "spider_id": spider["id"], "schedule_type": "interval", "interval_seconds": 3600,
        "target": {"server_id": agent.server_id}, "enabled": False,
        "settings": {"C": "sched", "D": "sched"},
        "spider_args": {"arg": "sched"},
        "env": {"X": "sched", "E": "sched"},
    }, headers=auth(admin_token))
    assert sresp.status_code == 201, sresp.text
    sched_id = sresp.json()["id"]

    # 单次运行覆盖 + None 删除
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                     settings={"D": "run", "A": None},
                     spider_args={"arg": "run"},
                     env={"E": None, "R": "run"})
    assert resp.status_code == 201, resp.text
    run = resp.json()
    rid = run["id"]
    db_run = _get(TaskInstance, rid)
    # 直接 POST /runs：项目 → 爬虫 → 单次运行（调度层在调度触发时生效）
    assert db_run.settings == {"B": "spider", "C": "spider", "D": "run"}   # A / DEL 被删除
    assert db_run.spider_args == {"arg": "run", "common": "spider"}
    assert db_run.env == {"P": "proj", "X": "spider", "S": "spider", "R": "run"}  # E 被删除
    assert db_run.timeout_seconds == 90  # 来自 spider.timeout_seconds

    spec = agent.claim().json()["run"]
    assert spec["command"]["settings"]["B"] == "spider"
    assert spec["command"]["settings"]["C"] == "spider"
    assert "A" not in spec["command"]["settings"] and "DEL" not in spec["command"]["settings"]
    assert spec["command"]["spider_args"] == {"arg": "run", "common": "spider"}
    assert spec["env"]["P"] == "proj" and spec["env"]["X"] == "spider"
    assert "E" not in spec["env"] and spec["limits"]["timeout_s"] == 90

    # 调度触发（run-now）同样带上调度层
    rnow = client.post(f"{API}/schedules/{sched_id}/run-now", headers=auth(admin_token))
    assert rnow.status_code == 200, rnow.text
    sched_run = _get(TaskInstance, rnow.json()["task_id"])
    assert sched_run.settings == {"A": "proj", "B": "spider", "C": "sched", "D": "sched"}
    assert sched_run.spider_args == {"arg": "sched", "common": "spider"}
    assert sched_run.env == {"P": "proj", "X": "sched", "S": "spider", "E": "sched"}


def test_schedule_legacy_retry_strategy_fallback_and_new_columns(client, admin_token, coded_spider, seed):
    spider = coded_spider(token=admin_token)
    sched = Schedule(
        project_id=spider["project_id"], spider_id=spider["id"], spider_name=spider["name"],
        schedule_type=ScheduleType.INTERVAL, interval_seconds=3600, enabled=False,
        retry_strategy={"args": "-a old=1", "settings": {"OLD": "1"},
                        "env": {"OLD_ENV": "v"}, "spider_args": {"old_arg": "a"}},
        created_by=seed["admin"],
    )
    from app.core.database import SessionLocal
    db = SessionLocal()
    try:
        db.add(sched)
        db.commit()
        db.refresh(sched)
        sid = sched.id
    finally:
        db.close()
    body = client.get(f"{API}/schedules/{sid}", headers=auth(admin_token)).json()
    assert body["settings"] == {"OLD": "1"} and body["env"] == {"OLD_ENV": "v"}
    assert body["spider_args"] == {"old_arg": "a"} and body["args"] == "-a old=1"

    # 合并直接读取旧 retry_strategy
    db = SessionLocal()
    try:
        st, ar, ev = merge_run_params(db, spider_id=spider["id"], schedule_id=sid)
        assert st == {"OLD": "1"} and ar == {"old_arg": "a"} and ev == {"OLD_ENV": "v"}
    finally:
        db.close()

    # 写入新列：settings 改到新列，retry_strategy 里被挪用的同名 key 清掉，args 保留
    resp = client.patch(f"{API}/schedules/{sid}", json={"settings": {"NEW": "2"}},
                        headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["settings"] == {"NEW": "2"}
    assert resp.json()["env"] == {"OLD_ENV": "v"}  # 未改动的旧值继续兼容读取
    db = SessionLocal()
    try:
        row = db.get(Schedule, sid)
        assert row.settings == {"NEW": "2"}
        assert row.retry_strategy == {"args": "-a old=1"}
    finally:
        db.close()


def test_spider_timeout_validation_and_run_uses_new_column(client, admin_token, coded_spider, seed,
                                                           make_project, no_legacy_dispatch, agent_factory):
    agent = agent_factory()
    project = make_project(team_id=seed["team_a"])
    resp = client.post(f"{API}/spiders", json={
        "name": "s-timeout", "project_id": project["id"], "timeout_seconds": -1,
    }, headers=auth(admin_token))
    assert resp.status_code == 422
    spider = coded_spider(project_id=project["id"], token=admin_token)
    assert client.patch(f"{API}/spiders/{spider['id']}", json={"timeout_seconds": 77},
                        headers=auth(admin_token)).status_code == 200
    run = _post_run(client, admin_token, spider_id=spider["id"],
                    target={"server_id": agent.server_id}).json()
    assert run["timeout_seconds"] == 77


# ---------------------------------------------------------------------------
# 2. 密钥 CRUD / 权限 / 跨团队 404
# ---------------------------------------------------------------------------
def test_secret_crud_and_no_plaintext(client, admin_token, user_token, user2_token, make_project,
                                      db_session, seed):
    h = auth(user_token)
    resp = client.post(f"{API}/secrets", json={
        "team_id": seed["team_a"], "name": "API_KEY", "value": "super-secret-value",
        "description": "d",
    }, headers=h)
    assert resp.status_code == 201, resp.text
    sec = resp.json()
    assert sec["has_value"] is True and sec["name"] == "API_KEY"
    assert "super-secret-value" not in resp.text and "value_enc" not in resp.text and "value" not in sec
    row = db_session.get(Secret, sec["id"])
    assert row.value_enc != "super-secret-value" and decrypt_text(row.value_enc) == "super-secret-value"
    # 审计里也不出现明文
    from app.models import AuditLog
    logs = db_session.query(AuditLog).filter(AuditLog.action == "secret.create").all()
    assert logs and all("super-secret-value" not in str(x.changes) for x in logs)

    # 同名同作用域冲突；项目级同名允许
    assert client.post(f"{API}/secrets", json={"team_id": seed["team_a"], "name": "API_KEY",
                                               "value": "x"}, headers=h).status_code == 400
    project = make_project(team_id=seed["team_a"])
    pr = client.post(f"{API}/secrets", json={"project_id": project["id"], "name": "API_KEY",
                                             "value": "proj-secret"}, headers=h)
    assert pr.status_code == 201, pr.text
    assert pr.json()["project_id"] == project["id"]

    # 列表：只返回脱敏字段
    listed = client.get(f"{API}/secrets", params={"team_id": seed["team_a"]}, headers=h)
    assert listed.status_code == 200
    assert [x["name"] for x in listed.json()] == ["API_KEY"]
    assert "super-secret-value" not in listed.text
    plist = client.get(f"{API}/secrets", params={"project_id": project["id"]}, headers=h).json()
    assert [x["id"] for x in plist] == [pr.json()["id"]]

    # 修改：改名 / 改值 / 停用
    patch = client.patch(f"{API}/secrets/{sec['id']}", json={
        "name": "NEW_KEY", "value": "new-secret-value", "is_active": False}, headers=h)
    assert patch.status_code == 200, patch.text
    assert patch.json()["name"] == "NEW_KEY" and patch.json()["is_active"] is False
    assert "new-secret-value" not in patch.text
    db_session.expire_all()
    assert decrypt_text(db_session.get(Secret, sec["id"]).value_enc) == "new-secret-value"
    # 默认列表不返回停用；include_inactive 返回
    assert client.get(f"{API}/secrets", params={"team_id": seed["team_a"]}, headers=h).json() == []
    assert len(client.get(f"{API}/secrets", params={"team_id": seed["team_a"], "include_inactive": True},
                          headers=h).json()) == 1

    # 跨团队 404（团队 B 的 bob）
    hb = auth(user2_token)
    assert client.get(f"{API}/secrets", params={"team_id": seed["team_a"]}, headers=hb).status_code == 404
    assert client.get(f"{API}/secrets", params={"project_id": project["id"]}, headers=hb).status_code == 404
    assert client.patch(f"{API}/secrets/{sec['id']}", json={"name": "X"}, headers=hb).status_code == 404
    assert client.delete(f"{API}/secrets/{sec['id']}", headers=hb).status_code == 404
    assert client.get(f"{API}/secrets/{sec['id']}", headers=hb).status_code == 404

    # 删除
    assert client.delete(f"{API}/secrets/{sec['id']}", headers=h).status_code == 200
    assert client.get(f"{API}/secrets/{sec['id']}", headers=h).status_code == 404
    # 空值 / 非法参数
    assert client.post(f"{API}/secrets", json={"team_id": seed["team_a"], "name": "E",
                                                "value": ""}, headers=h).status_code == 400
    assert client.post(f"{API}/secrets", json={"name": "N", "value": "v"}, headers=h).status_code == 400


def test_secret_permissions_by_role(client, make_member, seed):
    _, viewer = make_member(seed["team_a"], TeamRole.VIEWER)
    _, developer = make_member(seed["team_a"], TeamRole.DEVELOPER)
    _, maintainer = make_member(seed["team_a"], TeamRole.MAINTAINER)
    body = {"team_id": seed["team_a"], "name": "K", "value": "v"}
    assert client.post(f"{API}/secrets", json=body, headers=auth(viewer)).status_code == 403
    assert client.post(f"{API}/secrets", json=body, headers=auth(developer)).status_code == 403
    created = client.post(f"{API}/secrets", json=body, headers=auth(maintainer))
    assert created.status_code == 201, created.text
    # viewer 可读列表但不能改
    assert client.get(f"{API}/secrets", params={"team_id": seed["team_a"]},
                      headers=auth(viewer)).status_code == 200
    assert client.patch(f"{API}/secrets/{created.json()['id']}", json={"is_active": False},
                        headers=auth(viewer)).status_code == 403


# ---------------------------------------------------------------------------
# 3. 密钥引用解析（Agent spec 有明文，run 表 / 接口无明文）
# ---------------------------------------------------------------------------
def test_secret_ref_resolved_in_spec_not_stored(client, admin_token, agent_factory, coded_spider,
                                                no_legacy_dispatch, seed):
    spider = coded_spider(token=admin_token)
    assert client.post(f"{API}/secrets", json={"team_id": seed["team_a"], "name": "TEAM_SECRET",
                                               "value": "team-secret-123"},
                       headers=auth(admin_token)).status_code == 201
    assert client.post(f"{API}/secrets", json={"project_id": spider["project_id"],
                                               "name": "PROJ_SECRET", "value": "project-secret-456"},
                       headers=auth(admin_token)).status_code == 201
    agent = agent_factory()
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                     env={"TOKEN": "secret:PROJ_SECRET", "TEAM": "secret:TEAM_SECRET", "PLAIN": "p"})
    assert resp.status_code == 201, resp.text
    run = resp.json()
    rid = run["id"]
    # 接口响应：引用值显示 ******，不含明文
    assert run["env"] == {"TOKEN": "******", "TEAM": "******", "PLAIN": "p"}
    assert "project-secret-456" not in resp.text and "team-secret-123" not in resp.text
    # 数据库：run.env 只存引用
    db_run = _get(TaskInstance, rid)
    assert db_run.env == {"TOKEN": "secret:PROJ_SECRET", "TEAM": "secret:TEAM_SECRET", "PLAIN": "p"}
    assert "project-secret-456" not in json.dumps(db_run.env) and "team-secret-123" not in json.dumps(db_run.env)

    claimed = agent.claim()
    assert claimed.status_code == 200, claimed.text
    spec = claimed.json()["run"]
    assert spec["env"]["TOKEN"] == "project-secret-456"
    assert spec["env"]["TEAM"] == "team-secret-123"
    assert spec["env"]["PLAIN"] == "p"
    # 领取之后 run 表仍然只有引用
    db_run = _get(TaskInstance, rid)
    assert db_run.env["TOKEN"] == "secret:PROJ_SECRET"


def test_secret_ref_missing_or_disabled_fails_claim(client, admin_token, agent_factory,
                                                    coded_spider, no_legacy_dispatch, seed):
    spider = coded_spider(token=admin_token)
    sec = client.post(f"{API}/secrets", json={"team_id": seed["team_a"], "name": "GONE",
                                              "value": "v"}, headers=auth(admin_token)).json()
    client.patch(f"{API}/secrets/{sec['id']}", json={"is_active": False}, headers=auth(admin_token))
    agent = agent_factory()
    rid = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                    env={"X": "secret:GONE"}).json()["id"]
    claimed = agent.claim()
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["run"] is None
    run = _get(TaskInstance, rid)
    assert run.status == S.FAILED and run.failure_class == "env_error"
    assert "GONE" in (run.error_message or "")


def test_secret_ref_resolution_priority_unit(client, admin_token, make_project, db_session, seed):
    project = make_project(team_id=seed["team_a"])
    from app.core.crypto import encrypt_text
    team_row = Secret(team_id=seed["team_a"], project_id=None, name="X",
                      value_enc=encrypt_text("team-v"), is_active=True)
    proj_row = Secret(team_id=seed["team_a"], project_id=project["id"], name="X",
                      value_enc=encrypt_text("proj-v"), is_active=True)
    db_session.add_all([team_row, proj_row])
    db_session.commit()
    class R:
        team_id = seed["team_a"]
        project_id = project["id"]
        spider = None
        env = {"A": "secret:X", "B": "secret:Y"}
    db_session.add(Secret(team_id=seed["team_a"], project_id=None, name="Y",
                          value_enc=encrypt_text("team-y"), is_active=True))
    db_session.commit()
    out = resolve_run_env(db_session, R())
    assert out == {"A": "proj-v", "B": "team-y"}


# ---------------------------------------------------------------------------
# 4. 日志读取输出掩码（offset 不变）
# ---------------------------------------------------------------------------
def test_log_output_masks_secret_values(client, admin_token, agent_factory, coded_spider,
                                        no_legacy_dispatch, seed):
    spider = coded_spider(token=admin_token)
    assert client.post(f"{API}/secrets", json={"team_id": seed["team_a"], "name": "LOG_TOKEN",
                                               "value": "log-secret-abc"},
                       headers=auth(admin_token)).status_code == 201
    agent = agent_factory()
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                     env={"TOKEN": "secret:LOG_TOKEN"})
    assert resp.status_code == 201, resp.text
    rid = resp.json()["id"]
    _claim_run(agent)
    data = b"2026-12-15 10:00:00,000 - [root] - INFO: token=log-secret-abc ok\n"
    app = agent.logs(rid, 0, data, attempt=1)
    assert app.status_code == 200, app.text
    assert app.json()["next_offset"] == len(data)

    # GET /runs/{id}/logs：内容掩码，offset 保持原字节偏移
    page = client.get(f"{API}/runs/{rid}/logs", params={"worker": "w0", "offset": "0",
                                                        "direction": "forward"},
                      headers=auth(admin_token))
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["lines"] and "log-secret-abc" not in page.text and "******" in page.text
    assert body["next_offset"] == len(data)
    assert body["lines"][0]["offset"] == 0
    assert body["size"] == len(data)

    # 下载：解压后同样掩码
    dl = client.get(f"{API}/runs/{rid}/logs/download", params={"worker": "w0"}, headers=auth(admin_token))
    assert dl.status_code == 200
    text = gzip.decompress(dl.content).decode("utf-8")
    assert "log-secret-abc" not in text and "******" in text

    # 旧任务日志接口同样掩码
    old = client.get(f"{API}/execution/tasks/{rid}/logs", headers=auth(admin_token))
    assert old.status_code == 200, old.text
    assert "log-secret-abc" not in old.text and "******" in old.text

    # 详情接口 env 掩码
    detail = client.get(f"{API}/runs/{rid}", headers=auth(admin_token))
    assert detail.json()["env"]["TOKEN"] == "******" and "log-secret-abc" not in detail.text


def test_log_mask_survives_secret_rotation_and_deletion(client, admin_token, agent_factory, coded_spider,
                                                        no_legacy_dispatch, seed, db_session):
    """方案 A：领取时保存密钥值快照。密钥轮换、删除后，旧运行日志里的旧值仍打码；
    快照加密保存，不出现明文。"""
    from app.models import TaskInstance

    spider = coded_spider(token=admin_token)
    created = client.post(f"{API}/secrets", json={"team_id": seed["team_a"], "name": "ROT_TOKEN",
                                                  "value": "old-secret-111"}, headers=auth(admin_token))
    assert created.status_code == 201, created.text
    secret_id = created.json()["id"]
    agent = agent_factory()
    resp = _post_run(client, admin_token, spider_id=spider["id"], target={"server_id": agent.server_id},
                     env={"TOKEN": "secret:ROT_TOKEN"})
    assert resp.status_code == 201, resp.text
    rid = resp.json()["id"]
    _claim_run(agent)
    data = b"2026-12-23 10:00:00,000 - [root] - INFO: token=old-secret-111 ok\n"
    assert agent.logs(rid, 0, data, attempt=1).status_code == 200

    db_session.expire_all()
    snap = db_session.get(TaskInstance, rid).secret_values_enc
    assert snap and "old-secret-111" not in snap  # 加密保存

    def page_text():
        page = client.get(f"{API}/runs/{rid}/logs", params={"worker": "w0", "offset": "0", "direction": "forward"},
                          headers=auth(admin_token))
        assert page.status_code == 200, page.text
        return page.text

    # 轮换：密钥改为新值后，旧日志中的旧值仍打码
    rot = client.patch(f"{API}/secrets/{secret_id}", json={"value": "new-secret-222"}, headers=auth(admin_token))
    assert rot.status_code == 200, rot.text
    text = page_text()
    assert "old-secret-111" not in text and "******" in text
    dl = client.get(f"{API}/runs/{rid}/logs/download", params={"worker": "w0"}, headers=auth(admin_token))
    assert "old-secret-111" not in gzip.decompress(dl.content).decode("utf-8")

    # 删除密钥后同样打码
    assert client.delete(f"{API}/secrets/{secret_id}", headers=auth(admin_token)).status_code in (200, 204)
    text = page_text()
    assert "old-secret-111" not in text and "******" in text


def test_secret_snapshot_merge_and_legacy_runs():
    """快照只增不减（多次领取期间轮换时新旧值都保留）；没有快照的旧运行快照为空。"""
    from types import SimpleNamespace
    from app.services.run_params import record_secret_snapshot, snapshot_secret_values

    run = SimpleNamespace(secret_values_enc=None)
    assert snapshot_secret_values(run) == []
    assert record_secret_snapshot(run, ["a-1"]) is True
    assert record_secret_snapshot(run, ["a-1"]) is False  # 无变化不改写
    assert record_secret_snapshot(run, ["b-2", ""]) is True
    assert sorted(snapshot_secret_values(run)) == ["a-1", "b-2"]
    assert record_secret_snapshot(run, []) is False


# ---------------------------------------------------------------------------
# 5. Git 凭据：作用域、host 校验、个人凭据表
# ---------------------------------------------------------------------------
def _create_cred(client, token, **body):
    payload = {"auth_type": "password", "username": "bot", "password": "pw-secret"}
    payload.update(body)
    return client.post(f"{API}/git-credentials", json=payload, headers=auth(token))


def test_git_credential_scopes_and_visibility(client, admin_token, user_token, user2_token,
                                              make_project, make_spider, seed):
    # 团队凭据：alice（团队 A maintainer）创建
    r = _create_cred(client, user_token, scope="team", team_id=seed["team_a"],
                     host="Git.Example.com", name="team-bot")
    assert r.status_code == 201, r.text
    cred = r.json()
    assert cred["scope"] == "team" and cred["team_id"] == seed["team_a"]
    assert cred["host"] == "git.example.com" and cred["has_password"] is True
    assert "pw-secret" not in r.text
    # team B 的 bob 看不到、改不了、删不了
    assert all(c["id"] != cred["id"] for c in client.get(f"{API}/git-credentials",
                                                         headers=auth(user2_token)).json())
    assert client.patch(f"{API}/git-credentials/{cred['id']}", json={"name": "hack"},
                        headers=auth(user2_token)).status_code == 404
    assert client.delete(f"{API}/git-credentials/{cred['id']}",
                         headers=auth(user2_token)).status_code == 404
    # 同团队 viewer 看不到写权限 → 403；读列表可见
    from app.core.permissions import TeamRole
    # 使用 bob 团队 B 凭据做跨团队引用检查
    from conftest import fast_hash
    from app.core.database import SessionLocal
    from app.models import TeamMember, User
    db = SessionLocal()
    try:
        u = User(username="dev-a", password_hash=fast_hash("dev-pass-123"))
        db.add(u)
        db.flush()
        db.add(TeamMember(user_id=u.id, team_id=seed["team_a"], role=TeamRole.DEVELOPER))
        db.commit()
    finally:
        db.close()
    dev_token = client.post(f"{API}/auth/login", data={"username": "dev-a", "password": "dev-pass-123"}).json()["access_token"]

    project = make_project(team_id=seed["team_a"], source_type="git",
                           git_url="https://git.example.com/r.git")
    # 团队成员（developer 有 credential:use）可引用主机匹配的团队凭据（V3 P3：凭据挂在项目上）
    # 修改项目设置需要 project:write（maintainer 起）：developer 被拒，alice（团队 A maintainer，有 credential:use）可以
    assert client.put(f"{API}/projects/{project['id']}", json={"git_credential_id": cred["id"]},
                      headers=auth(dev_token)).status_code == 403
    resp = client.put(f"{API}/projects/{project['id']}", json={"git_credential_id": cred["id"]},
                      headers=auth(user_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["git_credential_id"] == cred["id"]
    assert "pw-secret" not in resp.text

    # 主机不匹配 → 400
    other = make_project(team_id=seed["team_a"], source_type="git",
                         git_url="https://other.example.com/r.git")
    resp = client.put(f"{API}/projects/{other['id']}", json={"git_credential_id": cred["id"]},
                      headers=auth(user_token))
    assert resp.status_code == 400 and "主机" in resp.json()["detail"]

    # 团队 B 凭据只有团队 B 成员可用：bob 建团队 B 凭据，alice 引用 → 404
    rb = _create_cred(client, user2_token, scope="team", team_id=seed["team_b"],
                      host="git.example.com", name="team-b-bot")
    assert rb.status_code == 201, rb.text
    bcred = rb.json()
    resp = client.put(f"{API}/projects/{other['id']}", json={"git_credential_id": bcred["id"]},
                      headers=auth(user_token))
    assert resp.status_code == 404
    # 管理员也不能引用不匹配团队/主机的团队凭据
    resp = client.put(f"{API}/projects/{other['id']}", json={"git_credential_id": bcred["id"]},
                      headers=auth(admin_token))
    assert resp.status_code == 403


def test_git_credential_host_empty_admin_only_and_resolve_constraints(client, admin_token, user_token,
                                                                      make_project, make_spider,
                                                                      db_session, seed):
    # host 为空 = 仅管理员可用
    r = _create_cred(client, user_token, scope="team", team_id=seed["team_a"], name="nohost-bot")
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    project = make_project(team_id=seed["team_a"])
    spider = make_spider(project_id=project["id"], git_url="https://git.example.com/r.git")
    resp = client.put(f"{API}/spiders/{spider['id']}", json={"git_credential_id": cid},
                      headers=auth(user_token))
    assert resp.status_code == 403 and "主机" in resp.json()["detail"]
    resp = client.put(f"{API}/spiders/{spider['id']}", json={"git_credential_id": cid},
                      headers=auth(admin_token))
    assert resp.status_code == 200, resp.text

    # 直接把爬虫指向 host 不匹配的凭据：credential_service.resolve 必须拒绝（任何调用方）
    r2 = _create_cred(client, user_token, scope="team", team_id=seed["team_a"],
                      host="git.example.com", name="matched-bot")
    c2 = r2.json()["id"]
    row = db_session.get(Spider, spider["id"])
    row.git_credential_id = c2
    row.git_url = "https://evil.example.com/r.git"
    db_session.commit()
    from types import SimpleNamespace
    # user_token 对应的 alice
    from app.models import User
    alice = db_session.query(User).filter(User.username == "alice").first()
    with pytest.raises(CredentialError) as ei:
        resolve_spider_git_credentials(db_session, row, actor=alice)
    assert "主机" in str(ei.value)
    with pytest.raises(CredentialError):
        resolve_spider_git_credentials(db_session, row)  # 系统调用也不放过
    # 修回主机后可解析并取到解密后的凭据
    row.git_url = "https://git.example.com/r.git"
    db_session.commit()
    cred = resolve_spider_git_credentials(db_session, row, actor=alice)
    assert cred.git_password == "pw-secret"


def test_personal_git_credentials_table_and_use_my(client, admin_token, user2_token, make_project,
                                                   seed):
    hb = auth(user2_token)
    # 保存个人凭据 → git_credential(scope='personal')
    resp = client.put(f"{API}/auth/me/git-credentials", json={
        "auth_type": "password", "username": "bob-git", "password": "bob-pw",
        "host": "git.example.com", "default_branch": "dev",
    }, headers=hb)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["configured"] is True and data["has_password"] is True and "bob-pw" not in resp.text
    from app.core.database import SessionLocal
    from app.models import User
    db = SessionLocal()
    try:
        bob = db.query(User).filter(User.username == "bob").first()
        row = db.query(GitCredential).filter(GitCredential.scope == "personal",
                                             GitCredential.owner_user_id == bob.id).one()
        assert decrypt_text(row.password) == "bob-pw" and row.host == "git.example.com"
        assert row.team_id is None and bob.git_credentials is None
        personal_id = row.id
    finally:
        db.close()
    # GET 返回脱敏信息
    got = client.get(f"{API}/auth/me/git-credentials", headers=hb).json()
    assert got["configured"] is True and got["username"] == "bob-git" and "bob-pw" not in str(got)
    # 其他用户看不到这条个人凭据（列表过滤），也不能引用
    assert all(c["id"] != personal_id for c in client.get(f"{API}/git-credentials",
                                                          headers=auth(admin_token)).json())
    # V3 P3：凭据挂在项目上；bob（团队 B developer）把个人凭据引用到团队 B 的项目
    project = make_project(team_id=seed["team_b"], source_type="git",
                           git_url="https://git.example.com/r.git")
    resp = client.put(f"{API}/projects/{project['id']}", json={"git_credential_id": personal_id},
                      headers=hb)
    assert resp.status_code == 200, resp.text
    assert resp.json()["git_credential_id"] == personal_id
    # 删除个人凭据
    assert client.delete(f"{API}/auth/me/git-credentials", headers=hb).status_code == 200
    assert client.get(f"{API}/auth/me/git-credentials", headers=hb).json()["configured"] is False
    db = SessionLocal()
    try:
        assert db.query(GitCredential).filter(GitCredential.id == personal_id).first() is None
    finally:
        db.close()


def test_personal_git_credential_only_owner_can_reference(client, user_token, user2_token,
                                                          make_project, make_spider, seed):
    # bob 建个人凭据（通过 /git-credentials scope=personal 也可以）
    from app.core.database import SessionLocal
    from app.models import User
    db = SessionLocal()
    try:
        bob = db.query(User).filter(User.username == "bob").first()
        alice = db.query(User).filter(User.username == "alice").first()
    finally:
        db.close()
    r = _create_cred(client, user2_token, scope="personal", host="git.example.com", name="bob-personal")
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    from app.core.permissions import TeamRole
    from app.models import TeamMember
    db = SessionLocal()
    try:
        db.add(TeamMember(user_id=bob.id, team_id=seed["team_a"], role=TeamRole.MAINTAINER))
        db.commit()
    finally:
        db.close()
    project = make_project(team_id=seed["team_a"], source_type="git",
                           git_url="https://git.example.com/r.git")
    # alice 不能引用 bob 的个人凭据
    assert client.put(f"{API}/projects/{project['id']}", json={"git_credential_id": pid},
                      headers=auth(user_token)).status_code == 404
    # bob（已加入团队 A）自己可以（个人凭据不要求项目团队一致）
    resp = client.put(f"{API}/projects/{project['id']}", json={"git_credential_id": pid},
                      headers=auth(user2_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["git_credential_id"] == pid


def test_git_credential_platform_still_admin_only_and_host_mismatch(client, admin_token, user_token,
                                                                    make_project, make_spider, seed):
    r = _create_cred(client, admin_token, name="platform-bot", host="git.example.com")
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert r.json()["scope"] == "platform"
    project = make_project(team_id=seed["team_a"], source_type="git",
                           git_url="https://git.example.com/r.git")
    assert client.put(f"{API}/projects/{project['id']}", json={"git_credential_id": cid},
                      headers=auth(user_token)).status_code == 403
    resp = client.put(f"{API}/projects/{project['id']}", json={"git_credential_id": cid},
                      headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    other = make_project(team_id=seed["team_a"], source_type="git",
                         git_url="https://other.example.com/r.git")
    resp = client.put(f"{API}/projects/{other['id']}", json={"git_credential_id": cid},
                      headers=auth(admin_token))
    assert resp.status_code == 400 and "主机" in resp.json()["detail"]
