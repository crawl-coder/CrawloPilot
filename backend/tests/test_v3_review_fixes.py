"""V3 3.0 前审查修复（Fix A）：
1. 项目 Git 凭据外发（改 git_url 复核凭据、同步时复核主机 / 作用域）
2. 删除项目级联（调度停用、排队取消、运行中停止、已删除项目 404、不能再创建运行）
3. 脚本入口爬虫（entry_file 只允许空或 run.py，存量保持）
5. 存量项目拆分 dry-run（plan_legacy_projects / migrate.py --check）
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa

from conftest import API, auth
from app.core.permissions import TeamRole
from app.models import (
    AuditLog, DeployMode, GitCredential, Project, ProjectJob, Schedule, ScheduleType, Spider, TaskInstance,
    TaskStatus, TeamMember,
)
from app.services import git_mirror, project_jobs

S = TaskStatus


def _create_cred(client, token, **body):
    payload = {"auth_type": "password", "username": "bot", "password": "pw-secret"}
    payload.update(body)
    resp = client.post(f"{API}/git-credentials", json=payload, headers=auth(token))
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


@pytest.fixture
def no_git(monkeypatch):
    """同步时绝不能真的调用 git（凭据不能被发送）"""
    calls = []

    def boom(*a, **k):
        calls.append(a)
        raise AssertionError("不应调用 git")
    monkeypatch.setattr(git_mirror, "_run_git", boom)
    monkeypatch.setattr(git_mirror, "fetch_mirror", boom)
    return calls


# ==================== 1. 凭据外发 ====================

def test_maintainer_change_only_git_url_to_other_host_rejected(client, user_token, make_project, seed):
    cid = _create_cred(client, user_token, scope="team", team_id=seed["team_a"], host="git.example.com",
                       name="team-a-bot")
    project = make_project(team_id=seed["team_a"], source_type="git", git_url="https://git.example.com/r.git")
    h = auth(user_token)
    resp = client.patch(f"{API}/projects/{project['id']}", json={"git_credential_id": cid}, headers=h)
    assert resp.status_code == 200, resp.text
    # 只改 git_url 到另一主机：必须按最终 git_url 复核已绑定凭据 → 400
    resp = client.patch(f"{API}/projects/{project['id']}", json={"git_url": "https://evil.example.org/x.git"},
                        headers=h)
    assert resp.status_code == 400 and "主机" in resp.json()["detail"]
    # 同时清空凭据可以改
    resp = client.patch(f"{API}/projects/{project['id']}",
                        json={"git_url": "https://evil.example.org/x.git", "git_credential_id": None}, headers=h)
    assert resp.status_code == 200, resp.text
    assert resp.json()["git_credential_id"] is None
    # 同主机其他仓库 + 团队凭据：仍可用
    resp = client.patch(f"{API}/projects/{project['id']}",
                        json={"git_url": "https://git.example.com/other.git", "git_credential_id": cid}, headers=h)
    assert resp.status_code == 200, resp.text
    # 只改名字不触发复核
    assert client.patch(f"{API}/projects/{project['id']}", json={"name": "renamed"},
                        headers=h).status_code == 200


def test_other_maintainer_cannot_repoint_personal_credential(client, user_token, user2_token, make_project,
                                                             db_session, seed):
    db_session.add(TeamMember(user_id=seed["bob"], team_id=seed["team_a"], role=TeamRole.MAINTAINER))
    db_session.commit()
    pid_cred = _create_cred(client, user2_token, scope="personal", host="git.example.com", name="bob-personal")
    project = make_project(team_id=seed["team_a"], source_type="git", git_url="https://git.example.com/r.git")
    assert client.patch(f"{API}/projects/{project['id']}", json={"git_credential_id": pid_cred},
                        headers=auth(user2_token)).status_code == 200
    # alice（同团队 maintainer）只改 git_url（即使同主机另一个仓库）→ 不是凭据所有者 → 404
    resp = client.patch(f"{API}/projects/{project['id']}", json={"git_url": "https://git.example.com/alice.git"},
                        headers=auth(user_token))
    assert resp.status_code == 404
    # bob 自己改可以
    resp = client.patch(f"{API}/projects/{project['id']}", json={"git_url": "https://git.example.com/bob2.git"},
                        headers=auth(user2_token))
    assert resp.status_code == 200, resp.text


def test_sync_host_mismatch_job_fails_without_calling_git(client, user_token, make_project, db_session, seed,
                                                          no_git):
    cid = _create_cred(client, user_token, scope="team", team_id=seed["team_a"], host="git.example.com",
                       name="team-a-bot2")
    project = make_project(team_id=seed["team_a"], source_type="git", git_url="https://git.example.com/r.git")
    assert client.patch(f"{API}/projects/{project['id']}", json={"git_credential_id": cid},
                        headers=auth(user_token)).status_code == 200
    # 绕过 API（存量数据 / 直接改库）把仓库指到别的主机
    row = db_session.get(Project, project["id"])
    row.git_url = "https://evil.example.org/r.git"
    db_session.commit()
    resp = client.post(f"{API}/projects/{project['id']}/sync", headers=auth(user_token))
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["id"]
    assert project_jobs.wait_job(job_id, timeout=30)
    db_session.expire_all()
    job = db_session.get(ProjectJob, job_id)
    assert job.status == "failed" and "主机" in job.message and "未发送凭据" in job.message
    assert no_git == []


def test_sync_team_credential_after_team_change_and_inactive(db_session, make_project, client, user_token,
                                                             seed, no_git):
    cid = _create_cred(client, user_token, scope="team", team_id=seed["team_a"], host="git.example.com",
                       name="team-a-bot3")
    project = make_project(team_id=seed["team_a"], source_type="git", git_url="https://git.example.com/r.git")
    row = db_session.get(Project, project["id"])
    row.git_credential_id = cid
    db_session.commit()
    cred = git_mirror.resolve_project_credential(db_session, row)
    assert cred.git_password == "pw-secret"
    # 项目换到团队 B 后，团队 A 的凭据不能再用于同步
    row.team_id = seed["team_b"]
    db_session.commit()
    with pytest.raises(git_mirror.GitSyncError) as ei:
        git_mirror.sync_project_git(db_session, row)
    assert "团队" in str(ei.value)
    # 换回团队 A 但凭据停用：拒绝（不回退匿名）
    row.team_id = seed["team_a"]
    db_session.get(GitCredential, cid).is_active = False
    db_session.commit()
    with pytest.raises(git_mirror.GitSyncError) as ei:
        git_mirror.sync_project_git(db_session, row)
    assert "停用" in str(ei.value)
    assert no_git == []


def test_sync_personal_credential_owner_must_stay_member(db_session, make_project, client, user2_token, seed):
    db_session.add(TeamMember(user_id=seed["bob"], team_id=seed["team_a"], role=TeamRole.MAINTAINER))
    db_session.commit()
    cid = _create_cred(client, user2_token, scope="personal", host="git.example.com", name="bob-p2")
    project = make_project(team_id=seed["team_a"], source_type="git", git_url="https://git.example.com/r.git")
    assert client.patch(f"{API}/projects/{project['id']}", json={"git_credential_id": cid},
                        headers=auth(user2_token)).status_code == 200
    row = db_session.get(Project, project["id"])
    assert git_mirror.resolve_project_credential(db_session, row).git_password == "pw-secret"
    # bob 离开团队 A → 个人凭据不再用于该项目
    db_session.query(TeamMember).filter(TeamMember.user_id == seed["bob"],
                                        TeamMember.team_id == seed["team_a"]).delete()
    db_session.commit()
    with pytest.raises(git_mirror.GitSyncError) as ei:
        git_mirror.resolve_project_credential(db_session, row)
    assert "所有者" in str(ei.value)


def test_sync_empty_host_credential_admin_trigger_only(db_session, make_project, client, admin_token, seed):
    cid = _create_cred(client, admin_token, name="platform-nohost")
    project = make_project(team_id=seed["team_a"], source_type="git", git_url="https://git.example.com/r.git")
    row = db_session.get(Project, project["id"])
    row.git_credential_id = cid
    db_session.commit()
    # 系统内部（自动同步，无触发人）/ 非管理员触发：拒绝
    with pytest.raises(git_mirror.GitSyncError):
        git_mirror.resolve_project_credential(db_session, row)
    with pytest.raises(git_mirror.GitSyncError):
        git_mirror.resolve_project_credential(db_session, row, actor_user_id=seed["alice"])
    cred = git_mirror.resolve_project_credential(db_session, row, actor_user_id=seed["admin"])
    assert cred.git_password == "pw-secret"


# ==================== 2. 删除项目级联 ====================

def test_delete_project_cascades(client, admin_token, make_project, make_spider, db_session, seed):
    project = make_project(team_id=seed["team_a"])
    spider = make_spider(project_id=project["id"])
    pid, sid = project["id"], spider["id"]
    from datetime import datetime
    sched = Schedule(name="s1", project_id=pid, team_id=seed["team_a"], spider_id=sid, spider_name="s",
                     schedule_type=ScheduleType.CRON, cron_expr="0 * * * *", enabled=True,
                     next_fire_at=datetime(2030, 1, 1), next_run_time=datetime(2030, 1, 1))
    db_session.add(sched)
    db_session.flush()
    queued = TaskInstance(spider_id=sid, project_id=pid, spider_name="s", status=S.PENDING,
                          deploy_mode=DeployMode.AGENT)
    agent_running = TaskInstance(spider_id=sid, project_id=pid, spider_name="s", status=S.RUNNING,
                                 deploy_mode=DeployMode.AGENT)
    legacy_running = TaskInstance(spider_id=sid, project_id=pid, spider_name="s", status=S.RUNNING,
                                  deploy_mode=DeployMode.LOCAL)
    done = TaskInstance(spider_id=sid, project_id=pid, spider_name="s", status=S.SUCCESS,
                        deploy_mode=DeployMode.AGENT)
    db_session.add_all([queued, agent_running, legacy_running, done])
    db_session.commit()
    ids = {k: v.id for k, v in (("q", queued), ("a", agent_running), ("l", legacy_running), ("d", done))}
    sched_id = sched.id

    h = auth(admin_token)
    resp = client.delete(f"{API}/projects/{pid}", headers=h)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["disabled_schedules"] == [sched_id]
    assert body["cancelled_runs"] == [ids["q"]] and body["stopping_runs"] == [ids["a"]]
    # 旧执行器找不到句柄：停止失败不阻止删除，记录下来
    assert str(ids["l"]) in body["stop_failed"]

    db_session.expire_all()
    s = db_session.get(Schedule, sched_id)
    assert s.enabled is False and s.next_fire_at is None and s.next_run_time is None
    assert db_session.get(TaskInstance, ids["q"]).status == S.CANCELLED
    a = db_session.get(TaskInstance, ids["a"])
    assert a.status == S.STOPPING and a.desired_state == "stop"
    assert db_session.get(TaskInstance, ids["d"]).status == S.SUCCESS
    audit = db_session.query(AuditLog).filter(AuditLog.action == "project.delete").one()
    changes = audit.changes if isinstance(audit.changes, dict) else json.loads(audit.changes)
    assert changes["status"]["to"] == "deleted"
    assert str(ids["l"]) in changes["cascade"]["to"]["stop_failed"]

    # 已删除项目：详情 / 爬虫 / 版本 / 调度 404，列表不出现
    assert client.get(f"{API}/projects/{pid}", headers=h).status_code == 404
    assert client.get(f"{API}/spiders/{sid}", headers=h).status_code == 404
    assert client.get(f"{API}/projects/{pid}/revisions", headers=h).status_code == 404
    assert client.get(f"{API}/schedules/{sched_id}", headers=h).status_code == 404
    assert all(p["id"] != pid for p in client.get(f"{API}/projects", headers=h).json()["items"])
    assert all(x["id"] != sid for x in client.get(f"{API}/spiders", headers=h).json()["items"])
    sched_list = client.get(f"{API}/schedules", headers=h).json()
    items = sched_list["items"] if isinstance(sched_list, dict) else sched_list
    assert all(x["id"] != sched_id for x in items)
    # 历史运行仍可查看
    assert client.get(f"{API}/runs/{ids['d']}", headers=h).status_code == 200
    # 不能再删一次 / 再创建运行
    assert client.delete(f"{API}/projects/{pid}", headers=h).status_code == 404
    from app.services.run_service import PROJECT_DELETED_MESSAGE, RunCreateError, create_run
    with pytest.raises(RunCreateError) as ei:
        create_run(db_session, spider_id=sid, target={"any": True})
    assert str(ei.value) == PROJECT_DELETED_MESSAGE


def test_update_status_deleted_also_cascades(client, admin_token, make_project, make_spider, db_session, seed):
    project = make_project(team_id=seed["team_a"])
    spider = make_spider(project_id=project["id"])
    run = TaskInstance(spider_id=spider["id"], project_id=project["id"], spider_name="s", status=S.PENDING,
                       deploy_mode=DeployMode.AGENT)
    db_session.add(run)
    db_session.commit()
    resp = client.patch(f"{API}/projects/{project['id']}", json={"status": "deleted"}, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "deleted"
    db_session.expire_all()
    assert db_session.get(TaskInstance, run.id).status == S.CANCELLED


# ==================== 3. 脚本入口 ====================

def test_entry_file_only_crawlo(client, admin_token, make_project, make_spider, db_session):
    project = make_project()
    h = auth(admin_token)
    resp = client.post(f"{API}/spiders", json={"name": "x", "project_id": project["id"], "entry_file": "main.py"},
                       headers=h)
    assert resp.status_code == 422 and "crawlo run" in resp.json()["detail"]
    for ok in ("run.py", "sub/run.py", ""):
        resp = client.post(f"{API}/spiders", json={"name": f"ok{len(ok)}", "project_id": project["id"],
                                                   "entry_file": ok}, headers=h)
        assert resp.status_code == 201, (ok, resp.text)
    # 大小写规则与 crawlo_command.uses_crawlo_cli 一致（按文件名精确匹配 run.py）
    assert client.post(f"{API}/spiders", json={"name": "upper", "project_id": project["id"],
                                               "entry_file": "RUN.py"}, headers=h).status_code == 422

    # 存量脚本入口：不迁移；原样提交不报错，改成另一个脚本拒绝，允许清空
    spider = make_spider(project_id=project["id"])
    row = db_session.get(Spider, spider["id"])
    row.entry_file = "legacy.py"
    db_session.commit()
    assert client.patch(f"{API}/spiders/{spider['id']}", json={"description": "d"}, headers=h).status_code == 200
    assert client.patch(f"{API}/spiders/{spider['id']}", json={"entry_file": "legacy.py"},
                        headers=h).status_code == 200
    resp = client.patch(f"{API}/spiders/{spider['id']}", json={"entry_file": "other.sh"}, headers=h)
    assert resp.status_code == 422
    resp = client.patch(f"{API}/spiders/{spider['id']}", json={"entry_file": None}, headers=h)
    assert resp.status_code == 200, resp.text
    db_session.expire_all()
    assert db_session.get(Spider, spider["id"]).entry_file is None


# ==================== 5. 存量项目拆分 dry-run ====================

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _load_migrate():
    spec = importlib.util.spec_from_file_location("crawlopilot_migrate_fix_a", BACKEND_DIR / "scripts" / "migrate.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def pre_p3_db(tmp_path, upload_dir):
    from alembic import command
    migrate = _load_migrate()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'pre_p3.sqlite'}")
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), "p2_merge")
    with engine.begin() as conn:
        x = lambda sql, **p: conn.execute(sa.text(sql), p)  # noqa: E731
        x("INSERT INTO team (id, name, slug, created_at) VALUES (1, 't', 't', '2026-01-01 00:00:00')")
        x("INSERT INTO project (id, name, team_id) VALUES (1, 'old', 1), (2, 'old/c', 1)")
        for sid, pid, name, url, branch, team in (
            (1, 1, "a", "https://git.example/repoA.git", "main", 1),
            (2, 1, "b", "https://git.example/repoA.git", "main", 1),
            (3, 1, "c", "https://git.example/repoB.git", "dev", 1),
            (4, 1, "d", None, None, None),
        ):
            x("INSERT INTO spider (id, name, project_id, git_url, git_branch, status, team_id) "
              "VALUES (:i, :n, :p, :u, :b, 'ACTIVE', :t)", i=sid, n=name, p=pid, u=url, b=branch, t=team)
        x("INSERT INTO schedule (id, name, project_id, spider_id, spider_name, schedule_type, enabled) "
          "VALUES (7, 'sa', 1, 1, 'a', 'CRON', 1)")
    (upload_dir / "project_1" / "spider_1").mkdir(parents=True)
    (upload_dir / "project_1" / "spider_1" / "crawlo.cfg").write_text("[settings]\n")
    (upload_dir / "project_1" / "spider_4").mkdir(parents=True)
    yield engine, migrate
    engine.dispose()


def test_plan_legacy_projects_dry_run(pre_p3_db, upload_dir):
    from app.services.legacy_project_migration import plan_legacy_projects, plan_orphan_resources
    engine, _ = pre_p3_db
    with engine.connect() as conn:
        before = conn.execute(sa.text("SELECT COUNT(*) FROM project")).scalar()
        plan = plan_legacy_projects(conn, upload_dir=str(upload_dir))
        orphans = plan_orphan_resources(conn)
        after = conn.execute(sa.text("SELECT COUNT(*) FROM project")).scalar()
    assert before == after == 2  # 只读
    by_id = {p["old_project_id"]: p for p in plan}
    groups = by_id[1]["groups"]
    assert [g["project_name"] for g in groups] == ["old", "old/c-3", "old/d"]  # "old/c" 已被占用
    g0, g1, g2 = groups
    assert g0["reuse_existing"] and g0["source_type"] == "git" and g0["git_ref"] == "main"
    assert [s["name"] for s in g0["spiders"]] == ["a", "b"]
    assert g0["package_first_revision"] and g0["first_revision_from_spider"] == 1
    assert [m["id"] for m in g0["missing_code_dirs"]] == [2]
    assert g1["source_type"] == "git" and g1["git_ref"] == "dev" and not g1["package_first_revision"]
    assert g2["source_type"] == "upload" and g2["first_revision_from_spider"] == 4
    assert g0["missing_code_dirs"][0]["path"] == "project_1/spider_2"  # 相对 UPLOAD_DIR，不含本机路径
    # 空项目也列出
    assert by_id[2]["groups"][0]["spiders"] == []
    # team_id 为空的资源
    assert orphans["spider"] == {"count": 1, "sample_ids": [4]}
    assert orphans["schedule"]["sample_ids"] == [7]


def test_migrate_check_prints_split_plan(pre_p3_db, monkeypatch):
    engine, migrate = pre_p3_db
    lines = []
    code = migrate.run(engine, check_only=True, log=lines.append)
    assert code == migrate.EXIT_OK
    text = "\n".join(lines)
    assert "p3_code 将拆分" in text and "old/d" in text and "找不到代码目录" in text
    assert "team_id 为空的资源" in text and "爬虫：1 条" in text
    lines.clear()
    migrate.run(engine, check_only=True, log=lines.append, output_format="json")
    payload = json.loads(lines[-1])
    assert payload["p3_code_pending"] is True
    assert payload["legacy_projects"][0]["groups"][0]["project_name"] == "old"
    # 走完 p3_code 后不再输出拆分清单
    from alembic import command
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), "p3_code")
    lines.clear()
    migrate.run(engine, check_only=True, log=lines.append)
    assert "p3_code 将拆分" not in "\n".join(lines)
